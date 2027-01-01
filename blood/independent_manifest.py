"""Describe and verify the actual runtime boundary of each generated command."""
from pathlib import Path
import hashlib
import json
import os
import platform
import subprocess
import sys

HERE=Path(__file__).resolve().parent
sys.path.insert(0,str(HERE))
from build import ROOT,BASE,NATIVE,SHA256,VERSION
from standalone_build import COMMANDS


def digest(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream,"sha256").hexdigest()


def output(*args):
    return subprocess.check_output(args,text=True).strip()


def manifest(work,candidate):
    commands={}
    assert output("git","-C",ROOT,"rev-parse","HEAD")==BASE
    subprocess.run(["git","-C",ROOT,"diff","--exit-code",BASE],check=True)
    resources={}
    for package,header,lib in [("libyaml","yaml.h","libyaml.a"),("pcre2","pcre2.h","libpcre2-8.a")]:
        info=Path("/opt/homebrew/opt")/package
        resources[package]=dict(version=info.resolve().name,header=digest(work/"src"/header),
                                library=digest(work/"src/lib"/lib))
    for name in NATIVE:
        binary=candidate/"native-bin"/name
        libs=[line.strip().split(" (compatibility")[0] for line in output("otool","-L",binary).splitlines()[1:]]
        python=any("python" in lib.lower() for lib in libs)
        assert python==(name not in COMMANDS),(name,libs)
        if name in COMMANDS:
            assert digest(work/"bin"/name)==digest(binary)
            assert not any(" _Py" in l or " __Py" in l for l in output("nm","-u",binary).splitlines())
        commands[name]=dict(embedded_python=python,linked=libs,sha256=digest(binary),
                            public_launcher=digest(candidate/"bin"/name),git_blob=output("git","hash-object",binary))
    source_files=[p for p in HERE.rglob("*") if p.is_file() and
                  not {"independent","vertical","runtime","services","parity","faults","__pycache__"}.intersection(p.parts)
                  and p.suffix not in (".json",".md")]
    source_files.extend(p for p in (ROOT/"tests/compatibility").iterdir() if p.is_file())
    source_files.extend((ROOT/"schemas").glob("*.json"))
    source_files.extend(ROOT/p for p in ("config/routing-rules.json","ops/observability/omp-telemetry-on.yml","conductor_orca/glue.py"))
    return dict(reference=BASE,compiler=output(work/"compiler/blood","--version"),archive_sha256=SHA256,
                host=dict(machine=platform.machine(),kernel=platform.release(),cpu=output("sysctl","-n","machdep.cpu.brand_string"),
                          logical=os.cpu_count(),memory_bytes=int(output("sysctl","-n","hw.memsize")),git=output("git","--version"),
                          clang=output("clang","--version").splitlines()[0],python=platform.python_version()),
                static_resources=resources,commands=commands,source_sha256={str(f.relative_to(ROOT)):digest(f) for f in sorted(source_files)})


if __name__=="__main__":
    print(json.dumps(manifest(*[Path(arg).resolve() for arg in sys.argv[1:]]),indent=2))
