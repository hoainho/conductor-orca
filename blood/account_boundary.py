"""Release and v9 observe only denied requests. No real account file is readable."""
import hashlib,json,os,pwd,shutil,subprocess,sys,tempfile
from pathlib import Path

ROOT=Path(__file__).resolve().parents[1]

def run(kit):
    os.umask(0o077)
    uid=Path(pwd.getpwuid(os.getuid()).pw_dir)
    assert uid.is_absolute() and uid.is_relative_to('/Users') and len(uid.parts)>=3
    with tempfile.TemporaryDirectory(dir='/private/tmp') as space:
        root=Path(space)
        for label,src in [('v9',ROOT),('release',kit)]:
            dst=root/label
            for folder in ('bin','config','schemas','conductor_orca')+ (('native-bin',) if label=='release' else ()):
                shutil.copytree(src/folder,dst/folder,ignore=shutil.ignore_patterns('__pycache__'))
        base='(version 1)(allow default)(deny network*)(deny file-write*)(deny file-read* (subpath "/Users"))(deny process-exec (subpath "/Applications/Orca.app"))'
        strict=base+'(deny file-read* (regex #"[Pp]ython") (regex #"[.]py[co]?$"))(deny process-exec (regex #"[Pp]ython"))'
        rows={}
        for variant in ['home','alternate']:
            home=root/variant
            home.mkdir()
            log=home/'.conductor/route-decisions.jsonl'
            log.parent.mkdir()
            log.write_text('deliberately invalid fixture history')
            env=dict(HOME=str(home),PATH=str(Path(sys.executable).parent)+':/usr/bin:/bin',TMPDIR=str(home),
                     PYTHONDONTWRITEBYTECODE='1',PYTHONNOUSERSITE='1',POLICY_DIR=str(home),CONDUCTOR=str(home/'absent'),
                     ROUTING_RULES=str(root/'v9/config/routing-rules.json'),COLUMNS='80',JEV_LOG=str(home/'log'))
            if variant=='alternate':
                env.update(CONDUCTOR_HOME=str(home),CONDUCTOR_STATE_DIR=str(home),CONDUCTOR_ROUTE_LOG=str(log),
                           ORCA_LEDGER=str(log),XDG_CONFIG_HOME=str(home),TEST_ROUTE_HOME=str(home))
            for label,task in [('valid',dict(id='T',role='implement')),('owner',dict(role='implement',tags=['prod'])),
                               ('review',dict(role='review',writer_model='devin/claude-sonnet-5-6:high')),
                               ('invalid-tags',dict(role='implement',tags=[1])),('bad-type',[]),('lineage',dict(role='implement',lineage=' '))]:
                observations={}
                for side,name in [('v9','bin'),('release','bin'),('release','native-bin')]:
                    binary=root/side/name/'model-route'
                    assert binary.read_bytes()==((ROOT if side=='v9' else kit)/name/'model-route').read_bytes()
                    p=subprocess.run(['/usr/bin/sandbox-exec','-p',base if side=='v9' else strict,binary,
                        '--task','-','--profile','personal','--item','7'],env=env,cwd=home,input=json.dumps(task).encode(),
                        capture_output=True,timeout=10)
                    observations[side+'-'+name]=[p.returncode,p.stdout.decode(),p.stderr.decode().replace(str(uid),'<uid-home>')]
                row=observations['v9-bin']
                rows[variant+'-'+label]=observations
                if label in ('valid','owner','review'):
                    assert row==[2,'',"model-route: [Errno 1] Operation not permitted: '<uid-home>/.conductor/route-decisions.jsonl'\n"],row
            assert list(home.iterdir())==[log.parent] and log.read_text()=='deliberately invalid fixture history'
        print(json.dumps(rows,indent=2))
        assert all(len(set(map(tuple,d.values())))==1 for d in rows.values()),[k for k,d in rows.items() if len(set(map(tuple,d.values())))>1]
if __name__=='__main__':run(Path(sys.argv[1]))
