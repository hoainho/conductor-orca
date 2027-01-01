"""Exercise clean reinstall in synthetic projects only, with both pinned fixture inputs."""
import json
import os
from pathlib import Path
import sys
import tempfile

sys.path.insert(0, str(Path(__file__).resolve().parent))
from run import Case, PINS, UP, DOWN, check, checkout, same, sha, stage, tree
from private_service import queue_service, verify_dependencies
from guide_check import NEXT_NATIVE, GUIDES, SHIM


def cycle(c, legacy):
    fx = c.old / "tests/fixtures"
    flags = ["--policy-dir", fx / "policy", "--omp-config", fx / "omp.yml", "--with-omp-rules"]
    if legacy:
        c.setup(rules=True)
        c.seed()
    else:
        shared = c.target / ".omp/rules"
        shared.mkdir(parents=True)
        (shared / "user.md").write_text("keep this rule\n")
        c.installer("plan", *flags, port=True)
        check(c.installer("install", *flags, port=True)["verdict"] == "installed", "fresh install")
        c.append(dict(c.record, dispatch="ctx_clean", item=117, outcome="pending"), True)
        c.wait_after_write(1)
    c.verify(legacy)
    state = tree(c.state, identity=True)
    rule = c.target / ".omp/rules/user.md"
    mark = c.mark / "manifest.json"
    before = json.loads(mark.read_bytes())
    files = tree(c.bin)
    cfg = (c.mark / "config.json").read_bytes()
    original = tree(c.target, identity=True)[".omp/rules/user.md"]
    check(c.installer("uninstall", legacy=legacy)["verdict"] == "uninstalled", "uninstall")
    check(not mark.exists() and not c.bin.exists() and rule.exists(), "unexpected uninstall scope")
    same(state, tree(c.state, identity=True), "state on uninstall")
    c.installer("plan", *flags, legacy=legacy, port=True)
    reply = c.installer("install", *flags, legacy=legacy, port=True)
    check(reply["verdict"] == "installed", "reinstall")
    c.verify(legacy)
    same(state, tree(c.state, identity=True), "state on reinstall")
    same(files, tree(c.bin), "reinstalled tools")
    check((c.mark / "config.json").read_bytes() == cfg, "changed inputs")
    after = json.loads(mark.read_bytes())
    check(after["status"] == "complete" and all(before[k] == after[k] for k in
          ("schema_version", "inputs", "toolkit", "target", "options")), "manifest mismatch")
    check(tree(c.target, identity=True)[".omp/rules/user.md"] == original, "shared rule changed")
    c.observations.update(reinstall="verified", preserved_state_entries=len(state),
                          manifest_inputs_identity_and_options=True, shared_rule_unchanged=True)
    if legacy:
        check(c.legacy_only_probe(), "no historical executable")
        previous = mark.read_bytes()
        c.installer("plan", UP, c.old, port=True)
        c.check_memory(c.installer("install", UP, c.old, port=True), 2, 2)
        c.verify(False)
        c.installer("plan", DOWN, c.old)
        check(c.installer("install", DOWN, c.old)["verdict"] == "rolled_back", "rollback")
        c.verify(True)
        check(mark.read_bytes() == previous and c.legacy_only_probe(), "historical identity mismatch")
        same(state, tree(c.state, identity=True), "post-rollback state")
        c.observations["byte_exact_reinstalled_manifest_after_rollback"] = True
    else:
        c.check_memory(reply, 1, 0)
        c.native_identity()


def run(base, release, deps, native=NEXT_NATIVE):
    for name in ("home", "tmp"):
        (base / name).mkdir()
    kit, identity = stage(base, release.resolve())
    identity["guide_sha256"] = sha((kit / "docs/blood-upgrade.md").read_bytes())
    check(identity["installer_sha256"] == identity["provider_sha256"] == native
          and identity["shim_sha256"] == SHIM and identity["guide_sha256"] == GUIDES[native], "release mismatch")
    pg, brain = deps / "pg", deps / "nano-brain"
    report = dict(release=identity, dependencies=verify_dependencies(pg, brain), cases={})
    with queue_service(base, pg, brain, kit / "libexec/conductor-memory") as (port, proc, cfg):
        report["service"] = cfg
        for name, pin in PINS.items():
            old = checkout(base, kit, name, pin)
            initial = tree(old, identity=True)
            for kind in ("legacy", "fresh"):
                label = name + "-" + kind
                info = report["cases"][label] = {}
                c = Case(base, kit, old, label, (port, proc, True), info)
                try:
                    cycle(c, kind == "legacy")
                    same(initial, tree(old, identity=True), "historical checkout")
                    info.update(result="pass", old_checkout_unchanged=True)
                except Exception as exc:
                    info.update(result="fail", error=str(exc))
    report["service_stopped"] = proc.returncode == 0
    return report


if __name__ == "__main__":
    os.umask(0o077)
    with tempfile.TemporaryDirectory(dir="/private/tmp", prefix="qamig-") as temp:
        result = run(Path(temp), *map(Path, sys.argv[1:3]), *sys.argv[3:])
        print(json.dumps(result, indent=2, sort_keys=True).replace(temp, "$TMP"))
        sys.exit(int(any(r["result"] != "pass" for r in result["cases"].values())))
