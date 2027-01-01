"""Check the full help and argument errors for every command, byte for byte."""
import os
from pathlib import Path
import subprocess
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "tests/compatibility"), str(ROOT / "blood")]
from surface import COMMANDS, MODES
from build import NATIVE


def main(candidate):
    os.umask(0o077)
    assert set(p.name for p in (candidate / "native-bin").iterdir()) == set(NATIVE)
    counts = [0,0,0,0]
    with tempfile.TemporaryDirectory(prefix="entry checks ") as d:
        home = Path(d).resolve()
        env = dict(HOME=d, TMPDIR=d, PATH=d, COLUMNS="160", LC_ALL="C")
        for tool in COMMANDS:
            for args in [["--help"], *([mode,"--help"] for mode in MODES.get(tool,"").split()),
                         ["--fixture-invalid-option"]]:
                def launch(argv):
                    proc = subprocess.run([*argv, *args], env=env, cwd=home, capture_output=True,
                                          stdin=subprocess.DEVNULL, timeout=10)
                    assert not list(home.iterdir()), (tool, args)
                    return proc.returncode, proc.stdout, proc.stderr
                def script(root):
                    return launch([sys.executable, "-I", "-B", root / "bin" / tool])
                reference = script(ROOT)
                invalid = args[-1] != "--help"
                assert bool(reference[0]) == invalid
                assert reference == script(candidate), (tool,args,"compatibility")
                counts[int(invalid)] += 1
                if tool in NATIVE:
                    assert reference == launch([candidate / "bin" / tool]), (tool,args,"public")
                    direct = launch([candidate / "native-bin" / tool])
                    assert direct == reference, (tool,args,"native",reference,direct)
                    counts[2+int(invalid)] += 1
    print("help/error compatibility and native", counts)


if __name__ == "__main__":
    main(Path(sys.argv[1]).resolve())
