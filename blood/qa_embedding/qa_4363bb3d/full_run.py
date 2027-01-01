"""Include the v2-only staged configuration, preserving fixture executable modes."""
import sys
import runpy
import shutil
from pathlib import Path
HERE=Path(__file__).resolve().parent
sys.path.insert(0,str(HERE))
import runner
from runner import release,sha


def complete(fx,src):
    manifest=runner.prepare(fx,src)
    for name in ('config/protected-worktrees.txt','config/retention.json','config/routing-rules.json',
                 'ops/observability/omp-telemetry-on.yml','AGENTS.md','README.md'):
        dest=fx.kit/name
        dest.parent.mkdir(parents=True,exist_ok=True)
        shutil.copy2(src/name,dest)
        assert sha(dest.read_bytes())==sha((src/name).read_bytes())
    for file in (src/'tests/fixtures/bin').iterdir():
        dest=fx.kit/file.relative_to(src)
        assert sha(file.read_bytes())==sha(dest.read_bytes())
        dest.chmod(file.stat().st_mode&0o777)
    return manifest


release.Release.prepare=complete
if __name__=='__main__':
    name=sys.argv.pop(1)
    if name=='runner':
        if sys.argv[1]=='blind':
            runner.observe()
        runner.package.main()
    else:
        assert name in ('profile_run','targeted','diagnostics','dispatch','unavailable','refresh','controls')
        runpy.run_path(str(HERE/(name+'.py')),run_name='__main__')
