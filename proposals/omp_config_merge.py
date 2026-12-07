#!/usr/bin/env python3
"""Merge proposals/omp-config-2026-12.yml into a COPY of the omp config. Never writes the live file.

  python3 proposals/omp_config_merge.py ~/.omp/agent/config.yml > /tmp/omp-config.proposed.yml

modelRoles: the fragment's keys replace the same keys (others such as judge, jev, memory stay).
retry.fallbackChains: replaced as a whole by the fragment's chains. update.auto: set from the fragment.
Every other key is kept. Prints the merged YAML on stdout and a short change list on stderr.
"""
import copy
import os
import sys

import yaml

FRAGMENT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "omp-config-2026-12.yml")


def merge(config, fragment):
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
        if retry.get("fallbackChains") != chains:
            changes.append("retry.fallbackChains replaced (%d keys -> %d keys)" % (
                len(retry.get("fallbackChains") or {}), len(chains)))
            retry["fallbackChains"] = copy.deepcopy(chains)
    if "update" in fragment:
        update = out.setdefault("update", {})
        for key, value in fragment["update"].items():
            if update.get(key) != value:
                changes.append("update.%s: %s -> %s" % (key, update.get(key), value))
                update[key] = value
    return out, changes


def check(merged):
    """Owner rules the merged config must satisfy. Returns a list of violations."""
    problems = []
    chains = (merged.get("retry") or {}).get("fallbackChains") or {}
    for key, values in chains.items():
        for value in values or []:
            if key.startswith("minimax-code/") and value.startswith("openai-codex/"):
                problems.append("chore chain %s falls to Codex (%s)" % (key, value))
            family = lambda s: "claude" if "claude" in s else "gpt" if "gpt" in s else "minimax" if "inimax" in s else s
            if not key.startswith("minimax-code/") and family(key) != family(value):
                problems.append("fallback %s -> %s changes model family" % (key, value))
    if (merged.get("update") or {}).get("auto") is not False:
        problems.append("update.auto is not false")
    return problems


def main(argv):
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
