"""A supported manifest with a damaged source must never be diagnosed as unsupported."""
import contextlib
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile

sys.path.insert(0, str(Path(__file__).resolve().parent))
from run import Case, PINS, UP, check, checkout, same, sha, stage, tree
from private_service import queue_service, verify_dependencies
from frozen import NEW_NATIVE
from guide_check import MAIN_NATIVE, FROZEN_NATIVE, GUIDES, SHIM

SCENARIOS = ("moved", "missing", "tracked_edit", "untracked_file", "broken_git",
             "missing_launcher", "different_clean_pin", "malformed_manifest", "incomplete_manifest")


@contextlib.contextmanager
def fault(c, kind, other):
    # All edits below affect only disposable fixtures. Keep the input policy outside
    # both checkouts so problems with it cannot mask a checkout diagnosis.
    old = c.old
    moved = old.with_name(old.name + " offline")
    if kind in ("moved", "missing", "different_clean_pin"):
        old.rename(moved)
        try:
            if kind == "different_clean_pin":
                other.rename(old)
            yield moved if kind == "moved" else old, moved
        finally:
            if kind == "different_clean_pin":
                old.rename(other)
            moved.rename(old)
    elif kind == "untracked_file":
        note = old / "local-edits.txt"
        note.write_text("local fixture work\n")
        try:
            yield old, old
        finally:
            note.unlink()
    else:
        manifest = c.mark / "manifest.json"
        path = {"tracked_edit": old / "README.md", "missing_launcher": old / "bin/policy-check",
                "broken_git": old / ".git/HEAD"}.get(kind, manifest)
        data = path.read_bytes()
        saved = c.root / "untouched original"
        path.rename(saved)
        try:
            if kind == "tracked_edit":
                path.write_bytes(data + b"\nlocal edit\n")
            elif kind == "broken_git":
                path.write_bytes(b"corrupt fixture\n")
            elif kind == "malformed_manifest":
                path.write_bytes(b'{"schema_version":')
            elif kind == "incomplete_manifest":
                value = json.loads(data)
                del value["toolkit"]["commit"]
                path.write_text(json.dumps(value))
            else:
                check(kind == "missing_launcher", "unrecognized fault")
            if path.exists():
                path.chmod(saved.stat().st_mode & 0o777)
            yield old, old
        finally:
            saved.replace(path)


def observe(c, kind, source, retained, info):
    project = tree(c.target, identity=True)
    roots = {p: tree(p, identity=True) for p in {source, retained} if p.is_dir()}
    missing = not source.exists()
    info["project_entries"] = len(project)
    info["source_entries"] = sum(map(len, roots.values()))
    for verb in ("plan", "install"):
        command = [c.kit / "bin/conductor-install", verb, "--target", c.target, UP, source]
        result = subprocess.run(**c.command(command, True, port=True), capture_output=True, timeout=45)
        reply = json.loads(result.stdout)
        detail = info[verb] = dict(rc=result.returncode, verdict=reply.get("verdict"),
                                  error=reply.get("error"), recovery=reply.get("recovery") or reply.get("next"))
        same(project, tree(c.target, identity=True), verb + " target")
        for root, snapshot in roots.items():
            same(snapshot, tree(root, identity=True), verb + " old checkout")
        check(missing == (not source.exists()), "source path changed")
        c.continuity()
        check(not c.index.exists() and not c.backup.exists(), "unexpected migration files")
        detail["unchanged"] = True
        check(result.returncode == 2 and reply.get("verdict") == "refused", "expected exit 2 refusal")
        explanation = " ".join(str(detail[key] or "") for key in ("error", "recovery")).lower()
        required = (("manifest", "keep the installation and state intact", "verified private backup", "owner")
                    if kind.endswith("_manifest") else
                    ("checkout", "preserve edits", "restore", "clean", "recorded path",
                     "historical verify", "separate blood checkout"))
        detail["actionable"] = ("unsupported recorded revision" not in explanation
                                and all(word in explanation for word in required))
    check(all(info[v]["actionable"] for v in ("plan", "install")), "review recovery advice")


def run(base, release, deps):
    for name in ("home", "tmp"):
        (base / name).mkdir()
    kit, identity = stage(base, release.resolve())
    identity["guide_sha256"] = sha((kit / "docs/blood-upgrade.md").read_bytes())
    native = os.environ.get("QA_MIGRATION_NATIVE", MAIN_NATIVE)
    check(native in (MAIN_NATIVE, FROZEN_NATIVE, NEW_NATIVE) and
          identity["installer_sha256"] == identity["provider_sha256"] == native and
          identity["shim_sha256"] == SHIM and identity["guide_sha256"] == GUIDES[native], "wrong package")
    pg, brain = deps / "pg", deps / "nano-brain"
    report = dict(release=identity, dependencies=verify_dependencies(pg, brain), pins=PINS, cases={})
    with queue_service(base, pg, brain, kit / "libexec/conductor-memory") as (port, proc, cfg):
        report["service"] = cfg
        for name, pin in PINS.items():
            old = checkout(base, kit, name, pin)
            policy = checkout(base, kit, name + " inputs", pin)
            other = checkout(base, kit, name + " alternative", next(p for p in PINS.values() if p != pin))
            for kind in SCENARIOS:
                label = name + "-" + kind
                info = report["cases"][label] = {}
                c = Case(base, kit, old, label, (port, proc, True), info)
                try:
                    c.setup(rules=True, policy_source=policy)
                    c.seed()
                    c.verify(True)
                    original = tree(c.target, identity=True)
                    with fault(c, kind, other) as (source, retained):
                        observe(c, kind, source, retained, info)
                    restored = tree(c.target, identity=True)
                    if kind.endswith("_manifest"):
                        # Our own rename away and back changes only this directory's
                        # mtime. Both installer calls above compare every timestamp.
                        for snapshot in (original, restored):
                            snapshot[c.mark.name] = snapshot[c.mark.name][:-1]
                    same(original, restored, "restored project")
                    c.verify(True)
                    check(c.legacy_only_probe(), "old launcher changed")
                    info.update(result="pass", historical_verify_after=True)
                except Exception as exc:
                    info.update(result="fail", failure=str(exc))
                print(label, info["result"], info.get("plan", {}).get("error"), file=sys.stderr, flush=True)
    report["service_stopped"] = proc.returncode == 0
    return report


if __name__ == "__main__":
    os.umask(0o077)
    with tempfile.TemporaryDirectory(dir="/private/tmp", prefix="qamig-") as tmp:
        report = run(Path(tmp), Path(sys.argv[1]), Path(sys.argv[2]))
        print(json.dumps(report, indent=2, sort_keys=True).replace(tmp, "$TMP"))
        sys.exit(int(any(test["result"] != "pass" for test in report["cases"].values())))
