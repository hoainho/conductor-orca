"""Run the service comparison in new scratch locations. Never overwrite captured evidence."""
import argparse, concurrent.futures, json, os, subprocess, sys, tempfile
from pathlib import Path

HERE=Path(__file__).resolve().parent
ROOT=HERE.parent
PY=[sys.executable,"-IB"]
OFFLINE=["/usr/bin/sandbox-exec","-p","(version 1)(allow default)(deny network*)"]

def main():
    os.umask(0o077)
    parser=argparse.ArgumentParser()
    parser.add_argument("archive",type=Path)
    parser.add_argument("--regressions",action="store_true")
    parser.add_argument("--timings",action="store_true")
    parser.add_argument("--meter",action="store_true",help="three real 30-second polling intervals")
    a=parser.parse_args()
    if sys.platform!="darwin": sys.exit("This runner uses the macOS denial profile and toolchain")
    parent=ROOT/".scratch"
    if parent.is_symlink():sys.exit("unsafe scratch")
    parent.mkdir(exist_ok=True)
    out=Path(tempfile.mkdtemp(dir=parent,prefix="validation-"))
    print(out,flush=True)
    env=dict(os.environ,PYTHONDONTWRITEBYTECODE="1",GIT_OPTIONAL_LOCKS="0")
    def test(label,name,*args,offline=False,permit_failure=False):
        filename=out/label
        script=ROOT/name if "/" in name else HERE/(name+".py")
        with filename.open("wb") as log,(out/(label+".stderr")).open("wb") as err:
            r=subprocess.run([*(OFFLINE if offline else []),*PY,script,*args],cwd=ROOT,env=env,stdout=log,stderr=subprocess.STDOUT if name=="regression" else err)
        if not permit_failure:r.check_returncode()
        print(label,r.returncode,flush=True)
        return filename
    work,kit=map(Path,test("paths","rebuild",a.archive.resolve()).read_text().splitlines())
    test("manifest.json","independent_manifest",work,kit)
    for tool in ["standalone_cases","patch_cases","export_cases","session_cases","observer_cases"]:
        test(tool+".txt",tool,work)
    for tool in ["public_cases","routes_cases","claude_cases","glue_cases"]:
        test(tool+".txt",tool,work,kit)
    test("route.txt","route_cases",work)
    test("flags.txt","flag_cases",work)
    test("receipts.json","receipt_cases",work)
    for tool in ["diagnostic_cases","external_cases","installed_external","no_provider_cases","guard_integration","installer_service_cases","run_cases"]:
        test(tool+".json",tool,work,kit)
    if a.meter:test("meter.json","run_cases",work,kit,"--slow")
    for directory in ["bin","native-bin"]:
        test("compat-"+directory+".txt","tests/compatibility/run.py","--candidate-bin",kit/directory,offline=True)
    for name in ["entrypoints","workflows","git_cases","differential","health","fault_cases","state_cases","launcher_cases","wrapper_control"]:
        test(name+".txt",name,kit,offline=True)
    expected=test("original.txt","install_cases",kit,offline=True,permit_failure=True)
    text=(out/"original.txt.stderr").read_text()
    if "AssertionError:" not in text or ".conductor-orca/bin/" not in text:sys.exit("inspect original installer comparison")
    if a.regressions:
        def shard(side,i):
            extra=["--fixture-account",work] if side=="account" else []
            return test(f"{side}-{i}.log","regression",ROOT if side=="v9" else kit,f"{i}/5",".",*extra,permit_failure=True)
        runs={}
        for side in ("v9","release","account"):
            with concurrent.futures.ThreadPoolExecutor(5) as executor:
                runs[side]=list(executor.map(lambda i:shard(side,i),range(5)))
            if side!="v9":test(side+".json","service_results",*runs["v9"],"--",*runs[side])
        for side,src in (("v9",ROOT),("candidate",kit)):
            test("process-"+side+".txt","regression",src,"0/1","test_v7_approval_uses|test_v8_cli_real_lsof|test_v8_daily_run_removes|test_n4_launchagent","--fixture-ps")
        test("objects.json","maintenance",kit)
        test("snapshot.json","snapshot_pairs",kit)
    if a.timings:
        for case in ("pick","alert-stub","report"):
            test(case+".json","pickbench",kit,"--public","--case",case)
        test("report-git.json","gitbench",kit)
        test("paired.json","compare",kit,"--samples","31","--public")
        test("paths.json","pathbench",kit)
        test("installed.json","wrapper_bench",work,kit)
        test("service-cost.json","service_bench",work,kit,offline=True)
    print("Review the original wrapper failure and both regression outcome maps before drawing conclusions.")
if __name__=="__main__":main()
