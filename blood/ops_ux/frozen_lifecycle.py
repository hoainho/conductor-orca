"""Run the operator and recovery suites on private copies of the pinned frozen Git package."""
import argparse
import json
import time
from contextlib import contextmanager
from pathlib import Path
import os
import subprocess
import sys
import tempfile
from types import SimpleNamespace

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import communication
import guide_check
import operator_check
import queue_check
import restore_check as life

ROOT = Path("/private/tmp/cbnext.eyeTFReL/frozen")
REV = "61b118af88c4d0ac9758e32be0d4a5139fa918cd"
TREE = "74c9207d64f3584a6000b929793b2e7ee98ef1c6"
SUM = "80ca4189760f95e41bc3e94d734c6ce1215f57b96c5367cb6e69219deb787e72"
TAR = "495361935e23334ebb7685777033dc9eae452a3c032651008f7455cf2caf0f67"
ENV = dict(PATH=life.PATH, GIT_CONFIG_GLOBAL="/dev/null", GIT_CONFIG_NOSYSTEM="1",
           GIT_OPTIONAL_LOCKS="0", GIT_ALLOW_PROTOCOL="file", GIT_NO_LAZY_FETCH="1")
Fixture = communication.Fixture
original_init = Fixture.__init__


def validate(kit):
    records = (ROOT/"SHA256SUMS").read_text().splitlines()
    assert len(records) == 292
    for row in records:
        expected, name = row.split("  ", 1)
        if name == "toolkit.tar":
            assert expected == TAR == life.filehash(ROOT/name)
            continue
        rel = Path(name).relative_to("toolkit")
        assert ".." not in rel.parts and life.filehash(kit/rel) == expected, name
    actual = subprocess.check_output(["/usr/bin/git","rev-parse","HEAD","HEAD^{tree}"],
                                     env=ENV,cwd=kit,text=True).splitlines()
    assert actual == [REV,TREE]
    print("manifest 292/292, Git", *actual)


def unpack(folder):
    assert life.filehash(ROOT/"toolkit.tar")==TAR
    subprocess.run(["/usr/bin/tar","-xf",ROOT/"toolkit.tar"],env=ENV,cwd=folder,check=True)
    validate(folder/"toolkit")
    return folder/"toolkit"


def exact_init(self, base, db, args):
    # Preserve the inherited sandbox and harness, then replace the staging
    # skeleton before any command executes. No source checkout is modified.
    original_init(self, base, db, args)
    self.tk.rename(base/"unused-stage")
    unpack(base).rename(self.tk)
    assert self.fx.is_dir()


class Current(operator_check.Current):
    def call(self,*args,**kwargs):
        obj = Fixture.call(self,*args,**kwargs)
        m = obj.get("memory")
        if m is not None:
            assert m["model"] == operator_check.MODEL
            assert m["preprocessing"] == "apple-lexical-en1-vi-hf2"
            assert m["stored_model_label"] == "unverified"
        return obj


def same_file(src,dst):
    # The archived guide is already present and read-only.
    assert src.read_bytes() == dst.read_bytes()


def interrupted(f):
    f.project("fresh with rules")
    flags = [*f.inputs, "--with-omp-rules"]
    f.call("plan", "missing_prerequisite", *flags, code=3)
    for i in (1, 3):
        bad = flags.copy()
        bad[i] = f.base / "missing input"
        f.call("plan", "missing_prerequisite", *bad, env=f.port, code=3)
    assert not f.mark.exists()
    memory = f.call("plan", "planned", *flags, env=f.port)["memory"]
    assert memory["server_check"] == "unverified" and memory["server_embedded"] is None
    profile = f.profile
    f.profile += f'(deny file-write-create (literal "{f.mark}/bin"))'
    try:
        error = f.call("install", "interrupted", *flags, env=f.port, code=5)
        assert "uninstall" in error["recovery"] and "verify" in error["recovery"]
    finally:
        f.profile = profile
    assert json.loads((f.mark / "manifest.json").read_bytes())["status"] == "pending"
    f.call("verify", "fail", code=1)
    f.call("install", "refused", *flags, env=f.port, code=2)
    f.call("uninstall", "uninstalled")
    f.call("plan", "planned", *flags, env=f.port)
    f.call("install", "installed", *flags, env=f.port)
    f.call("verify", "pass")
    f.status(0, 0, 0)
    f.run([f.mark / "bin/ledger-append", f.fx / "ledger-record.json"])
    # Observe the documented automatic refresh without an explicit reindex.
    deadline = time.monotonic() + 15
    while not any(p.name != "service" and not p.name.startswith(".")
                  for p in (f.mark / ".blood-index").iterdir()):
        if time.monotonic() >= deadline:
            raise AssertionError("no local checkpoint after ledger append")
        time.sleep(.1)
    time.sleep(1)
    f.status(1, 1, 1)
    memory = f.call("plan", "ready", "--recall", "project recovery")["memory"]
    assert memory["nearest"] is None and memory["recall_status"] == "no_informative_match"
    f.call("verify", "pass")
    f.call("uninstall", "uninstalled")
    assert (f.state / "orca-ledger.jsonl").is_file() and (f.mark / ".blood-index/service").is_file()
    print("fresh pending recovery, rules, automatic refresh, metadata-only abstention and retention passed")


def guide(f,kit):
    guide_check.shutil = SimpleNamespace(copy2=same_file)
    guide_check.guide(f,kit)
    # Exercise the unchanged historical sequence with the v2 abstention rule.
    interrupted(f)
    for rev in (communication.MAIN,communication.V9):
        guide_check.restored(f,rev)
    print("PASS guide", f.count, "closed-stdin calls")


@contextmanager
def private_services(base, negative):
    if negative:
        script = base/"negative.sh"
        text = life.RUNNER.read_text()
        line = '"$P/nano-brain" serve >'
        assert text.count(line)==1
        script.write_text(text.replace(line, '"$P/nano-brain" serve --serve-only >'))
        life.RUNNER = script
        life.PINS[script] = life.filehash(script)
        life.isolated_port = lambda root,kit,_:queue_check.isolated_port(root,kit,True)
    services=life.Services(base)
    try:
        with services.launch("negative" if negative else "regular") as root:
            yield root, services.port
    finally:
        services.clean()


def main(case):
    assert life.filehash(ROOT/"SHA256SUMS")==SUM
    validate(ROOT/"toolkit")
    with tempfile.TemporaryDirectory(prefix="ops-frozen-",dir="/private/tmp") as tmp:
        base = Path(tmp)
        kit = unpack(base)
        life.PINS = {(kit/p.relative_to(life.KIT) if p.is_relative_to(life.KIT) else p):pin
                     for p,pin in life.PINS.items()}
        life.KIT = kit
        for p,pin in life.PINS.items():
            assert p.is_file() and not p.is_symlink() and life.filehash(p)==pin, p.name
        Fixture.__init__ = exact_init
        if case=="protocol":
            sys.argv = ["operator_check.py",str(kit)]
            communication.Brain,communication.Fixture = operator_check.Provider,Current
            communication.main()
        elif case=="restore":
            work=base/"trial"
            work.mkdir()
            services=life.Services(work)
            try:
                failed=life.run(work,services)
            finally:
                services.clean()
            return int(bool(failed))
        elif case=="preflight":
            sys.path.insert(0,str(HERE/"comparison"))
            import compare_ops
            control = HERE.parents[1]/".scratch/rebuild-djvduw7b/source/.scratch/candidate-m69gw8uq/toolkit"
            args = SimpleNamespace(prefix=life.PREFIX,release=kit,control=control,sha=life.NATIVE,
                                   guide=life.PINS[kit/"docs/blood-upgrade.md"])
            print("comparison pins",compare_ops.check_inputs(args))
        else:
            negative=case=="negative"
            with private_services(base,negative) as (root,port):
                if case in ("queue","negative"):
                    sys.argv=["queue_check.py",str(kit),str(root)]+(["--serve-only"] if negative else [])
                    queue_check.main()
                else:
                    work=base/"test"
                    work.mkdir()
                    fixture=Current(work,SimpleNamespace(server_port=port,calls=[]),
                                    SimpleNamespace(toolkit=kit,native=None,baseline=False))
                    if case=="busy":
                        operator_check.busy(fixture,kit)
                    else:
                        guide(fixture,kit)
    return 0


if __name__=="__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("suite",choices=["preflight","protocol","queue","negative","guide","busy","restore"])
    if not __debug__ or sys.platform!="darwin":
        parser.error("Darwin with assertions required")
    os.umask(0o077)
    raise SystemExit(main(parser.parse_args().suite))
