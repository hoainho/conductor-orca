"""Quota pacing gate (stub: not implemented yet)."""
import json
import os

RULES_PATH = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "config", "routing-rules.json")


def load_rules(path=None):
    with open(path or os.environ.get("ROUTING_RULES") or RULES_PATH) as f:
        return json.load(f)


def parse_usage(raw, rules):
    raise NotImplementedError


def days_to_reset(reset_at, now, virtual_day=0):
    raise NotImplementedError


def daily_budget(left, reset_at, now, reserve, virtual_day=0):
    raise NotImplementedError


def decide(*a, **k):
    raise NotImplementedError


def rotation_message(*a, **k):
    raise NotImplementedError


def send_status(*a, **k):
    raise NotImplementedError


def run_gate(*a, **k):
    raise NotImplementedError
