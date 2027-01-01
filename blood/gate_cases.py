"""Exercise v9 and the exact candidate binary without live quota, notifier or account data."""
from pathlib import Path
import difflib,hashlib,json,os,re,shutil,subprocess,sys,tempfile

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT))
from tests.quota_fixtures import NOW,DAY,usage,make_db
from copy import deepcopy

def sequence():
    basic=['--role','implement','--family','claude','--current','anthropic/claude-sonnet-5-6:high','--task','job','--usage-file','usage','--verbose']
    def case(name,*extra,raw=None,reset=True,now=NOW,mode='',role='implement',family='claude',current=None,argv=None):
        args=list(basic)
        args[1]=role
        args[3]=family
        if current:args[5]=current
        return name,args+list(extra) if argv is None else argv,usage() if raw is None else raw,reset,now,mode
    yield case('preview','--dry-run')
    yield case('initial')
    yield case('again', reset=False)
    yield case('missing-db',mode='no-db')
    yield case('no-known',raw={'reports':[]})
    yield case('bad-json',raw='!')
    yield case('legacy-state',mode='damaged')
    yield case('wrong-family',family='gpt')
    yield case('invalid-role',role='debug',family='minimax',current='minimax-code/MiniMax-M4:high')
    yield case('wrong-selector',current='missing')
    yield case('bad-id','--credential-id','0')
    yield case('requires-devin','--weekly-exhausted')
    yield case('both','--rate-limited','--weekly-exhausted')
    yield case('bad-arg','--context-tokens','x')
    yield case('no-args',argv=[])
    yield case('provider-error','--rate-limited')
    yield case('model-error','--model-error')
    yield case('pinned','--pin-current')
    yield case('native-only','--native-only')
    yield case('large','--context-tokens','272001')
    yield case('over-limit','--context-tokens','1800000')
    yield case('chore','--model-error',family='minimax',role='chore',current='minimax-code/MiniMax-M4:high')
    yield case('fable',current='anthropic/claude-fable-5-2:high')
    yield case('gpt',family='gpt',current='openai-codex/gpt-6.2-sol:high')
    f=usage()
    for entry in f['reports']:entry['fetchedAt']=int(NOW*1000)
    for label,ts in [('fresh',NOW),('old',NOW+301)]:
        yield case(label,family='gpt',role='plan',current='openai-codex/gpt-6.3-astra:high',raw=f,now=ts)
    d='devin/claude-sonnet-5-6:high'
    yield case('weekly','--weekly-exhausted',current=d)
    yield case('weekly-id','--weekly-exhausted','--credential-id','101',current=d)
    yield case('running','--running-credential','101',current=d)
    yield case('running-failed','--running-credential','101','--weekly-exhausted','--credential-id','101',current=d)
    yield case('sweep',raw=usage(devin=[('unit',.05,DAY)]))
    yield case('below-entry',raw=usage(devin=[('unit',.01,DAY)]))
    yield case('paid',raw=usage(devin=[('unit',.05,DAY)],devin_balance=1.0))
    yield case('five-hour',raw=usage(anthropic=(.9,.98,DAY)))
    yield case('missing-usage',mode='missing')
    yield case('daily',raw=usage(anthropic=(.98,.04,4*DAY)))
    yield case('daily-spent',raw=usage(anthropic=(.3,.04,4*DAY)),reset=False)
    yield case('next-day',now=NOW+DAY,reset=False)
    def full(left):
        return usage(anthropic=(left,.1,4*DAY),fable=(left,4*DAY),minimax=(left,.1,4*DAY),
             codex=(('a@x',left,4*DAY),),devin=(('d@x',left,4*DAY),))
    for sender in ['reject','unknown','accept']:
        yield case(sender+'-base',raw=full(.8))
        yield case(sender+'-rotate',raw=full(.6),mode=sender,reset=False)
        yield case(sender+'-retry',raw=full(.6),reset=False)
    yield case('exhaustion',raw=full(.08))
    yield case('exhausted',raw=full(0.0))
    yield case('low-resume',raw=full(.08),reset=False)
    yield case('recover',raw=usage(),reset=False)
    yield case('no-notify','--no-notify',raw=full(0.0))
    yield case('in-flight',mode='in-flight')
    yield case('bad-state-dir',mode='file')
    yield case('anon-a',raw=usage(codex=(('',.8,DAY),('',.5,DAY))))
    yield case('anon-b',reset=False,raw=usage(codex=(('',.44,DAY),)))
    raw=usage()
    raw['reports'][0]['limits']=[]
    yield case('unknown',raw=raw)
    yield case('known-again',reset=False)
    yield case('empty-codex',family='gpt',current='openai-codex/gpt-6.2-sol:high',
               raw=usage(codex=(('hoainho.work@x',0,DAY),('hoangtam.le@x',0,DAY)),devin=(('a',.04,6*DAY),)))

    for label in ('window','aliased','conflict','stale','funded','charge','same','weekly-spent','partial','daily-limit','disabled'):
        raw=usage()
        first,second=raw['reports'][4:6]
        if label=='window':
            for row in (first,second):row['limits'].append(dict(window=dict(id='5h'),amount=dict(remainingFraction=.1)))
        if label=='aliased':
            for row in (first,second):row['metadata'].update(accountId='one',credentialIds=[101,102])
        if label=='conflict':
            first['metadata'].update(accountId='seat',accountKey='account:another')
        if label=='stale':first['fetchedAt']-=901000
        if label in ('funded','charge','same'):first['metadata']['overageBalanceUsd']=25 if label=='funded' else 20
        if label=='partial':first['limits']=[]
        if label=='weekly-spent':first['status']='exhausted'
        if label=='daily-limit':
            first['metadata']['overageBalanceUsd']=3
            first['limits'].append(dict(id='devin:quota:daily',amount=dict(remainingFraction=0)))
        yield case(label,'--running-credential','101',raw=raw,current=d,reset=label not in ('charge','same'),mode=label)
    for mode in ('override','wrong-actor','unsafe-mode','override-missing','override-changed','expired'):
        raw=usage(codex=(('hoainho.work@x',0,DAY),('hoangtam.le@x',0,DAY)),devin=(('d',.07,6*DAY),))
        yield case(mode,'--rate-limited',raw=raw,role='review',mode=mode)

def collect(base,exe,side,selected):
    home=base/'job'
    home.mkdir()
    db=home/'agent'
    state=home/'state'
    log=home/'messages'
    sender=home/'sender'
    sender.write_text('''#!/bin/sh
if [ "$1" = bot ]; then
    printf "%s\\n" "$@" >> messages
    if [ "$MODE" = override-changed ]; then /bin/rm "$RESERVE_OVERRIDES"; fi
    /bin/cat response
    exit 0
fi
[ "$1" = orchestration ] || exit 94
printf "%s\\n" "$8" >>messages
/bin/cat "${10}" >>messages
case "$MODE" in
 reject) echo '{"ok":false}'; exit 2;;
 unknown) echo unknown; exit 3;;
esac
exit 0
''')
    sender.chmod(0o700)
    env=dict(HOME=str(home),TMPDIR=str(home),PATH='/usr/bin:/bin',COLUMNS='80',QUOTA_STATE=str(state/'quota'),
             PI_CODING_AGENT_DIR=str(db),ORCA=str(sender),OMP=str(home/'missing'),ROUTING_RULES=str(base/'rules'),PYTHONDONTWRITEBYTECODE='1')
    profile=f'(version 1)(allow default)(deny network*)(deny file-read* (subpath "/Users"))(deny file-write*)(allow file-write* (subpath {json.dumps(str(home))}) (literal "/dev/null"))(deny process-exec (subpath "/Applications/Orca.app"))'
    if side!='v9':
        profile+='(deny file-read* (regex #"[Pp]ython") (regex #"[.]py[co]?$"))(deny process-exec (regex #"[Pp]ython"))'
    rows={}
    for name,args,raw,reset,now,mode in sequence():
        if selected and name not in selected: continue
        if reset and state.exists():
            if state.is_file():state.unlink()
            else:shutil.rmtree(state)
        if mode=='file':state.touch()
        if mode in ('damaged','in-flight'):
            state.mkdir()
            (state/'quota').write_text('{' if mode=='damaged' else json.dumps(dict(schema=2,notices={'fixture':dict(subject='demo',body='x',status='in_flight',ts=NOW)})))
        if db.exists():shutil.rmtree(db)
        if mode!='no-db':make_db(db,raw=raw if isinstance(raw,dict) else usage())
        if mode=='disabled':make_db(db,credentials=[(101,'oauth','blocked'),(102,'oauth',None)])
        grants=home/'reserve-overrides.json'
        grants.unlink(missing_ok=True)
        env['RESERVE_OVERRIDES']=str(grants)
        if mode in ('override','wrong-actor','unsafe-mode','override-missing','override-changed','expired'):
            entry=dict(pool='devin',roles=['review'],floor=0.02,owner_item=888,owner_event='synthetic',
                       while_exhausted='openai-codex',expires_at='2020-01-01T00:00:00Z' if mode=='expired' else '2026-12-12T00:00:00Z')
            grants.write_text(json.dumps(dict(schema_version=1,entries=[entry])))
            grants.chmod(0o644 if mode=='unsafe-mode' else 0o600)
            event=dict(id='synthetic',kind='commented',actor=dict(kind='agent' if mode=='wrong-actor' else 'owner'),data=dict(text='yes'))
            (home/'response').write_text(json.dumps(dict(ok=True,result=dict(item=dict(number=888),events=[] if mode=='override-missing' else [event]))))
        log.unlink(missing_ok=True)
        source=home/'usage'
        source.write_text(raw if isinstance(raw,str) else json.dumps(raw))
        if mode=='missing':source.unlink()
        p=subprocess.run(['/usr/bin/sandbox-exec','-p',profile,*exe,*args],env=dict(env,QUOTA_NOW=str(now),MODE=mode),
            capture_output=True,cwd=home,timeout=10)
        def normalize(b):return b.decode(errors='replace').replace(str(home),'<fixture>')
        files={str(f.relative_to(home)):[oct(f.stat().st_mode & 511),normalize(f.read_bytes()) if f.is_file() else None]
               for f in [state,*state.rglob('*'),log] if f.exists()}
        rows[name]=[p.returncode,normalize(p.stdout),normalize(p.stderr),files]
    shutil.rmtree(home)
    return rows

def run(candidate,selected):
    os.umask(0o077)
    with tempfile.TemporaryDirectory(dir='/private/tmp') as d:
        base=Path(d)
        shutil.copy2(ROOT/'config/routing-rules.json',base/'rules')
        shutil.copytree(ROOT/'conductor_orca',base/'conductor_orca',ignore=shutil.ignore_patterns('__pycache__'))
        (base/'bin').mkdir()
        (base/'native-bin').mkdir()
        shutil.copy2(ROOT/'bin/quota-gate',base/'bin/quota-gate')
        origin=collect(base,[sys.executable,'-IB',base/'bin/quota-gate'],'v9',selected)
        rows={'v9':origin}
        diff={}
        dest=base/'native-bin/quota-gate'
        shutil.copy2(candidate if candidate.is_file() else candidate/'native-bin/quota-gate',dest)
        assert b'python' not in subprocess.check_output(['/usr/bin/otool','-L',dest]).lower()
        for side in (['direct'] if candidate.is_file() else ['direct','public']):
            if side=='public':shutil.copy2(candidate/'bin/quota-gate',base/'bin/quota-gate')
            data=collect(base,[dest if side=='direct' else base/'bin/quota-gate'],side,selected)
            rows[side]=data
            diff[side]=[n for n in data if origin[n]!=data[n]]
            for n in diff[side][:5]:
                for i,(a,b) in enumerate(zip(origin[n],data[n])):
                    if a==b:continue
                    offset=next((j for j,(x,y) in enumerate(zip(str(a),str(b))) if x!=y),min(len(str(a)),len(str(b))))
                    print(n,i,repr(str(a)[max(0,offset-25):offset+85]),repr(str(b)[max(0,offset-25):offset+85]),file=sys.stderr)
        print(json.dumps(dict(count=len(origin),differences=diff,observations=rows),indent=1))
        assert not any(diff.values()),diff
if __name__=='__main__':run(Path(sys.argv[1]).resolve(),sys.argv[2:])
