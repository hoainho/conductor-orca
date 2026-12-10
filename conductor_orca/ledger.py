"""Validated, provenance-stamped append-only Orca ledger writer."""
import fcntl
import hashlib
import json
import os
import re
import subprocess
import sys

from .common import ledger_path, load_json, load_omp_config, policy_dir
from .schema import stamp, validate


class LedgerError(Exception):
    pass


class DuplicateRunError(LedgerError):
    pass


def _policy_commit(path):
    result = subprocess.run(["git", "-C", path, "rev-parse", "HEAD"], capture_output=True, text=True,
                            env=dict(os.environ, GIT_ALLOW_PROTOCOL="none"))
    if result.returncode or not re.fullmatch(r"[0-9a-fA-F]{40,64}", result.stdout.strip()):
        raise LedgerError("cannot resolve policy git commit: %s" % (result.stderr or result.stdout).strip()[:300])
    return result.stdout.strip()


def _playbook_version(path):
    try:
        with open(os.path.join(path, "playbook.md"), encoding="utf-8") as handle:
            first = handle.readline().strip()
    except OSError as exc:
        raise LedgerError("cannot read policy playbook: %s" % exc)
    match = re.search(r"\((v[0-9]+)(?:,|\))", first, re.I)
    if not match:
        raise LedgerError("playbook heading has no version: %r" % first)
    return match.group(1)


def _roles_hash(omp_config):
    roles = omp_config.get("modelRoles") if isinstance(omp_config, dict) else None
    if not isinstance(roles, dict):
        raise LedgerError("omp config has no modelRoles object")
    canonical = json.dumps(roles, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(canonical).hexdigest()


def _provenance(policy_path, omp_config):
    if omp_config is None:
        try:
            import yaml
        except ImportError as exc:
            raise LedgerError("PyYAML is required to read OMP config") from exc
        try:
            omp_config = load_omp_config()
        except yaml.YAMLError as exc:
            raise LedgerError("invalid OMP YAML config") from exc
    return dict(policy_commit=_policy_commit(policy_path), playbook_version=_playbook_version(policy_path),
                model_roles_hash=_roles_hash(omp_config))


def event_type(record):
    return record.get("event_type", "run")


def jsonl_records(handle):
    for line in handle:
        try:
            value = json.loads(line)
        except ValueError:
            continue
        if isinstance(value, dict):
            yield value


def append_once(path, value):
    """Append under a lock; reject rather than replace a run/event that already exists."""
    os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
    run_id = value.get("run_id")
    event = event_type(value)
    with open(path, "a+" if run_id else "a", encoding="utf-8") as handle:
        fcntl.flock(handle, fcntl.LOCK_EX)
        if run_id:
            handle.seek(0)
            for existing in jsonl_records(handle):
                if existing.get("run_id") == run_id and event_type(existing) == event:
                    raise DuplicateRunError("duplicate, kept existing %s event for run %s" % (event, run_id))
        handle.write(json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":")) + "\n")
        handle.flush()
        os.fsync(handle.fileno())
    return value


def append_record(record, path=None, policy_path=None, omp_config=None, *, require_provenance=True):
    path = path or ledger_path()
    policy_path = policy_path or policy_dir()
    value = stamp(record)
    errors = validate(value, "ledger-line")
    if errors:
        raise LedgerError("invalid ledger record: " + "; ".join(errors))
    try:
        value.update(_provenance(policy_path, omp_config))
    except (LedgerError, OSError, ValueError, TypeError):
        if require_provenance and "harness" not in value:
            raise
        value.update(policy_commit=None, playbook_version=None, model_roles_hash=None,
                     flags=[*value.get("flags", []), "provenance_unavailable"])
    return append_once(path, value)


def main(argv=None):
    import argparse
    parser = argparse.ArgumentParser(prog="ledger-append", description="Validate, stamp and append one Orca ledger line.")
    parser.add_argument("record", nargs="?", default="-", help="JSON file; default stdin")
    args = parser.parse_args(argv)
    try:
        if args.record == "-":
            value = json.load(sys.stdin)
        else:
            value = load_json(args.record)
        result = append_record(value)
    except (OSError, ValueError, LedgerError) as exc:
        print("ledger-append: %s" % exc, file=sys.stderr)
        return 2
    print(json.dumps(result, indent=2, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
