#!/usr/bin/env python3
"""Merge proposals/omp-config-2026-12.yml into a COPY of the omp config. Never writes the live file.

  python3 proposals/omp_config_merge.py ~/.omp/agent/config.yml > "$CANDIDATE"   (see omp-config-2026-12.md)

modelRoles: the fragment's keys replace the same keys (others such as judge, jev, memory stay).
retry.fallbackChains: chains that conflict with the fragment's (same model, or a glob matching one) are removed and
listed; other chains (other models, role keys) are kept. update.auto: set from the fragment. Every other key is kept.
Prints the merged YAML on stdout and the change list on stderr; exit 1 (nothing on stdout) on any violation.
"""
import copy
import fnmatch
import json
import os
import sys

import yaml

FRAGMENT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "omp-config-2026-12.yml")


def _provider(selector):
    return str(selector).split(",")[0].split(":")[0].split("/")[0]


def _family(selector):
    """Model family from the model id (provider prefix and thinking level dropped). Unknown models are their own family,
    so the same model id on another provider (anthropic/x -> devin/x) is the same family."""
    model = str(selector).split(",")[0].split(":")[0].split("/")[-1].lower()
    return "claude" if "claude" in model else "gpt" if "gpt" in model else "minimax" if "minimax" in model else model


def _base(key):
    return str(key).split(":")[0]


def conflicts(key, managed_keys):
    """An existing chain key conflicts with the managed chains if it names the same model or one of the two is a glob
    that matches the other (`openai-codex/*` vs `openai-codex/gpt-6.2-sol`). Role keys (`default`) never conflict."""
    if "/" not in str(key):
        return False
    base = _base(key)
    return any(base == _base(m) or fnmatch.fnmatchcase(_base(m), base) or fnmatch.fnmatchcase(base, _base(m))
               for m in managed_keys)


def merge(config, fragment):
    """modelRoles: the fragment's keys replace the same keys. retry.fallbackChains: an existing chain that conflicts
    with a managed chain is removed on purpose and listed; every other chain (other models, other providers, role
    keys) is kept; then the fragment's chains are added. update: set from the fragment."""
    out = copy.deepcopy(config or {})
    changes = []
    roles = out.setdefault("modelRoles", {})
    for role, selector in (fragment.get("modelRoles") or {}).items():
        if roles.get(role) != selector:
            changes.append("modelRoles.%s: %s -> %s" % (role, roles.get(role), selector))
            roles[role] = selector
    chains = (fragment.get("retry") or {}).get("fallbackChains")
    if chains is not None:
        retry = out.setdefault("retry", {})
        merged = {}
        for key, values in (retry.get("fallbackChains") or {}).items():
            if key in chains:
                continue
            if conflicts(key, chains):
                changes.append("retry.fallbackChains[%s] removed (conflicts with a managed chain): %s" % (key, values))
            else:
                merged[key] = values
        for key, values in chains.items():
            if (retry.get("fallbackChains") or {}).get(key) != values:
                changes.append("retry.fallbackChains[%s] = %s" % (key, values))
            merged[key] = copy.deepcopy(values)
        retry["fallbackChains"] = merged
    if "update" in fragment:
        update = out.setdefault("update", {})
        for key, value in fragment["update"].items():
            if update.get(key) != value:
                changes.append("update.%s: %s -> %s" % (key, update.get(key), value))
                update[key] = value
    return out, changes


def check(merged):
    """Owner rules the merged config must satisfy (bin/policy-check is still run on the result). -> violations."""
    problems = []
    chains = (merged.get("retry") or {}).get("fallbackChains") or {}
    roles = merged.get("modelRoles") or {}
    for key, values in chains.items():
        if "/" not in str(key):                      # an omp role key: check the selector the role resolves to
            key = str(roles.get(key) or key).split(",")[0]
        for value in values or []:
            if _provider(value) == "minimax-code":
                problems.append("fallback %s -> %s: MiniMax is never a fallback target" % (key, value))
            if _provider(key) == "minimax-code" and _provider(value) == "openai-codex":
                problems.append("chore chain %s falls to Codex (%s)" % (key, value))
            if _provider(key) != "minimax-code" and _family(key) != _family(value):
                problems.append("fallback %s -> %s changes model family" % (key, value))
    if (merged.get("update") or {}).get("auto") is not False:
        problems.append("update.auto is not false")
    return problems


def verify_loaded(candidate, loaded):
    """`loaded` maps an omp key (modelRoles, retry.fallbackChains, update.auto) to the JSON `omp config get <key>
    --json` printed. -> mismatches between what omp loaded and the candidate file."""
    with open(candidate) as handle:
        data = yaml.safe_load(handle) or {}
    problems = []
    for key, text in loaded.items():
        expected = data
        for part in key.split("."):
            expected = (expected or {}).get(part) if isinstance(expected, dict) else None
        try:
            value = json.loads(text).get("value")
        except (ValueError, AttributeError):
            problems.append("%s: omp output is not JSON" % key)
            continue
        if value != expected:
            problems.append("%s: omp loaded %r, candidate has %r" % (key, value, expected))
    return problems


def main(argv):
    if len(argv) >= 2 and argv[1] == "--verify-loaded":
        # omp_config_merge.py --verify-loaded CANDIDATE KEY=FILE ...   (exit 1 on any mismatch)
        loaded = {}
        for item in argv[3:]:
            key, path = item.split("=", 1)
            with open(path) as handle:
                loaded[key] = handle.read()
        problems = verify_loaded(argv[2], loaded)
        for line in problems:
            print("PROBLEM: " + line, file=sys.stderr)
        return 1 if problems else 0
    if len(argv) != 2:
        print(__doc__, file=sys.stderr)
        return 64
    with open(argv[1]) as handle:
        config = yaml.safe_load(handle) or {}
    with open(FRAGMENT) as handle:
        fragment = yaml.safe_load(handle)
    merged, changes = merge(config, fragment)
    problems = check(merged)
    for line in changes:
        print("change: " + line, file=sys.stderr)
    for line in problems:
        print("PROBLEM: " + line, file=sys.stderr)
    if problems:
        return 1
    sys.stdout.write(yaml.safe_dump(merged, sort_keys=False, allow_unicode=True))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
