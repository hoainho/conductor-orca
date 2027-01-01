"""Read-only handoff inputs, synthetic user projects, real Python then Blood commands."""
import json
import os
from pathlib import Path
import sys
import tempfile

sys.path.insert(0, str(Path(__file__).resolve().parent))
from package_check import HEAD, RECORD, clean_clone, identity
from private_service import digest, queue_service, verify_dependencies
from run import Case, PINS, UP, DOWN, check, checkout, git, same, stage, tree


class Recipe(Case):
    def installer(self, verb, *flags, legacy=False, **kwargs):
        if legacy and verb == "install" and not (self.mark/"manifest.json").exists():
            opts = ["--with-omp-rules"] if "--with-omp-rules" in flags else []
            plan = super().installer("plan", *opts, legacy=True)
            check(plan["verdict"] == "planned", "historical preview")
            result = super().installer("install", *opts, legacy=True)
            self.observations["python_fresh"] = {
                k:dict(verdict=v["verdict"], advisory=v.get("blood_upgrade"), actions=len(v["actions"]))
                for k,v in (("plan",plan), ("install",result))}
            return result
        return super().installer(verb, *flags, legacy=legacy, **kwargs)

    def reference(self, rules):
        fx = self.old / "tests/fixtures"
        self.env.update(POLICY_DIR=str(fx/"policy"), OMP_CONFIG=str(fx/"omp.yml"))
        self.setup(rules)
        self.verify(True)
        self.observations.update(recorded_commit=self.rev, verify_before=True)
        before = tree(self.target, identity=True)
        self.installer("detect","--probe","--require","toolkit:usable",legacy=True)
        same(before, tree(self.target, identity=True), "probe")
        self.observations["toolkit_usable"] = True
        del self.env["POLICY_DIR"], self.env["OMP_CONFIG"]
        self.seed()
        self.verify(True)
        check(self.legacy_only_probe(), "original launcher")
        self.manifest = self.mark / "manifest.json"
        self.pristine = self.manifest.read_bytes()

    def unsupported(self):
        original = tree(self.target, identity=True)
        for verb in ("plan","install"):
            r = self.installer(verb, UP, self.old, port=True, code=2)
            same(original, tree(self.target, identity=True), "unsupported " + verb)
            check(r["verdict"] == "refused" and "Unsupported recorded revision" in r["error"]
                  and "never relabel" in r["error"], "unsupported guidance")
            self.observations["blood_"+verb] = dict(rc=2, error=r["error"], unchanged=True)
        check(not self.index.exists() and not self.backup.exists(), "unwanted migration files")
        self.continuity()
        self.verify(True)
        check(self.legacy_only_probe(), "historical execution")
        same(original, tree(self.target, identity=True), "after refusal")
        self.append(dict(self.record, item=802, dispatch="ctx_continue", outcome="failed"), False)
        check(self.pristine == self.manifest.read_bytes(), "manifest changed")
        self.observations.update(unchanged_entries=len(original), python_after_refusal=True,
                                 ledger_lines=len(self.ledger.read_bytes().splitlines()))
        for response in self.observations["python_fresh"].values():
            check(all(x in response["advisory"] for x in
                      ("Python reference only", "not a supported", "blood/BUILD.md", "docs/install.md",
                       "Never relabel")), "missing fresh source advisory")

    def migrate(self):
        plan = self.installer("plan", UP, self.old, port=True)
        check(plan["verdict"] == "planned" and plan["memory"]["pending_task_records"] == 1,
              "upgrade preview")
        result = self.installer("install", UP, self.old, port=True)
        check(result["verdict"] == "installed", "upgrade")
        self.continuity()
        self.check_backup()
        self.check_memory(result, 2, 2)
        self.observations.update(initial_server_matches=self.observations["server_confirmed"],
                                 pending_tasks=plan["memory"]["pending_task_records"])
        self.verify(False)
        self.native_identity()
        check(self.no_python(), "verify requires Python")
        before = tree(self.target, identity=True)
        again = self.installer("install", UP, self.old)
        check(again["verdict"] == "unchanged", "repeat")
        same(before, tree(self.target, identity=True), "repeat upgrade")
        self.check_memory(again, 2, 0)
        self.append(dict(self.record, item=803, dispatch="ctx_new", outcome="failed"), True)
        self.prior = tree(self.state, identity=True)
        self.wait_after_write()
        self.continuity()
        status = self.installer("plan","--status")
        check(status["verdict"] == "ready" and status["memory"]["pending_task_records"] == 1,
              "pending task lost")
        self.observations.update(after_append=self.observations["server_confirmed"],
                                 repeated_upgrade="unchanged", status="ready")
        before = tree(self.index, identity=True)
        check(self.installer("plan", DOWN, self.old)["verdict"] == "planned", "rollback plan")
        check(self.installer("install", DOWN, self.old)["verdict"] == "rolled_back", "rollback")
        self.restored()
        same(before, tree(self.index, identity=True), "side index")
        check(self.pristine == self.manifest.read_bytes(), "bad restored manifest")
        self.append(dict(self.record, item=804, dispatch="ctx_restored", outcome="abandoned"), False)
        check(len(self.ledger.read_bytes().splitlines()) == 4, "missing records")
        self.observations.update(historical_verify_after=True, ledger_lines=4, original_manifest=True)


def new_paths(base, source, package, deps):
    """The native fresh path uses only package fixtures. Repeat the documented pin with exports retained."""
    from reinstall import cycle
    for name in ("home","tmp"):
        (base/name).mkdir()
    kit, release = stage(base, package.resolve())
    check(release["base_commit"] == HEAD, "wrong package")
    pg, brain = deps/"pg", deps/"nano-brain"
    report = dict(release=release, dependencies=verify_dependencies(pg, brain), cases={})
    with queue_service(base, pg, brain, kit/"libexec/conductor-memory") as (port, proc, cfg):
        report["service"] = cfg
        for label in ("fresh-native", "doc-pin-exports-retained"):
            data = report["cases"][label] = {}
            try:
                if label=="fresh-native":
                    before = tree(kit, identity=True)
                    c = Case(base, kit, kit, label, (port,proc,True), data)
                    cycle(c, False)
                    check(c.no_python(), "native verify")
                    same(before, tree(kit, identity=True), "package changed")
                    data.update(package_only=True, result="pass")
                else:
                    trusted = clean_clone(base, source, "full")
                    old = base/"permanent reference"
                    git(base, "-C", trusted, "clone", "--no-local", "--no-tags",
                        "--revision="+PINS["main"], trusted, old)
                    check(git(base, "-C", old, "rev-parse", "HEAD")==PINS["main"], "wrong user pin")
                    before = tree(old, identity=True)
                    c = Recipe(base, kit, old, label, (port,proc,True), data)
                    c.reference(True)
                    c.env.update(POLICY_DIR=str(old/"tests/fixtures/policy"),
                                 OMP_CONFIG=str(old/"tests/fixtures/omp.yml"))
                    c.migrate()
                    same(before, tree(old, identity=True), "historical files")
                    data.update(result="pass", exports_retained_for_upgrade=True)
            except Exception as exc:
                data.update(result="fail", error=str(exc))
            print(label, data["result"], data.get("error",""), file=sys.stderr)
    report["service_stopped"] = proc.returncode == 0
    return report


def run(base, source, package, deps):
    for name in ("home","tmp"):
        (base/name).mkdir()
    check(os.environ.get("QA_MIGRATION_HISTORY"), "provide historical objects")
    kit, release = stage(base, package.resolve())
    check(release["base_commit"] == HEAD, "wrong package")
    trusted = clean_clone(base, source, "trusted full")
    reference = clean_clone(base, source, "fresh Python")
    old = base / "pinned reference"
    git(base, "-C", trusted, "clone", "--no-local", "--no-tags", "--revision="+PINS["main"], trusted, old)
    check(git(base, "-C", old, "rev-parse", "HEAD")==PINS["main"], "documented clone")
    paths = {"source":reference, "doc-pin":old}
    for key,pin in PINS.items():
        paths[key] = checkout(base, kit, key, pin)
    pg, brain = deps/"pg", deps/"nano-brain"
    report = dict(release=release, dependencies=verify_dependencies(pg, brain), cases={})
    with queue_service(base, pg, brain, kit/"libexec/conductor-memory") as (port, proc, cfg):
        report["service"] = cfg
        for name,path in paths.items():
            original = tree(path, identity=True)
            for rules in ([True] if name == "doc-pin" else [True, False]):
                label = name + ("-rules" if rules else "-normal")
                data = report["cases"][label] = {}
                c = Recipe(base, kit, path, label, (port,proc,True), data)
                try:
                    c.reference(rules)
                    if name == "source":
                        check(c.rev == HEAD, "unqualified pin")
                        c.unsupported()
                    else:
                        check(c.rev == PINS["main" if name=="doc-pin" else name], "wrong pin")
                        c.migrate()
                    same(original, tree(path, identity=True), "reference checkout")
                    check(digest(kit/"blood-release.json") == RECORD, "release record changed")
                    data.update(result="pass", unchanged_reference_entries=len(original))
                except Exception as exc:
                    data.update(result="fail", error=str(exc))
                print(label, data["result"], data.get("error",""), file=sys.stderr, flush=True)
    report["service_stopped"] = proc.returncode == 0
    identity(base, reference, clean=True)
    return report


if __name__=="__main__":
    os.umask(0o077)
    with tempfile.TemporaryDirectory(dir="/private/tmp", prefix="qamig-") as tmp:
        runner = new_paths if sys.argv[4:] == ["--new"] else run
        report = runner(Path(tmp), *[Path(x).resolve() for x in sys.argv[1:4]])
        print(json.dumps(report,indent=2,sort_keys=True).replace(tmp,"$TMP"))
        sys.exit(int(any(d["result"]!="pass" for d in report["cases"].values())))
