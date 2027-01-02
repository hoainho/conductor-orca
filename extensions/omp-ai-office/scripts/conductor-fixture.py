#!/usr/bin/env python3
"""Rehearse actual Conductor picker logic using only committed synthetic inputs."""
import json
from pathlib import Path
import sys

sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).resolve().parents[3]))
from conductor_orca import picker
from tests.o2_fixtures import clone, OMP_CONFIG, PROFILE, PROVIDERS, usage

# Deliberately conflict with the old standalone MiniMax implementation role to
# show that Conductor's gate stays authoritative. Nothing reads live config.
config = clone(OMP_CONFIG)
config["modelRoles"] = {
    "implement": "anthropic/claude-haiku-5-5:medium",
    "review": "openai-codex/gpt-6.2-sol:medium",
    "verify": "openai-codex/gpt-6.2-sol:medium",
}
config["retry"] = {"fallbackChains": {
    "anthropic/*": ["minimax-code/MiniMax-M3.1-Flash:high"],
}}
providers = clone(PROVIDERS)
providers["independence"]["review_selectors"] = []
common = dict(providers=providers, omp_config=config, status={"blocked": []},
              workers=[], conductor_running=[],
              usage=usage(("anthropic", .5, 1000), ("openai-codex", .6, 1000),
                          ("minimax-code", 1., 1000)))
producer = picker.choose(PROFILE, "implement", **common)
reviewer = picker.choose(PROFILE, "review", against=producer["selector"], **common)
verifier = picker.choose(PROFILE, "verify", against=producer["selector"], **common)
print(json.dumps({"schema_version": 1, "mode": "rehearsal", "producer": producer,
                  "reviewer": reviewer, "verifier": verifier}))
