"""Metadata-only native job canary. No credential or model transport is installed here."""
import argparse
import json

from .alias import ConfigError, check_job
from .common import load_policy
from .jobs import (AUTHENTICATED_REQUEST_UNAVAILABLE, ORCA_TRUST_UNAVAILABLE, JobError, OrcaTrustError,
                   add_arguments, metadata_receipt)


def main(argv=None):
    parser = argparse.ArgumentParser(description="Compare synthetic job metadata without launching a model.")
    parser.add_argument("profile")
    parser.add_argument("--policy", required=True, help="coordinator-owned policy directory")
    parser.add_argument("--settings", help=argparse.SUPPRESS)
    parser.add_argument("--dry-run", "--preflight-only", action="store_true",
                        help="compare policy and a synthetic metadata fixture without reading stdin")
    add_arguments(parser, worktree=True)
    args = parser.parse_args(argv)
    receipt = {"schema_version": 1, "verdict": "refused", "launch_gate": AUTHENTICATED_REQUEST_UNAVAILABLE,
               "reason": "Orca does not supply a verified current request binding for this launch",
               "target_verified": False, "target_compared": False, "authenticated": False,
               "thread_verified": False, "turn_requested": False, "turn_started": False}
    # A regular invocation stops here, before inspecting any input file, stdin, or runtime.
    if args.dry_run:
        try:
            job, grant, checked = check_job(load_policy(args.policy), args.profile, args.job, args.bot,
                                            args.sender, args.worktree)
            if checked["verdict"] != "pass":
                raise JobError("job Git identity was refused")
            receipt.update(metadata_receipt(args.job, job, grant), target_compared=True)
        except OrcaTrustError as exc:
            receipt.update(metadata_gate=ORCA_TRUST_UNAVAILABLE, reason=str(exc))
        except (JobError, ConfigError, OSError, ValueError):
            receipt["reason"] = "job policy, Git identity or Orca metadata was refused"
    print(json.dumps(receipt, sort_keys=True))
    return 2
