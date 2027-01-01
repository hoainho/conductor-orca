"""Frozen operator comparison. --check runs an untimed lifecycle preflight only."""
from pathlib import Path
import argparse
import json
import os
import shutil
import sys
import tempfile
import time
from types import SimpleNamespace

HERE = Path(__file__).resolve().parent
sys.path[:0]=[str(HERE),str(HERE.parent)]
import compare_ops as bench
import frozen_lifecycle as frozen
from frozen_lifecycle import life

CTRL = HERE.parents[2]/".scratch/rebuild-djvduw7b/source/.scratch/candidate-m69gw8uq/toolkit"
OUT = HERE/"final-61b118af.json"


class FrozenBench(bench.Bench):
    def __init__(self, base, port, args, data):
        args.baseline, args.native, args.toolkit = False, None, args.release
        frozen.exact_init(self,base,SimpleNamespace(server_port=port,calls=[]),args)
        self.rows,self.data,self.round,self.measured = data["samples"],data,0,False
        self.kits = dict(v9=self.clone("oracle",bench.V9),control=self.clone("historical",bench.V9),
                         release=self.tk)
        self.main = self.clone("main",bench.MAIN)
        control = self.kits["control"]
        exe = control/"native-bin/conductor-install"
        exe.parent.mkdir()
        shutil.copy2(args.control/"native-bin/conductor-install",exe)
        for name in bench.TOOLS:
            shutil.copy2(args.control/"bin"/name,control/"bin"/name)
        for rel in [*("native-bin/"+name for name in bench.TOOLS), "conductor_orca/launch",
                    "libexec/conductor-memory"]:
            path = control/rel
            path.parent.mkdir(exist_ok=True)
            if not path.exists():
                os.link(exe,path)
            bench.pin(path,bench.SPEC["control_sha256"])
            bench.pin(self.tk/rel,life.NATIVE)
        data["installer_sha256"] = {arm:bench.digest(folder/("bin" if arm=="v9" else "native-bin")/"conductor-install")
                                    for arm,folder in self.kits.items()}
        assert data["installer_sha256"]["v9"] == "a01d6901ace54cdda7a54cd919b7b14318f0b0c346009107b2f1f1ecd87ebb69"
        self.fx=self.kits["v9"]/"tests/fixtures"
        self.inputs=["--policy-dir",self.fx/"policy","--omp-config",self.fx/"omp.yml"]
        # Every CLI receives the very same external v9 policy and ledger input.
        # Preserve and record the package's distinct internal self-test files.
        data["fixture_sha256"], data["packaged_fixture_sha256"] = {}, {}
        for path in [self.fx/"omp.yml",self.fx/"task-spec.yaml",self.fx/"worker-report.json",
                     self.fx/"ledger-record.json",*sorted((self.fx/"bin").glob("fake-*")),
                     *sorted((self.fx/"policy").rglob("*.json"))]:
            name=str(path.relative_to(self.fx))
            shipped=self.tk/"tests/fixtures"/name
            assert (control/"tests/fixtures"/name).read_bytes()==path.read_bytes()
            data["fixture_sha256"][name]=bench.digest(path)
            data["packaged_fixture_sha256"][name]=bench.digest(shipped)
            if name in ("omp.yml","ledger-record.json","policy/providers.json"):
                assert path.read_bytes().replace(b"claude-sonnet-5-6:",b"claude-sonnet-5-5:")==shipped.read_bytes()
            else:
                assert path.read_bytes()==shipped.read_bytes(), name
        self.titled = self.base/"titled.json"
        row = json.loads((self.fx/"ledger-record.json").read_bytes())
        assert "task" not in row
        row["task"] = "Task outcome"
        self.titled.write_text(json.dumps(row, sort_keys=True)+"\n")
        data["frozen"] = dict(revision=frozen.REV, tree=frozen.TREE, manifest=frozen.SUM,
                            archive=frozen.TAR, titled_sha256=bench.digest(self.titled),
                            adapter_sha256=bench.digest(Path(__file__).resolve()),
                            lifecycle_sha256=bench.digest(Path(frozen.__file__)),
                            restore_sha256=bench.digest(Path(life.__file__)))
        print("frozen inputs",data["frozen"])

    def run(self, argv, code=0, env=None, usage=False):
        if Path(argv[0]).name=="ledger-append" and argv[1]==self.fx/"ledger-record.json":
            argv = [argv[0],self.titled]
        if self.data["dedicated"]:
            return super().run(argv,code,env,usage)
        return bench.Fixture.run(self,argv,code,env,usage)

    def check(self):
        # No timed loops. Confirm one identical titled append per arm and a
        # non-null, untrusted result for the dedicated run's exact query.
        for arm in bench.ARMS:
            self.project("check "+arm)
            self.call("plan","planned",*self.inputs,tk=self.kits[arm],
                      env=self.port if arm=="release" else {})
            self.call("install","installed",*self.inputs,tk=self.kits[arm],
                      env=self.port if arm=="release" else {})
            self.call("verify","pass",tk=self.kits[arm])
            self.run([self.mark/"bin/ledger-append",self.fx/"ledger-record.json"])
            rows=(self.state/"orca-ledger.jsonl").read_text().splitlines()
            assert len(rows)==1 and json.loads(rows[0])["task"]=="Task outcome"
            if arm=="release":
                time.sleep(2)
                hit=self.call("plan","ready","--recall","task outcome")["memory"]
                assert hit["recall_status"]=="matched" and hit["nearest"]["trusted"] is False
                assert hit["embedded"]==hit["local_vectors"]==hit["server_embedded"]==1
            else:
                assert not (self.mark/".blood-index").exists()
            print("untimed append passed", arm)


def run(dedicated):
    assert bench.digest(frozen.ROOT/"SHA256SUMS")==frozen.SUM
    frozen.validate(frozen.ROOT/"toolkit")
    with tempfile.TemporaryDirectory(dir="/private/tmp",prefix="ops-pin-") as tmp:
        base = Path(tmp)
        kit = frozen.unpack(base)
        life.PINS = {(kit/p.relative_to(life.KIT) if p.is_relative_to(life.KIT) else p):pin
                     for p,pin in life.PINS.items()}
        life.KIT = kit
        for path,pin in life.PINS.items():
            assert not path.is_symlink() and bench.digest(path)==pin
        args = SimpleNamespace(release=kit, sha=life.NATIVE, control=CTRL, prefix=life.PREFIX,
                               guide=life.PINS[kit/"docs/blood-upgrade.md"])
        bench.check_inputs(args)
        # Use the archive's own Git identity, with no overwriting of read-only launchers.
        if dedicated:
            assert not OUT.exists()
            bench.Bench=FrozenBench
            sys.argv=["compare_ops.py","--dedicated","--release",str(kit),"--sha",args.sha,
                      "--guide",args.guide,"--control",str(CTRL),"--prefix",str(args.prefix),
                      "--out",str(OUT)]
            bench.main()
        else:
            with frozen.private_services(base,False) as (_,port):
                work=base/"trial"
                work.mkdir()
                b=FrozenBench(work,port,args,dict(samples=[],dedicated=False))
                b.check()
                assert not b.rows


if __name__=="__main__":
    parser=argparse.ArgumentParser(description=__doc__)
    mode=parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--check",action="store_true")
    mode.add_argument("--dedicated",action="store_true")
    if not __debug__ or sys.platform!="darwin":
        parser.error("Darwin with assertions required")
    os.umask(0o077)
    run(parser.parse_args().dedicated)
