"""Check the reached module graph for synthetic CLI scenarios in isolated Python."""
import json
from pathlib import Path
import subprocess
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT / "tests/compatibility"))
import run as fixture

DRIVER = """
import sys,runpy,json
sys.argv=sys.argv[1:]
try:
    runpy.run_path(sys.argv[0],run_name='__main__')
finally:
    print(json.dumps(sorted(m for m in sys.modules if m.startswith('conductor_orca.'))),file=sys.stderr)
"""


def main(candidate):
    observed = {}
    with tempfile.TemporaryDirectory(prefix="import graph ") as d:
        home = Path(d).resolve()
        env = dict(fixture.setup(home),WORKERS="0",DELIVERY="ok")
        expected = json.loads((fixture.HERE / "expected.json").read_text())
        for name,command,reading,*_ in fixture.cases()["read"]:
            if name not in ("pick","report","report-many","alert-stub","gate-preview"):
                continue
            fixture.write(home / "usage.json",reading)
            tool,*args = command.split()
            proc = subprocess.run([sys.executable,"-I","-B","-c",DRIVER,candidate / "bin" / tool,*args],
                                  env=env,cwd=home,capture_output=True,stdin=subprocess.DEVNULL,timeout=10)
            assert proc.returncode == expected[name]["exit"] == 0, (name,proc.stderr)
            assert proc.stdout.decode().replace(str(home),"<home>") == expected[name]["stdout"], name
            observed[name] = json.loads(proc.stderr)
    for name in ("pick","report","report-many"):
        assert set(observed[name]).isdisjoint({"conductor_orca.quota","conductor_orca.cli_quota"})
    for module in ("conductor_orca.devin","conductor_orca.routing"):
        assert module not in observed["alert-stub"] and module in observed["gate-preview"]
    return observed


if __name__ == "__main__":
    print(json.dumps(main(Path(sys.argv[1]).resolve()),indent=2))
