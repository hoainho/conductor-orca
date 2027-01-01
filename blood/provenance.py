"""Record source and runtime identities independently of the build directory."""
import hashlib
import json
from pathlib import Path
import subprocess
import sys

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
sys.path.insert(0, str(HERE))
from build import BASE, VERSION, SHA256, NATIVE


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def manifest(candidate):
    for root in (ROOT,candidate):
        assert subprocess.check_output(["git","-C",root,"rev-parse","HEAD"], text=True).strip() == BASE
    subprocess.run(["git","-C",ROOT,"diff","--exit-code","HEAD"],check=True)
    subprocess.run(["git","-C",candidate,"diff","--check"],check=True)
    frozen = {
        "tests/compatibility/baseline.json": "0874738b8cb98cd7e1cbed9f077ca127b7067455115caa0f648739fc9fd99d0f",
        "tests/compatibility/expected.json": "e58e96c5766f3eac0caa2c838cc0bad907a627bdf3f3731f8f062488bfe85714",
    }
    assert all(digest(ROOT / path) == value for path,value in frozen.items())
    source = {str(path.relative_to(ROOT)):digest(path) for path in sorted(HERE.rglob("*"))
              if path.is_file() and path.suffix in {".py",".c",".h",".blood",".patch",".in"}}
    runtime = {str(path.relative_to(candidate)):digest(path)
               for folder in ("bin","native-bin","conductor_orca","hooks/claude-code")
               for path in sorted((candidate / folder).rglob("*"))
               if path.is_file() and "__pycache__" not in path.parts}
    assert {p.name for p in (candidate / "native-bin").iterdir()} == set(NATIVE)
    assert len({runtime["native-bin/"+name] for name in NATIVE}) == 1
    return dict(base=BASE, blood=VERSION, release_sha256=SHA256, frozen=frozen, sources=source, runtime=runtime)


if __name__ == "__main__":
    print(json.dumps(manifest(Path(sys.argv[1]).resolve()), indent=2))
