"""Focused check of the original Python identity before and after Blood commands."""
import json
import os
from pathlib import Path
import shutil
import sys
import tempfile

sys.path.insert(0, str(Path(__file__).resolve().parent))
from package_check import HEAD, RECORD, clean_clone, identity
from private_service import digest, queue_service, verify_dependencies
from reference_lifecycle import Recipe
from run import PINS, check, git, same, stage, tree


def owner(c):
    record = json.loads(c.manifest.read_bytes())["toolkit"]
    check(record["commit"] == c.rev and not record["dirty"] and
          record["root"] == str(c.old) and (c.mark / "toolkit").resolve() == c.old, "wrong owner")
    check(git(c.root, "-C", c.old, "rev-parse", "HEAD") == c.rev, "checkout drift")
    for name in ("bin/conductor-install", "bin/policy-check", "conductor_orca/launch.py",
                 "conductor_orca/install.py"):
        actual = git(c.root, "-C", c.old, "hash-object", "--no-filters", name)
        check(actual == git(c.root, "-C", c.old, "rev-parse", c.rev + ":" + name), "untracked executable")
    rows = [json.loads(x) for x in c.ledger.read_bytes().splitlines()]
    check(all(item["policy_commit"] == c.rev for item in rows) and rows[1] == c.pending,
          "ledger provenance or pending task")
    check(c.manifest.read_bytes() == c.pristine, "original manifest bytes")
    check(c.legacy_only_probe(), "wrong executable chain")
    return len(rows)


def exercise(c, rules, supported):
    original_source = tree(c.old, identity=True)
    c.reference(rules)
    check(owner(c) == 2, "expected old records")
    # Move the untouched baseline aside. Only the disposable copy is ever
    # exercised, at the same absolute path the Python installer recorded.
    baseline = c.root.parent / (c.root.name + "-untouched")
    c.target.rename(baseline)
    untouched = tree(baseline, identity=True)
    shutil.copytree(baseline, c.target, symlinks=True)
    same(tree(baseline), tree(c.target), "copied fixture")
    check(not (baseline / ".conductor-orca/manifest.json").samefile(c.manifest), "shared files")
    c.cfg = tree(c.mark, identity=True)["config.json"]
    c.prior = tree(c.state, identity=True)
    c.verify(True)
    c.continuity()
    before = tree(c.target, identity=True)
    flags = ["--policy-dir", c.old/"tests/fixtures/policy","--omp-config",c.old/"tests/fixtures/omp.yml"]
    if rules:
        flags.append("--with-omp-rules")
    reply = c.installer("plan", *flags, legacy=True)
    check(reply["verdict"] == "unchanged", "duplicate plan")
    if supported:
        c.migrate()
        check((c.backup/"original").read_bytes() == c.pristine, "snapshot identity")
    else:
        c.unsupported()
        check(c.observations["unchanged_entries"] == len(before), "incomplete comparison")
        check(not c.backup.exists() and not c.index.exists(), "unwanted Blood state")
    expected = 4 if supported else 3
    check(owner(c) == expected, "record count or provenance")
    original_bytes = (baseline / ".conductor-orca/state/orca-ledger.jsonl").read_bytes()
    check(c.ledger.read_bytes().startswith(original_bytes), "ledger prefix lost")
    same(tree(baseline, omit=(".conductor-orca/state/orca-ledger.jsonl",".conductor-orca/.blood-v1",
         ".conductor-orca/.blood-index")), tree(c.target, omit=(".conductor-orca/state/orca-ledger.jsonl",
         ".conductor-orca/.blood-v1",".conductor-orca/.blood-index")), "retained project")
    same(untouched, tree(baseline, identity=True), "original fixture")
    same(original_source, tree(c.old, identity=True), "original checkout")
    return dict(revision=c.rev, rules=rules, fresh_warning=all(x["advisory"] is not None
                for x in c.observations["python_fresh"].values()),
                repeat_preview=reply["verdict"], repeat_warning="blood_upgrade" in reply,
                exact_manifest_and_root=True, checkout_unchanged=True, baseline_unchanged=True,
                original_project_entries=len(before), ledger_prefix_and_pending_task_preserved=True,
                final_ledger_rows=expected, all_rows_stamped_original_commit=True,
                historical_execution_without_native=True, result="pass",
                **(dict(blood="upgraded and rolled back", initial_server_matches=c.observations["initial_server_matches"],
                        after_native_append=c.observations["after_append"], snapshot_original_manifest=True)
                   if supported else dict(blood="refused", plan=c.observations["blood_plan"],
                                          install=c.observations["blood_install"], no_snapshot_or_index=True)))


def run(base, source, package, deps):
    for sub in ("home","tmp"):
        (base/sub).mkdir()
    kit, release = stage(base, package)
    check(release["base_commit"] == HEAD, "expected current release")
    trusted = clean_clone(base, source, "full-source")
    pg, brain = deps/"pg", deps/"nano-brain"
    result = dict(release=release, dependencies=verify_dependencies(pg, brain), cases={})
    with queue_service(base, pg, brain, kit/"libexec/conductor-memory") as (port, proc, config):
        result["service"] = config
        for supported in (False,True):
            for rules in (False,True):
                name = ("main-" if supported else "current-") + ("rules" if rules else "normal")
                pin = PINS["main"] if supported else HEAD
                old = base/(name+" checkout")
                git(base, "-C", trusted, "clone", "--no-local", "--no-tags","--revision="+pin, trusted, old)
                check(git(base,"-C",old,"rev-parse","HEAD")==pin, "bad pin")
                if not supported:
                    identity(base,old,clean=True)
                result.setdefault("source_blobs",{})[pin] = {f:git(base,"-C",old,"rev-parse",pin+":"+f)
                    for f in ("bin/conductor-install","bin/policy-check","conductor_orca/launch.py",
                              "conductor_orca/install.py")}
                try:
                    c = Recipe(base, kit, old, name, (port,proc,True), {})
                    result["cases"][name] = exercise(c,rules,supported)
                except Exception as exc:
                    result["cases"][name] = dict(result="fail",error=str(exc))
                print(name,result["cases"][name]["result"],result["cases"][name].get("error",""),file=sys.stderr)
    result["service_stopped"] = proc.returncode == 0
    check(digest(kit/"blood-release.json") == RECORD,"changed package record")
    return result


if __name__=="__main__":
    os.umask(0o077)
    with tempfile.TemporaryDirectory(dir="/private/tmp", prefix="qamig-") as tmp:
        report = run(Path(tmp), *[Path(x).resolve() for x in sys.argv[1:]])
        print(json.dumps(report,indent=2,sort_keys=True).replace(tmp,"$TMP"))
        sys.exit(int(any(v["result"] != "pass" for v in report["cases"].values())))
