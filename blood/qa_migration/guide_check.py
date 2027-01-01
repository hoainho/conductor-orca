"""Exercise pinned upgrade guides and its offline rollback claim."""
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile

sys.path.insert(0, str(Path(__file__).resolve().parent))
from run import Case, PINS, UP, DOWN, check, checkout, same, sha, stage, tree
from private_service import queue_service, verify_dependencies
from frozen import NATIVE as FROZEN_NATIVE, GUIDE as FROZEN_GUIDE, NEW_NATIVE, NEW_GUIDE

NATIVE = "cb97470a23d9bc0f6927509d29fc668c9eb30e9f5926780ffff7e81cbb4d4fee"
SHIM = "1911d11532515d3bb97a2482d9698692791a0ae43bb29f586c07e7d4b3c5ecc9"
GUIDE = "d1dd9ca4b04f73058b0592ef0091853ff9cdf1d19439b3f70a9512d1d94a020e"


NEXT_NATIVE = "1150cf247c713c24d6f0ae07a4bb06383c3bbe743d2c44b99f93d61d08e0dc13"
NEXT_GUIDE = "d1e8a50c3241839941b43c1c3db8ea7c8bd28be0beb499b83c602f1e6ce76c33"


MAIN_NATIVE = "566775f061f9b60a5c86886f0f2f04c5381e447ff57e4d4bc77d8ab61ea06ab6"
MAIN_GUIDE = "dfc348227f4c8223b4a6b5b4ce566266c6c75b447101aaa56ebf4e49332248b4"
GUIDES = {NEW_NATIVE: NEW_GUIDE, FROZEN_NATIVE: FROZEN_GUIDE, NATIVE: GUIDE, NEXT_NATIVE: NEXT_GUIDE, MAIN_NATIVE: MAIN_GUIDE}


def historical_recall(c, recall):
    hit = recall["nearest"]
    report = c.observations
    check(hit and hit["trusted"] is False and hit["source"].startswith(f"session://conductor/{c.ws}/"),
          "recall project recovery")
    report["project_recovery_recall"] = "scoped untrusted hit"


def prepare(c, recall_check=historical_recall):
    # The project-local hook is intentionally unrelated and never executed.
    hooks = c.target / ".claude"
    hooks.mkdir()
    (hooks / "settings.json").write_text('{"hooks":{},"fixture":true}\n')
    hook_before = tree(hooks, identity=True)
    c.setup(rules=True)
    c.seed()
    snapshot = c.root / "private backup"
    shutil.copytree(c.state, snapshot)
    same(tree(c.state), tree(snapshot), "separate backup")
    c.env["CONDUCTOR_MEMORY_PORT"] = str(c.port)
    report = c.observations
    before = tree(c.target, identity=True)
    help_cmd = c.command([c.kit / "bin/conductor-install", "--help-management"], True)
    p = subprocess.run(**help_cmd, capture_output=True, timeout=10)
    check(p.returncode == 0 and all(flag in p.stdout.decode() for flag in
                                  (UP, DOWN, "--status", "--recall")), "management help")
    same(before, tree(c.target, identity=True), "help")
    report["management_help"] = "pass"
    c.verify(True)
    plan = c.installer("plan", UP, c.old)
    check(plan["verdict"] == "planned" and plan["memory"]["pending_task_records"] == 1,
          "upgrade preview")
    install = c.installer("install", UP, c.old)
    check(install["verdict"] == "installed", "upgrade")
    c.check_backup()
    c.check_memory(install, 2, 2)
    c.continuity()
    status = c.installer("plan", "--status")
    check(status["verdict"] == "ready", "status")
    recall = c.installer("plan", "--recall", "project recovery")["memory"]
    hit = recall["nearest"]
    report.update(recall_status=recall.get("recall_status"), nearest_present=hit is not None)
    recall_check(c, recall)
    c.verify(False)
    c.native_identity()
    same(hook_before, tree(hooks, identity=True), "independent hook")
    report["independent_hook"] = "unchanged"
    # Test the guide's unflagged maintenance path on an installation with rule links.
    del c.env["CONDUCTOR_MEMORY_PORT"]
    before = tree(c.target, identity=True)
    report["saved_inputs_maintenance"] = []
    for verb in ("plan", "install"):
        reply = c.installer(verb)
        report["saved_inputs_maintenance"].append(reply["verdict"])
        check(reply["verdict"] == "unchanged", "maintenance did not reuse inputs")
    same(before, tree(c.target, identity=True), "maintenance")
    c.append(dict(c.record, item=111, dispatch="ctx_after_upgrade", outcome="failed"), True)
    c.prior = tree(c.state, identity=True)
    # Observe the first read-only rollback preview immediately after the writer exits.
    rollback = [c.kit / "bin/conductor-install", "plan", "--target", c.target, DOWN, c.old]
    p = subprocess.run(**c.command(rollback, True), capture_output=True, timeout=20)
    r = json.loads(p.stdout)
    report["immediate_rollback_preview"] = dict(rc=p.returncode, verdict=r["verdict"], error=r.get("error"))
    check((p.returncode == 0 and r["verdict"] == "planned") or
          (p.returncode == 2 and "busy" in r.get("error", "")), "unexpected immediate plan")
    c.wait_after_write()
    c.continuity()
    report["before_offline_rollback"] = "pass"


def offline(c):
    # Service exited and all network is denied, even though the saved port is exported.
    c.env["CONDUCTOR_MEMORY_PORT"] = str(c.port)
    c.port = None
    before = tree(c.index, identity=True)
    check(c.installer("plan", DOWN, c.old)["verdict"] == "planned", "offline rollback plan")
    check(c.installer("install", DOWN, c.old)["verdict"] == "rolled_back", "offline rollback")
    c.restored()
    same(before, tree(c.index, identity=True), "derived index")
    c.append(dict(c.record, item=112, dispatch="ctx_historical", outcome="abandoned"), False)
    check(len(c.ledger.read_bytes().splitlines()) == 4, "post-rollback records")
    c.observations.update(offline_rollback="pass", historical_verify="pass", ledger_lines=4)


def run(base, release, deps, pin=NATIVE):
    for name in ("home", "tmp"):
        (base / name).mkdir()
    kit, identity = stage(base, release.resolve())
    identity["guide_sha256"] = sha((kit / "docs/blood-upgrade.md").read_bytes())
    guide = GUIDES[pin]
    check(identity["installer_sha256"] == identity["provider_sha256"] == pin
          and identity["shim_sha256"] == SHIM and identity["guide_sha256"] == guide, "wrong release")
    pg, brain = deps / "pg", deps / "nano-brain"
    report = dict(release=identity, dependencies=verify_dependencies(pg, brain), cases={})
    waiting = []
    with queue_service(base, pg, brain, kit / "libexec/conductor-memory") as (port, proc, cfg):
        report["service"] = cfg
        for name, revision in PINS.items():
            data = report["cases"][name] = {}
            old = checkout(base, kit, name, revision)
            c = Case(base, kit, old, name + "-guide", (port, proc, True), data)
            try:
                original = tree(old, identity=True)
                prepare(c)
                same(original, tree(old, identity=True), "old checkout during upgrade")
                waiting.append((c, original))
            except Exception as exc:
                data.update(result="fail", error=str(exc))
    report["service_stopped"] = proc.returncode == 0
    for c, original in waiting:
        try:
            offline(c)
            same(original, tree(c.old, identity=True), "old checkout after rollback")
            c.observations.update(result="pass", old_checkout_unchanged=True,
                                  manifest_restored=True, old_files_checked=len(original))
        except Exception as exc:
            c.observations.update(result="fail", error=str(exc))
    return report


if __name__ == "__main__":
    os.umask(0o077)
    with tempfile.TemporaryDirectory(dir="/private/tmp", prefix="qamig-") as temp:
        evidence = run(Path(temp), *map(Path, sys.argv[1:3]), *sys.argv[3:])
        print(json.dumps(evidence, indent=2, sort_keys=True).replace(temp, "$TMP"))
        sys.exit(int(any(r["result"] != "pass" for r in evidence["cases"].values())))
