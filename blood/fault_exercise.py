"""Test-only, compile against the equivalent services in a sandboxed disposable copy.
No fault switch or helper in the release binary. Never modify the frozen tests.
"""
import json,sys,os,re,subprocess,tempfile
from pathlib import Path
HERE=Path(__file__).resolve().parent
sys.path.insert(0,str(HERE))
import regression,dispatch_doubles
from service_results import parsed

def inject(src,base,repo):
    assert src.parent==base and base.parent==Path('/private/tmp') and repo==base/'repo'
    def swap(name,old,new):
        file=src/(name+'.blood')
        code=file.read_text()
        assert code.count(old)==1,(name,old)
        file.write_text(code.replace(old,new))
    swap('codec','extern service Codec {','''extern service Codec {
    fn broken_pipe(fd:i32) -> i32 = "conductor_fixture_broken_pipe"
    fn restore_fd(fd:i32,old:i32) -> i32 = "conductor_fixture_restore_fd"''')
    with (src/'bindings.c').open('a') as f:
        f.write('''
#include <unistd.h>
int32_t conductor_fixture_broken_pipe(int32_t fd) {
    int pair[2], old=dup(fd);
    if(old<0 || pipe(pair)!=0) return -1;
    close(pair[0]);
    if(dup2(pair[1],fd)<0) return -1;
    close(pair[1]);
    return old;
}
int32_t conductor_fixture_restore_fd(int32_t fd,int32_t old) {
    int result=dup2(old,fd); close(old); return result;
}
''')
    for name,mark,key in [('dispatch_record','let reply=dispatch_run(cmd,d.spec,d.retry.is_empty(),[])?','START'),
                           ('dispatch_terminal','let t=val(dispatch_show(create,mut d.warning)?,"terminal")','TERMINAL')]:
        swap(name,mark,mark+'''
        if setting("FIXTURE_'''+key+'''_FAULT","")=="print" { assert Codec.broken_pipe(1)>=0 }''')
    swap('receipt_storage','try { dir.link_at_bytes("$id.json",dir,"$id.used",0)? }','''try {
        if setting("FIXTURE_TERMINAL_FAULT","")=="consume" { fail std.os.Errno { code:28 } }
        dir.link_at_bytes("$id.json",dir,"$id.used",0)?
    }''')
    swap('receipt_storage','dry:bool) needs { Codec,std.os.Libc,std.sys.Clock }','dry:bool) needs { Codec,std.os.Libc,std.sys.Clock,std.sys.Env }')
    swap('ledger','let stamped = try { provenance(v)? }','''let stamped = try {
        if field(v,"dispatch")!="" && setting("FIXTURE_START_FAULT","")=="provenance" { fail Problem { message:"policy is not an object" } }
        provenance(v)?
    }''')
    swap('ledger','    append_line(path,stamped)?','''    if field(v,"dispatch")!="" && setting("FIXTURE_START_FAULT","").contains("ledger") { fail Problem { message:"[Errno 28] disk full" } }
    append_line(path,stamped)?''')
    # Trigger a failed hook mark and the accompanying output failure before admission.
    swap('dispatch_storage','    let why=try { return dispatch_flags(old)? }','''    let why=try {
        if old.is_null() && setting("FIXTURE_HOOK_MARK_FAULT","")=="1" { fail std.os.Errno { code:5 } }
        return dispatch_flags(old)?
    }''')
    mark='if d.scope!="" && !d.dry { set_field(mut d.row,"hook_flags_start",'
    swap('dispatch_launch',mark,'''if d.scope!="" && !d.dry {
            let saved=if setting("FIXTURE_HOOK_MARK_FAULT","")=="1" { Codec.broken_pipe(2) } else { -1i32 }
            defer { if saved>=0 { assert Codec.restore_fd(2,saved)==2 } }
            set_field(mut d.row,"hook_flags_start",''')
    # Model clock steps only after the second owner lookup (same point as v9).
    swap('dispatch_standing','fn dispatch_margin(grant:std.json.Value,start:bool) needs { Codec,std.sys.Clock }','fn dispatch_margin(grant:std.json.Value,start:bool) needs { Codec,std.sys.Clock,std.sys.Env,std.sys.Fs }')
    swap('dispatch_standing','if sweep_stamp(val(grant,"until"))-std.time.wall_ns()/1000>margin','''let now=std.time.wall_ns()/1000
    let expires=setting("FIXTURE_OWNER_EXPIRES","")
    if expires!="" {
        let log=try { read(setting("OWNER_CALLS",""))? } catch { Problem { .. }=>"" }
        if log.trim().split("\\n").len()>=2 { now=sweep_stamp(parsed(q(expires))) }
    }
    if sweep_stamp(val(grant,"until"))-now>margin''')
    if 'd.cleanup_error=try' in (src/'dispatch_claim.blood').read_text():
        swap('dispatch_claim','''d.cleanup_error=try { std.os.close(move directory)?;"" } catch {
            std.os.Errno { code }=>disk_errno(code,"")''','''d.cleanup_error=try {
            std.os.close(move directory)?
            let fault=setting("FIXTURE_START_FAULT","")
            if d.accepted_id!="" && fault.contains("guard-runtime") { fail Problem { message:"RuntimeError()" } }
            if d.accepted_id!="" && fault.contains("guard") { fail std.os.Errno { code:5 } }
            ""
        } catch {
            Problem { message }=>message,
            std.os.Errno { code }=>disk_errno(code,"")''')
        # The v9 synthetic OSErrors supply custom strerror strings.
        swap('disk_report','1=>"Operation not permitted",2=>"No such file or directory",9=>',
             '1=>"Operation not permitted",2=>"No such file or directory",5=>"guard close failed",9=>')
        swap('disk_report','28=>"No space left on device"','28=>"disk full"')
    # The initial production implementation discards even a failed close. The
    # old-build control closes the actual descriptor and discards the same fault.
    else:
        swap('dispatch_claim','defer std.os.close_quiet(move directory)','''defer {
        std.os.close_quiet(move directory)
        if setting("FIXTURE_START_FAULT","").contains("guard") { let _=try fixture_close_failure() }
    }''')
        with (src/'dispatch_claim.blood').open('a') as f:
            f.write('\nfn fixture_close_failure() fails { std.os.Errno } { fail std.os.Errno { code:5 } }\n')

TRACE=r'''
from tests.test_dispatch import DispatchTest
import json,os,atexit,stat,hashlib
from pathlib import Path
original=DispatchTest.launch
observed=[]
@atexit.register
def emit():
    print("FAULT_TRACE "+json.dumps(observed,separators=(',',':')))
def launch(self,*args):
    begin=len(self.records('CALLS'))
    result=original(self,*args)
    state=self.root/'.conductor'
    def fmt(text):
        return str(text).replace(str(self.root),'<tmp>').replace(str(Path.cwd()),'<repo>')
    def metadata(p):
        s=p.lstat()
        return [oct(stat.S_IMODE(s.st_mode)),s.st_nlink,s.st_uid==os.geteuid()]
    def contents(folder):
        return sorted([metadata(f),f.read_text().strip()] for f in (state/folder).glob('*') if f.is_file() and not f.is_symlink())
    decision=self.decision_file(args[1]) if args and args[0]=='--decision' else None
    used=decision and decision.with_suffix('.used')
    claims=contents('repair-rounds')
    subject=self.id()
    fault={k:self.env.get(k) for k in ('FIXTURE_START_FAULT','FIXTURE_TERMINAL_FAULT','FIXTURE_HOOK_MARK_FAULT','FAKE_START_STATE','FIXTURE_OWNER_EXPIRES') if k in self.env}
    ledger=Path(self.env['ORCA_LEDGER'])
    rows=self.records('ORCA_LEDGER')
    observed.append(dict(test=subject,subtest=str(self._subtest) if self._subtest else '',fault=fault,code=result.returncode,
        stdout=fmt(result.stdout),stderr=fmt(result.stderr),calls=[fmt(' '.join(c['args'])) for c in self.records('CALLS')[begin:]],
        ledger_mode=metadata(ledger) if ledger.exists() else None,
        ledger=[{k:r.get(k) for k in ('dispatch','dispatch_event','outcome','approver','reason','selected','model_launched','worktree_created','quota_task','repair_round')} for r in rows],
        decision=metadata(decision) if decision and decision.exists() else None,used=metadata(used) if used and used.exists() else None,
        same_link=bool(used and used.exists() and used.samefile(decision)),claims=claims,
        directories=sorted([fmt(p.relative_to(state)),metadata(p)[0]] for p in state.rglob('*') if p.is_dir() and not p.is_symlink())))
    return result
DispatchTest.launch=launch
'''
def run():
    work,kit,side=sys.argv[1:4]
    ids=json.loads((HERE/'parity/equivalent.json').read_text())['differences']
    regex='^('+'|'.join(map(re.escape,ids))+')$'
    if '--all' in sys.argv:regex=r'^tests\.test_(dispatch|quota_cli)\.'
    elif '--trace' not in sys.argv:regression.RUN=regression.RUN.replace("result = unittest",TRACE+"\nresult = unittest")
    old=dispatch_doubles.service_doubles
    def instrument(src,base,repo):
        old(src,base,repo)
        inject(src,base,repo)
    if side=='fault':dispatch_doubles.service_doubles=instrument
    argv=['.'] if side=='v9' else [kit]
    shard=sys.argv[sys.argv.index('--all')+1] if '--all' in sys.argv else '0/1'
    sys.argv=['regression',*argv,shard,regex,'--deny-host-inventory']
    if side!='v9':sys.argv+=['--fixture-account',work,'--fixture-services']
    sys.exit(regression.main())

if __name__=='__main__':run()

