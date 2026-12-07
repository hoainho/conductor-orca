"""Builders for `omp usage --json` shaped reports used by the quota tests (shape copied from a live read on 2026-12-07)."""
import copy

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
          minimax=(0.44, 0.0, 6.2 * DAY), now=NOW, xai=True):
    """Each tuple is (weekly left, [5h used,] seconds until the weekly reset)."""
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
    for email, left, reset in devin:
        reports.append({"provider": "devin", "limits": [_limit("devin:quota:weekly", "7d", left, now + reset)],
                        "metadata": {"email": email}})
    if xai:
        reports.append({"provider": "xai-oauth", "limits": [_limit("xai:1w", "1w", 0.36, now + DAY)], "metadata": {}})
    return {"reports": reports}


def pools(**kw):
    return quota.parse_usage(usage(**kw), RULES)


def clone(value):
    return copy.deepcopy(value)
