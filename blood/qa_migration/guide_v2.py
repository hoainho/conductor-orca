"""Separate documented metadata-only abstention and service interruption checks.

The original suite still demands a recall hit. This runner is additive.
"""
from copy import copy
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile

sys.path.insert(0, str(Path(__file__).resolve().parent))
from frozen import copy_verified
from guide_check import prepare, offline
from private_service import queue_service, verify_dependencies
from run import Case, PINS, check, checkout, same, tree


def abstain(c, recall):
    check(recall["nearest"] is None and recall["recall_status"] == "no_informative_match",
          "expected explicit abstention on metadata-only input")
    check(c.observations["server_confirmed"] == 2 and c.observations["legacy_rows_without_memory_summary"] == 2,
          "missing metadata-only documents")
    c.observations["recall"] = "metadata-only abstention"


class MetadataCase(Case):
    def pending_recall(self, recall):
        abstain(self, recall)


def outage(c):
    # The endpoint is gone. Deny network as well to rule out port reuse.
    c = copy(c)
    c.env = dict(c.env, CONDUCTOR_MEMORY_PORT=str(c.port))
    saved_port = json.loads((c.index / "service").read_bytes())["port"]
    check(int(saved_port) == c.port, "wrong saved port")
    c.port = None
    snapshot = tree(c.target, identity=True)
    checks = c.observations["outage"] = {}
    for label, args in (("status", ["plan", "--status"]), ("plan", ["plan"]), ("install", ["install"])):
        cmd = [c.kit / "bin/conductor-install", *args, "--target", c.target]
        p = subprocess.run(**c.command(cmd, True), capture_output=True, timeout=45)
        reply = json.loads(p.stdout)
        detail = checks[label] = dict(rc=p.returncode, verdict=reply.get("verdict"),
                                      error=reply.get("error"), recovery=reply.get("recovery") or reply.get("next"))
        same(snapshot, tree(c.target, identity=True), "offline " + label)
        detail["unchanged"] = True
        check(p.returncode == 3 and detail["verdict"] == "missing_prerequisite"
              and f"Start the isolated local service on port {saved_port} and retry the same command."
              in detail["error"], "wrong guidance after service interruption")
        detail["correct_saved_port_and_retry"] = True
    c.continuity()


def run(base, release, deps):
    for subdir in ("home", "tmp"):
        (base / subdir).mkdir()
    kit, identity = copy_verified(base, release.resolve())
    pg, brain = deps / "pg", deps / "nano-brain"
    report = dict(release=identity, pins=PINS, dependencies=verify_dependencies(pg, brain), cases={})
    waiting = []
    with queue_service(base, pg, brain, kit / "libexec/conductor-memory") as (port, proc, cfg):
        report["service"] = cfg
        for name, revision in PINS.items():
            old = checkout(base, kit, name, revision)
            original = tree(old, identity=True)
            for kind in ("guide", "normal", "rules"):
                label = name + "/" + kind
                data = report["cases"][label] = {}
                c = MetadataCase(base, kit, old, name + "-" + kind, (port, proc, True), data)
                try:
                    if kind == "guide":
                        prepare(c, recall_check=abstain)
                        waiting.append((c, original))
                    else:
                        c.setup(rules=kind == "rules")
                        c.normal()
                        check(data["no_python_verify_rc"] == 0 and not data["failures"], "native verify")
                        check(len(c.ledger.read_bytes().splitlines()) == 4, "lost ledger rows")
                        data.update(result="pass", ledger_lines=4)
                    same(original, tree(old, identity=True), "historical checkout")
                    data.update(unchanged_old_entries=len(original))
                except Exception as exc:
                    data.update(result="fail", error=str(exc))
                print(label, data.get("result", "waiting for shutdown"), data.get("error",""), file=sys.stderr)
    report["service_stopped"] = proc.returncode == 0
    for c, original in waiting:
        try:
            try:
                outage(c)
            except Exception as exc:
                c.observations["outage_failure"] = str(exc)
            offline(c)
            same(original, tree(c.old, identity=True), "old checkout after rollback")
            check("outage_failure" not in c.observations, "review outage")
            c.observations.update(result="pass", manifest_restored=True)
        except Exception as exc:
            c.observations.update(result="fail", error=str(exc))
    return report


if __name__ == "__main__":
    os.umask(0o077)
    with tempfile.TemporaryDirectory(dir="/private/tmp", prefix="qamig-") as temp:
        evidence = run(Path(temp), Path(sys.argv[1]), Path(sys.argv[2]))
        print(json.dumps(evidence, indent=2, sort_keys=True).replace(temp, "$TMP"))
        sys.exit(int(any(r["result"] != "pass" for r in evidence["cases"].values())))
