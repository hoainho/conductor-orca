"""Owner-approved use of a pool's weekly reserve by review roles (`reserve-overrides.json`).

An entry is {pool, roles, floor, expires_at, owner_item, owner_event, while_exhausted}. quota-gate applies it only
when the file is a private 0600 file of this user, the entry is well formed and unexpired, role and pool match,
`pool` is devin, `while_exhausted` is openai-codex and Codex A and B are both proven out for the week, and `orca bot item show` still returns that
event as an owner comment on that item. Anything else is ignored with a warning: the reserve stays. Writer roles can
never be listed or served.
"""
import argparse
from datetime import datetime
import json
import os
import re
import stat
import sys

from . import quota, route_decision

ROLES = ("review", "verify", "security")      # fixed here, not in routing data: a writer role can never be added
CONDITION = "openai-codex"                    # the owner released the reserve only while Codex is exhausted
KEYS = ("pool", "roles", "floor", "expires_at", "owner_item", "owner_event", "while_exhausted")
MAX_BYTES = 64 * 1024


class OverrideError(Exception):
    pass


def default_path(state_path=None):
    """RESERVE_OVERRIDES, else next to the quota state (~/.conductor/reserve-overrides.json)."""
    return os.environ.get("RESERVE_OVERRIDES") or os.path.join(
        os.path.dirname(os.path.abspath(state_path or quota.default_state_path())), "reserve-overrides.json")


def ref(entry):
    return "%s/%s" % (entry["owner_item"], entry["owner_event"])


def read_entries(path):
    """The raw entry list; [] when there is no file. A file that cannot be trusted raises OverrideError."""
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except FileNotFoundError:
        return []
    except OSError as exc:
        raise OverrideError("cannot open %s: %s" % (path, exc.strerror or exc))
    try:
        with os.fdopen(fd, "rb") as handle:
            info = os.fstat(handle.fileno())
            if not stat.S_ISREG(info.st_mode) or info.st_uid != os.geteuid() or stat.S_IMODE(info.st_mode) != 0o600:
                raise OverrideError("%s must be a regular 0600 file owned by the current user" % path)
            raw = handle.read(MAX_BYTES + 1)
        value = json.loads(raw) if len(raw) <= MAX_BYTES else None
    except (OSError, ValueError) as exc:
        raise OverrideError("cannot read %s: %s" % (path, exc))
    if not isinstance(value, dict) or value.get("schema_version") != 1 or not isinstance(value.get("entries"), list):
        raise OverrideError('%s is not {"schema_version": 1, "entries": [...]}' % path)
    return value["entries"]


def expiry(value):
    """Epoch seconds of an ISO 8601 time with an explicit zone, else None."""
    if not isinstance(value, str):
        return None
    try:
        when = datetime.fromisoformat(value[:-1] + "+00:00" if value.endswith("Z") else value)
    except ValueError:
        return None
    return when.timestamp() if when.tzinfo else None


def problem(entry, rules):
    """Why the entry is malformed, or None. Expiry and the owner event are checked separately."""
    if not isinstance(entry, dict):
        return "entry is not an object"
    if set(entry) != set(KEYS):
        return "expected exactly the keys %s" % ", ".join(KEYS)
    if entry["pool"] != rules["fallback_pool"]:      # the owner released the Devin reserve, no other
        return "pool must be %s" % rules["fallback_pool"]
    if entry["while_exhausted"] != CONDITION:
        return "while_exhausted must be %s" % CONDITION
    roles = entry["roles"]
    if not isinstance(roles, list) or not roles or any(role not in ROLES for role in roles):
        return "roles must be a non-empty list out of %s" % ", ".join(ROLES)
    floor, reserve = entry["floor"], float(rules["pacing"]["reserve"])
    if type(floor) not in (int, float) or not 0 <= floor < reserve:      # NaN and infinities fail the range too
        return "floor must be a number from 0 up to (not including) the reserve %s" % reserve
    if expiry(entry["expires_at"]) is None:
        return "expires_at must be an ISO 8601 time with a zone, e.g. 2026-12-10T07:00:00Z"
    if type(entry["owner_item"]) is not int or entry["owner_item"] < 1:
        return "owner_item must be a positive item number"
    if not isinstance(entry["owner_event"], str) or not re.fullmatch(r"[A-Za-z0-9_-]+", entry["owner_event"]):
        return "owner_event must be an item event ID"
    return None


def verify_owner(entry):
    """None when Orca confirms the event as an owner comment on the item (the dispatcher's own approval check)."""
    try:
        route_decision._owner_comment(entry["owner_item"], entry["owner_event"])
    except route_decision.DecisionError as exc:
        return str(exc)
    return None


def _warn(text):
    print("quota: %s" % text, file=sys.stderr)


def grants(role, rules, now, path):
    """{pool: entry} verified with Orca for this role. Slow, so it runs before the quota lock; `still_valid` says
    which of them hold when the decision is made. Never raises: what cannot be proven is not granted."""
    if role not in ROLES:
        return {}
    try:
        entries = read_entries(path)
    except OverrideError as exc:
        _warn("reserve overrides ignored: %s" % exc)
        return {}
    usable = []
    for position, entry in enumerate(entries):
        why = problem(entry, rules)
        if why:
            _warn("reserve override #%d ignored: %s" % (position, why))
        elif expiry(entry["expires_at"]) > now and role in entry["roles"]:
            usable.append(entry)
    out, checked = {}, {}
    for entry in sorted(usable, key=lambda e: (e["floor"], e["owner_item"], e["owner_event"])):
        if entry["pool"] in out:
            continue
        key = ref(entry)
        if key not in checked:
            checked[key] = verify_owner(entry)
        if checked[key]:
            _warn("reserve override %s ignored: %s" % (key, checked[key]))
        else:
            out[entry["pool"]] = entry
    return out


def still_valid(verified, now, path):
    """The verified grants that are unexpired at `now` and still in the file (not removed or replaced meanwhile)."""
    if not verified:
        return {}
    try:
        entries = read_entries(path)
    except OverrideError as exc:
        _warn("reserve overrides ignored: %s" % exc)
        return {}
    return {pool: entry for pool, entry in verified.items() if entry in entries and expiry(entry["expires_at"]) > now}


# ---------------------------------------------------------------- bin/reserve-override

def _status(entry, rules, now):
    why = problem(entry, rules)
    if not why and expiry(entry["expires_at"]) <= now:
        return "expired"
    why = why or verify_owner(entry)
    return "ignored: %s" % why if why else "active"


def _same(entry, pool, item, event):
    return (isinstance(entry, dict) and entry.get("owner_item") == item and entry.get("owner_event") == event
            and (pool is None or entry.get("pool") == pool))


def _add(args, path, rules, now):
    entry = {"pool": args.pool, "roles": [r.strip() for r in args.roles.split(",") if r.strip()], "floor": args.floor,
             "expires_at": args.expires, "owner_item": args.item, "owner_event": args.event,
             "while_exhausted": args.while_exhausted}
    why = problem(entry, rules)
    if not why and expiry(entry["expires_at"]) <= now:
        why = "expires_at is already past"
    why = why or verify_owner(entry)
    if why:
        raise OverrideError(why)
    with quota._Locked(path):
        kept = [e for e in read_entries(path) if not _same(e, args.pool, args.item, args.event)]
        quota.write_state(path, {"schema_version": 1, "entries": kept + [entry]})
    return {"added": entry, "path": path}


def _remove(args, path):
    with quota._Locked(path):
        entries = read_entries(path)
        kept = [e for e in entries if not _same(e, args.pool, args.item, args.event)]
        if len(kept) != len(entries):
            quota.write_state(path, {"schema_version": 1, "entries": kept})
    return {"removed": len(entries) - len(kept), "path": path}


def main(argv=None):
    parser = argparse.ArgumentParser(prog="reserve-override", description="Let review roles use a pool's weekly "
                                     "reserve, on an owner comment that quota-gate re-checks on every use. Exit 0 ok, "
                                     "1 nothing to remove, 2 refused.")
    parser.add_argument("--file", help="default: RESERVE_OVERRIDES, else ~/.conductor/reserve-overrides.json")
    commands = parser.add_subparsers(dest="command", required=True)
    add = commands.add_parser("add", help="add or replace the entry for one pool and owner event")
    add.add_argument("--pool", required=True)
    add.add_argument("--roles", required=True, help="comma separated, out of %s" % ",".join(ROLES))
    add.add_argument("--floor", required=True, type=float, help="weekly quota fraction that stays untouched, e.g. 0.0")
    add.add_argument("--expires", required=True, help="ISO 8601 with zone, e.g. 2026-12-10T07:00:00Z")
    add.add_argument("--while-exhausted", required=True,
                     help="must be %s: the override applies only while that pool cannot serve" % CONDITION)
    commands.add_parser("list", help="show every entry and whether the gate would apply it now")
    remove = commands.add_parser("remove", help="remove the entries of one owner event")
    remove.add_argument("--pool", help="only this pool's entry")
    for command in (add, remove):
        command.add_argument("--item", required=True, type=int, help="owner item number")
        command.add_argument("--event", required=True, help="owner comment event ID, e.g. e4962")
    args = parser.parse_args(argv)
    path = os.path.abspath(args.file or default_path())
    try:
        rules, now = quota.load_rules(), quota.now_ts()
        if args.command == "add":
            result = _add(args, path, rules, now)
        elif args.command == "remove":
            result = _remove(args, path)
        else:
            result = {"path": path, "entries": [{"entry": e, "status": _status(e, rules, now)}
                                                for e in read_entries(path)]}
    except (OverrideError, OSError, ValueError) as exc:
        print("reserve-override: %s" % exc, file=sys.stderr)
        return 2
    print(json.dumps(result, ensure_ascii=False, indent=1))
    return 1 if args.command == "remove" and not result["removed"] else 0
