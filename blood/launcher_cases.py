"""Exercise public sh/Python launchers through paths containing spaces and symlinks."""
import hashlib
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tests/compatibility"))
from surface import COMMANDS


def tree(root):
    return {p.relative_to(root):(p.stat().st_mode,hashlib.sha256(p.read_bytes()).digest() if p.is_file() else None)
            for p in root.rglob("*")}


def main(candidate):
    with tempfile.TemporaryDirectory(prefix="CLI paths ") as d:
        base = Path(d).resolve()
        toolkit, home, tools = base / "tool kit", base / "home", base / "link bin"
        home.mkdir()
        tools.mkdir()
        (tools / "python3").symlink_to(sys.executable)
        for folder in ("bin","native-bin","conductor_orca","hooks/claude-code","config"):
            shutil.copytree(candidate / folder,toolkit / folder)
        for name in COMMANDS:
            (tools / name).symlink_to(toolkit / "bin" / name)
        env = dict(HOME=str(home), TMPDIR=str(home), LC_ALL="C", PATH=str(tools),
                   PYTHONDONTWRITEBYTECODE="1", PYTHONNOUSERSITE="1", PYTHONUTF8="1")
        before = tree(base)

        def run(*args):
            p = subprocess.run([*args,"--help"],cwd=home,env=env,stdin=subprocess.DEVNULL,
                               capture_output=True,timeout=10)
            assert p.returncode == 0 and not p.stderr, (args,p.stderr)
            return p.stdout
        for name in COMMANDS:
            expected = run(sys.executable, "-I", "-B", ROOT / "bin" / name)
            assert run(toolkit / "bin" / name) == expected, (name,"direct")
            assert run(name) == expected, (name,"symlink")
            assert run(sys.executable, "-I", "-B", "-c",
                "import runpy,sys; sys.argv=sys.argv[1:]; runpy.run_path(sys.argv[0],run_name='__main__')",
                toolkit / "bin" / name) == expected, (name,"runpy")
        assert tree(base) == before
        print("relocated direct, symlink and runpy help matched without writes",len(COMMANDS))


if __name__ == "__main__":
    os.umask(0o077)
    main(Path(sys.argv[1]).resolve())
