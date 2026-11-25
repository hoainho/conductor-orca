"""Public-output hygiene: redact secrets, addresses and credential-bearing URLs from free text."""
import re

PLACEHOLDER = "[đã ẩn]"
_URL = re.compile(r"https?://[^\s)>\]\"'<]+", re.I)
_EMAIL = re.compile(r"[\w.+%-]+@[\w-]+(?:\.[\w-]+)+")
_BEARER = re.compile(r"(?i)\b(bearer|basic|digest)\s+[\w.~+/=-]{4,}")
_SECRET_KEY = r"[\w.-]*(?:password|passwd|pwd|secret|token|api[_-]?key|apikey|authorization|credential|private[_-]?key|auth)[\w.-]*"
# Key (optionally quoted, optionally inside an already JSON-escaped string: \"token\") followed by "=" or ":".
_KEY = re.compile(r"(?i)(\\*[\"']?" + _SECRET_KEY + r"\\*[\"']?)\s*([=:])\s*")
_BARE_VALUE = re.compile(r"\S+")
_LONG = re.compile(r"\b[A-Za-z0-9_\-]{32,}\b")


def strip_url(url):
    """Drop userinfo, query and fragment from a URL."""
    match = re.match(r"(?i)(https?)://(?:[^/@\s]*@)?([^/?#\s]+)([^?#\s]*)", url)
    return "%s://%s%s" % (match.group(1).lower(), match.group(2), match.group(3)) if match else ""


def _url_is_certain(match):
    """False when the URL's end cannot be told apart from the end of the text that belongs to it.

    `_URL` stops at quotes, brackets and angle brackets, all of which may also occur inside a query, fragment or userinfo, and a
    URL inside an escaped string carries the escaping backslash that stripping would drop. So the end is uncertain when a
    stripped URL contains a backslash, or when the stopping character is followed directly by more URL-like text.
    """
    core, text = match.group(0), match.string
    if "\\" in core and strip_url(core) != core:
        return False
    return not re.match(r"[\w%@:/.?#=&~+-]", text[match.end() + 1:match.end() + 2]) or match.end() >= len(text) \
        or text[match.end()].isspace()


def _value_end(text, start):
    """End offset of the credential value that begins at `start`.

    A quoted value runs to its matching closing quote, honouring backslash escapes. A value that sits inside a JSON
    string literal (`\\"abc\\"`, n leading backslashes) closes at a quote preceded by exactly n backslashes; deeper
    escapes of the same quote carry more. An unterminated quote consumes the rest of the text (fail closed).
    """
    if text.startswith(PLACEHOLDER, start):
        return start + len(PLACEHOLDER)  # already redacted: keeps sanitize idempotent across repeated rendering
    quote_at = start
    while quote_at < len(text) and text[quote_at] == "\\":
        quote_at += 1
    depth = quote_at - start
    if quote_at < len(text) and text[quote_at] in "\"'":
        quote = text[quote_at]
        for i in range(quote_at + 1, len(text)):
            if text[i] != quote:
                continue
            run = 0
            while i - run - 1 > quote_at and text[i - run - 1] == "\\":
                run += 1
            if (run % 2 == 0) if depth == 0 else (run == depth):
                return i + 1
        return len(text)
    bare = _BARE_VALUE.match(text, start)
    return bare.end() if bare else start


def _mask_credentials(text):
    out, pos = [], 0
    while True:
        match = _KEY.search(text, pos)
        if not match:
            out.append(text[pos:])
            return "".join(out)
        out.append(text[pos:match.start()] + match.group(1) + match.group(2) + PLACEHOLDER)
        pos = max(_value_end(text, match.end()), match.end())


def sanitize(text, limit=None):
    text = " ".join(str(text if text is not None else "").split())
    # Credential values are masked whole, on the original representation: URL rewriting would change their boundaries.
    text = _BEARER.sub(lambda m: m.group(1) + " " + PLACEHOLDER, text)
    text = _mask_credentials(text)
    if not all(_url_is_certain(m) for m in _URL.finditer(text)):
        return PLACEHOLDER  # fail closed: suppress the whole field rather than guess where a URL ends
    text = _URL.sub(lambda m: strip_url(m.group(0)), text)
    text = _EMAIL.sub("[email]", text)
    text = _LONG.sub(PLACEHOLDER, text)
    if limit and len(text) > limit:
        text = text[: limit - 1].rstrip() + "…"
    return text
