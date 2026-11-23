"""Shared fixtures for the monitoring tools: fixed clock, profiles, ledger lines, fake commands and HTTP."""
import json
from datetime import datetime, timedelta, timezone

from conductor_orca.health_config import load_config

NOW = datetime(2026, 11, 23, 10, 0, 0, tzinfo=timezone.utc)
CFG = load_config()
PROFILES = {
    "personal": {"company": "personal", "bot": "Nick", "status": "active"},
    "playpark": {"company": "playpark", "bot": "Hoài Nhớ", "status": "needs_owner"},
    "smartosc": {"company": "smartosc", "bot": "Thảo Nhi", "status": "needs_owner"},
}
POLICY = {"profiles": PROFILES}


def ago(**kw):
    return (NOW - timedelta(**kw)).isoformat()


def ms(**kw):
    return int((NOW - timedelta(**kw)).timestamp() * 1000)


def line(company="personal", item=1, dispatch="d1", role="implement", attempt=1, outcome="accepted", hours=2, **extra):
    row = {"schema_version": 1, "ts": ago(hours=hours), "company": company, "item": item, "dispatch": dispatch, "role": role,
           "model_requested": "@" + role, "model_actual": "openai-codex/gpt-6-astra", "provider": "openai-codex",
           "attempt": attempt, "outcome": outcome, "duration_s": 600, "tokens": {"input": 800, "output": 200}}
    row.update(extra)
    return row


def item(number, status="in_progress", title="Task", links=None, hours_idle=1, **extra):
    row = {"number": number, "title": title, "status": status, "links": links or [], "question": None,
           "description": "", "doneMeans": "", "lastActivityAt": ms(hours=hours_idle), "updatedAt": ms(hours=hours_idle),
           "closedAt": None}
    row.update(extra)
    return row


def dispatch_link(ref="ctx_1", state="working", report=None, settled_hours=None, title="worker"):
    return {"kind": "dispatch", "ref": ref, "state": state, "title": title, "report": report,
            "startedAt": ms(hours=5), "settledAt": ms(hours=settled_hours) if settled_hours is not None else None}


HEALTHY_HTTP = {"phoenix": 200, "collector": 200, "nano_brain": 200, "nano_brain_text": '{"status":"ok","ready":true}'}


def usage(*reports):
    return {"reports": list(reports)}


def usage_report(provider="openai-codex", remaining=0.7, limit_reached=False, email="owner@example.com", reset_h=48):
    return {"provider": provider, "limits": [{"label": "7 days", "amount": {"remainingFraction": remaining},
                                               "window": {"resetsAt": ms(hours=-reset_h)}}],
            "metadata": {"limitReached": limit_reached, "email": email}}


def base_inputs(**over):
    inputs = {"now": NOW, "profiles": PROFILES, "http": dict(HEALTHY_HTTP), "docker_rc": 0, "usage": usage(usage_report()),
              "workers": [], "items": {"personal": [], "__nho__": []}, "spans": {"personal": []}, "ledger": [], "judge_log": [],
              "jev": {"last_success": NOW - timedelta(minutes=5), "probe": None}}
    inputs.update(over)
    return inputs


class FakeRun:
    """Callable replacing health_sources.run_cmd; routes on the command words."""

    def __init__(self, routes=None):
        self.routes = routes or {}
        self.calls = []

    def __call__(self, cmd, timeout=45, stdin=None):
        self.calls.append(list(cmd))
        text = " ".join(cmd)
        for needle, reply in self.routes.items():
            if needle in text:
                reply = reply(cmd) if callable(reply) else reply
                if isinstance(reply, tuple):
                    return reply
                return 0, reply if isinstance(reply, str) else json.dumps(reply), ""
        return 127, "", "no route for " + text
