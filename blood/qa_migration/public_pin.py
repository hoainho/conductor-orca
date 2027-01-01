"""Acquire the exact public PR 10 object anonymously, then run an isolated eligibility test."""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile

sys.path.insert(0, str(Path(__file__).resolve().parent))
from run import Case, UP, PINS, check, checkout, git, same, sha, stage, tree
from private_service import environment, queue_service, verify_dependencies
from guide_check import NEXT_NATIVE, NEXT_GUIDE, SHIM

PUBLIC = "https://github.com/hoainho/conductor-orca.git"
PR10 = "809c20f4ec81d464e9ec4474e11685ceeae48a18"
# GitHub's immutable blobs read before the first test. These also match the reviewed v9 pin.
INSPECTED = {
    "AGENTS.md": "b359cec26d4c5eebc4d235afa968524f438e88f9",
    "bin/conductor-install": "525e21112ab6b2446295841c1cb42c9698540b67",
    "conductor_orca/install.py": "43498ba85ae30a267ca22a60ce9862e10107ff6b",
    "conductor_orca/launch.py": "fd442504670c79d37d582f1637a5bdea780e1620",
}


def public_clone(base):
    old = base / "public-old"
    env = dict(environment(base), GIT_ALLOW_PROTOCOL="https", GIT_ASKPASS="/usr/bin/false")
    # No operator credentials or repository settings. Only this download can use external HTTPS.
    p = subprocess.run(["/usr/bin/git", "-c", "credential.helper=", "-c", "http.followRedirects=false",
                        "clone", "--no-checkout", "--quiet", "--single-branch", "--no-tags",
                        "--depth=1", "--branch", "hoainho/conductor-v9", PUBLIC, old],
                       env=env, cwd=base, capture_output=True, stdin=subprocess.DEVNULL, timeout=60)
    if p.returncode:
        raise RuntimeError(p.stderr.decode(errors="replace")[-320:])
    check(git(base, "-C", old, "rev-parse", "HEAD") == PR10, "public head moved, require pinned clone")
    return old


def inspect(base, old, kit):
    for name, oid in INSPECTED.items():
        check(git(base, "-C", old, "rev-parse", f"{PR10}:{name}") == oid ==
              git(base, "-C", kit, "rev-parse", f"{PINS['v9']}:{name}"), "unreviewed blob " + name)
    # Also compare all modules used by this historical install, policy check and fixture smoke.
    for name in ["bin", "rules/ttsr", "tests/fixtures", "schemas"] + [
            "conductor_orca/" + module + ".py" for module in
            ("__init__", "common", "policy", "schema", "ledger", "picker", "quota", "report", "scope")]:
        check(git(base, "-C", old, "rev-parse", f"{PR10}:{name}") ==
              git(base, "-C", kit, "rev-parse", f"{PINS['v9']}:{name}"), "dependency changed " + name)
    git(base, "-C", old, "checkout", "--quiet", "--detach", PR10)
    check(not git(base, "-C", old, "status", "--porcelain"), "dirty PR fixture")


def run(base, release, deps, report, source=None):
    for name in ("tmp", "home"):
        (base / name).mkdir()
    kit, identity = stage(base, release.resolve())
    identity["guide_sha256"] = sha((kit / "docs/blood-upgrade.md").read_bytes())
    check(identity["installer_sha256"] == identity["provider_sha256"] == NEXT_NATIVE and
          identity["shim_sha256"] == SHIM and identity["guide_sha256"] == NEXT_GUIDE, "release mismatch")
    report.update(release=identity, pin=PR10, inspected=INSPECTED)
    old = public_clone(base) if source is None else checkout(base, source.resolve(), "public-old", PR10)
    inspect(base, old, kit)
    report["installer_review"] = "matched public blobs and v9 dependencies"
    pg, brain = deps / "pg", deps / "nano-brain"
    report["dependencies"] = verify_dependencies(pg, brain)
    with queue_service(base, pg, brain, release.resolve() / "libexec/conductor-memory") as (port, proc, cfg):
        report["service"] = cfg
        c = Case(base, kit, old, "public-pin", (port, proc, True), report)
        reviewed = tree(old / "bin", identity=True)
        c.setup(rules=True)
        c.seed()
        c.verify(True)
        manifest = c.mark / "manifest.json"
        report["recorded_commit"] = json.loads(manifest.read_bytes())["toolkit"]["commit"]
        check(report["recorded_commit"] == PR10, "wrong installed revision")
        report["installation"] = "historical verify passed"
        report["result"] = "fail"
        before = tree(c.target, identity=True)
        for verb in ("plan", "install"):
            cmd = [kit / "bin/conductor-install", verb, "--target", c.target, UP, old]
            p = subprocess.run(**c.command(cmd, True, port=True), capture_output=True, timeout=45)
            reply = json.loads(p.stdout)
            report[verb] = dict(rc=p.returncode, verdict=reply.get("verdict"),
                                error=reply.get("error"), recovery=reply.get("recovery") or reply.get("next"))
            same(before, tree(c.target, identity=True), "unsupported " + verb)
            check(p.returncode == 2 and reply["verdict"] == "refused", "expected refusal")
        c.continuity()
        c.verify(True)
        check(c.legacy_only_probe(), "legacy gate changed")
        same(reviewed, tree(old / "bin", identity=True), "old executable files")
        same(before, tree(c.target, identity=True), "old project")
        check(not git(base, "-C", old, "status", "--porcelain"), "old checkout changed")
        report.update(result="pass", unchanged_project_entries=len(before), no_backup_or_index=(
            not c.backup.exists() and not c.index.exists()), historical_verify_after=True)
    report["service_stopped"] = proc.returncode == 0
    report["safe_refusal"] = "pass"
    # Keep the diagnostic requirement independent from the no-write assertion.
    guidance = []
    for verb in ("plan", "install"):
        response = report[verb]
        explanation = " ".join(str(response[k] or "") for k in ("error", "recovery")).lower()
        guidance.append(any(word in explanation for word in ("keep", "preserve", "retain", "wait", "contact"))
                        and any(word in explanation for word in ("revision", "commit", "sha")))
    report["actionable_recovery"] = "pass" if all(guidance) else "fail"
    if not all(guidance):
        report.update(result="fail", error="No actionable recovery for the unsupported historical revision.")


if __name__ == "__main__":
    os.umask(0o077)
    result = {"result": "blocked"}
    with tempfile.TemporaryDirectory(prefix="qamig-", dir="/private/tmp") as root:
        try:
            source = Path(sys.argv[3]) if len(sys.argv) == 4 else None
            run(Path(root), Path(sys.argv[1]), Path(sys.argv[2]), result, source)
        except Exception as exc:
            result.update(error=str(exc))
        print(json.dumps(result, indent=2, sort_keys=True).replace(root, "$TMP"))
    sys.exit({"pass": 0, "fail": 1, "blocked": 2}[result["result"]])
