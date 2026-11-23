"""Public-output hygiene: redact secrets, addresses and credential-bearing URLs from free text."""
import re

_URL = re.compile(r"https?://[^\s)>\]\"'<]+", re.I)
_EMAIL = re.compile(r"[\w.+%-]+@[\w-]+(?:\.[\w-]+)+")
_BEARER = re.compile(r"(?i)\b(bearer|basic|digest)\s+[\w.~+/=-]{4,}")
_SECRET_KEY = r"[\w.-]*(?:password|passwd|pwd|secret|token|api[_-]?key|apikey|authorization|credential|private[_-]?key|auth)[\w.-]*"
_KEYVAL = re.compile(r"(?i)([\"']?" + _SECRET_KEY + r"[\"']?)\s*([=:])\s*(\"[^\"]*\"|'[^']*'|\S+)")
_LONG = re.compile(r"\b[A-Za-z0-9_\-]{32,}\b")


def strip_url(url):
    """Drop userinfo, query and fragment from a URL."""
    match = re.match(r"(?i)(https?)://(?:[^/@\s]*@)?([^/?#\s]+)([^?#\s]*)", url)
    return "%s://%s%s" % (match.group(1).lower(), match.group(2), match.group(3)) if match else ""


def sanitize(text, limit=None):
    text = " ".join(str(text if text is not None else "").split())
    text = _URL.sub(lambda m: strip_url(m.group(0)), text)
    text = _BEARER.sub(lambda m: m.group(1) + " [đã ẩn]", text)
    text = _KEYVAL.sub(lambda m: "%s%s[đã ẩn]" % (m.group(1), m.group(2)), text)
    text = _EMAIL.sub("[email]", text)
    text = _LONG.sub("[đã ẩn]", text)
    if limit and len(text) > limit:
        text = text[: limit - 1].rstrip() + "…"
    return text
