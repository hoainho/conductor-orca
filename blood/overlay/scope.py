"""Shared Blood matcher for Claude guards and batched report validation."""
from . import _blood


def is_pattern(entry):
    return "*" in entry or "?" in entry


def evaluate(entries, paths):
    entries, paths = tuple(entries), tuple(paths)
    flags = _blood.scope(entries, paths)
    bad = sorted(entry for i, entry in enumerate(entries) if flags[i])
    uncovered = [path for i, path in enumerate(paths, len(entries)) if not flags[i]]
    return bad, uncovered


def invalid(entries):
    return evaluate(entries, ())[0]


def matches(path, entries):
    return not evaluate(entries, (path,))[1]
