"""Builders for `omp usage --json` shaped reports used by the quota tests (shape copied from a live read on 2026-12-07)."""
from contextlib import closing
import copy
import sqlite3
from unittest.mock import patch

from conductor_orca import quota

NOW = 1796617909.0          # 2026-12-07T04:31:49Z (11:31 in Vietnam)
DAY = 86400.0
HOUR = 3600.0
RULES = quota.load_rules()


def _limit(lid, window, left, reset, tier=None):
    scope = {"windowId": window}
    if tier:
        scope["tier"] = tier
    return {"id": lid, "scope": scope,
            "window": {"id": window, "resetsAt": int(reset * 1000)},
            "amount": {"remainingFraction": left, "usedFraction": 1 - left}}


def usage(anthropic=(0.97, 0.17, 6.5 * DAY), fable=(1.0, 6.5 * DAY),
          codex=(("hoainho.work@example.test", 0.8, 3.9 * DAY), ("hoangtam.le@example.test", 0.8, 3.1 * DAY)),
          devin=(("one@example.test", 0.98, 6.0 * DAY), ("two@example.test", 1.0, 6.0 * DAY)),
          minimax=(0.44, 0.0, 6.2 * DAY), now=NOW, xai=True, devin_balance=0.0):
    """Each tuple is (weekly left, [5h used,] seconds until the weekly reset). devin_balance: every Devin seat's signed
    overage balance in USD (0.0, an unfunded seat, by default); None omits the field (unknown)."""
    reports = []
    for email, left, reset in codex:
        reports.append({"provider": "openai-codex", "limits": [_limit("openai-codex:primary", "7d", left, now + reset)],
                        "metadata": {"email": email, "allowed": left > 0, "limitReached": left <= 0}})
    a_left, a_5h, a_reset = anthropic
    reports.append({"provider": "anthropic", "limits": [
        _limit("anthropic:5h", "5h", 1 - a_5h, now + 2 * HOUR),
        _limit("anthropic:7d", "7d", a_left, now + a_reset),
        _limit("anthropic:7d:fable", "7d", fable[0], now + fable[1], tier="fable")],
        "metadata": {"email": "claude@example.test"}})
    m_left, m_5h, m_reset = minimax
    reports.append({"provider": "minimax-code", "limits": [
        _limit("general:5h", "5h", 1 - m_5h, now + 3 * HOUR), _limit("general:7d", "7d", m_left, now + m_reset)],
        "metadata": {}})
    for cid, (email, left, reset) in enumerate(devin, 101):
        meta = {"email": email, "credentialId": cid}
        if devin_balance is not None:
            meta["overageBalanceUsd"] = devin_balance
        reports.append({"provider": "devin", "fetchedAt": int(now * 1000),
                        "limits": [_limit("devin:quota:weekly", "7d", left, now + reset)], "metadata": meta})
    if xai:
        reports.append({"provider": "xai-oauth", "limits": [_limit("xai:1w", "1w", 0.36, now + DAY)], "metadata": {}})
    return {"reports": reports}


def weekly_only_codex_usage():
    """Codex's observed single-7d-window report: A empty, B has 32% left."""
    raw = usage(codex=(("hoainho.work@example.test", 0.0, 3 * DAY), ("hoangtam.le@example.test", 0.32, 3 * DAY)))
    for report in raw["reports"]:
        if report["provider"] == "openai-codex":
            report.update(fetchedAt=int(NOW * 1000), status="ok" if report["metadata"]["allowed"] else "warning")
    return raw


def pools(**kw):
    return quota.parse_usage(usage(**kw), RULES)


def clone(value):
    return copy.deepcopy(value)


def fixture_credentials(raw):
    return {r["metadata"]["credentialId"]: (False, 0) for r in raw["reports"] if r["provider"] == "devin"
            and type(r.get("metadata", {}).get("credentialId")) is int}


def fixture_gate(role, family, current, task, usage, rules, **kw):
    with patch.object(quota.devin, "read_metadata", return_value=(fixture_credentials(usage), {})):
        return quota.run_gate(role, family, current, task, usage, rules, **kw)


def make_db(directory, credentials=None, blocks=(), *, raw=None):
    if credentials is None:
        credentials = [(cid, "oauth", None) for cid in fixture_credentials(raw)]
    directory.mkdir(parents=True, exist_ok=True)
    with closing(sqlite3.connect(directory / "agent.db")) as db, db:
        db.executescript("""
            DROP TABLE IF EXISTS auth_credential_blocks;
            DROP TABLE IF EXISTS auth_credentials;
            CREATE TABLE auth_credentials (id INTEGER PRIMARY KEY, provider TEXT, credential_type TEXT, disabled_cause TEXT);
            CREATE TABLE auth_credential_blocks (credential_id INTEGER, provider_key TEXT, block_scope TEXT,
                                                 blocked_until_ms INTEGER, updated_at INTEGER);
        """)
        db.executemany("INSERT INTO auth_credentials VALUES (?, 'devin', ?, ?)", credentials)
        db.executemany("INSERT INTO auth_credential_blocks VALUES (?, ?, '', ?, 0)", blocks)
