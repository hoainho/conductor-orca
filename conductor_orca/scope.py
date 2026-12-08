"""The one `files_in_scope` matcher, used by the Claude hooks and bin/report-check.

An entry is a repo-relative file path, or a pattern when it holds `*` or `?`: `*` and `?` stay inside one path segment,
`**/` is any number of directories (also none), `**` is anything. Matching is on strings only, so `dir/**` covers files
in directories that do not exist yet. A pattern never matches a path that is not canonical (`a/../b`, `/a`, `./a`).
"""
import posixpath
import re


def is_pattern(entry):
    return "*" in entry or "?" in entry


def _regex(pattern):
    out, i = "", 0
    while i < len(pattern):
        if pattern.startswith("**/", i):
            out, i = out + "(?:.*/)?", i + 3
        elif pattern.startswith("**", i):
            out, i = out + ".*", i + 2
        else:
            c = pattern[i]
            out, i = out + ("[^/]*" if c == "*" else "[^/]" if c == "?" else re.escape(c)), i + 1
    return out


def _canonical(path):
    return (path == posixpath.normpath(path) and not posixpath.isabs(path) and path not in (".", "..")
            and not path.startswith("../"))


def matches(path, entries):
    """Is the repo-relative `path` covered by the scope `entries`?"""
    return any(path == entry or (is_pattern(entry) and _canonical(path) and
                                 re.fullmatch(_regex(entry), path, re.S) is not None) for entry in entries)
