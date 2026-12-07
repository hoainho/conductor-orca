#!/usr/bin/env python3
"""Merge proposals/omp-config-2026-12.yml into a COPY of the omp config. Never writes the live file.

  python3 proposals/omp_config_merge.py ~/.omp/agent/config.yml > "$CANDIDATE"   (see omp-config-2026-12.md)

modelRoles: the fragment's keys replace the same keys (others such as judge, jev, memory stay).
retry.fallbackChains: chains keyed on openai-codex, anthropic, minimax-code or devin are replaced by the fragment's;
other chains are kept. update.auto: set from the fragment. Every other key is kept.
Prints the merged YAML on stdout and the change list on stderr; exit 1 (nothing on stdout) on any violation.
"""
import copy
import os
import sys

import yaml

FRAGMENT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "omp-config-2026-12.yml")


MANAGED_PROVIDERS = ("openai-codex", "anthropic", "minimax-code", "devin")


def _provider(selector):
    return str(selector).split(",")[0].split(":")[0].split("/")[0]


def _family(selector):
    s = str(selector).lower()
    return "claude" if "claude" in s else "gpt" if "gpt" in s else "minimax" if "minimax" in s else s


def merge(config, fragment):
    """modelRoles: the fragment's keys replace the same keys. retry.fallbackChains: every existing chain keyed on a
    managed provider (it would conflict with the new native -> Devin chains) is removed on purpose and listed; chains
    keyed on anything else are kept; then the fragment's chains are added. update: set from the fragment."""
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
            if _provider(key) in MANAGED_PROVIDERS and key not in chains:
                changes.append("retry.fallbackChains[%s] removed (managed provider): %s" % (key, values))
            elif key not in chains:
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
    for key, values in chains.items():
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
