"""The one `files_in_scope` matcher, used by the Claude hooks and bin/report-check.

An entry is a repo-relative file path, or a pattern when it holds `*` or `?`: `*` and `?` stay inside one path segment,
`**/` is any number of directories (also none), `**` is anything. Matching is on strings only, so `dir/**` covers files
in directories that do not exist yet. Only canonical repo-relative strings count: a path such as `a/../b`, `/a` or
`./a` is never covered, and one entry written that way (or with `//` or a trailing `/`) voids the whole list, as does
an empty or whitespace-only entry. Entries are never trimmed: a file name may start or end with a space.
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


def invalid(entries):
    """The entries that are not canonical repo-relative paths or patterns. Both gates refuse a list that has any."""
    return sorted(entry for entry in entries if not entry.strip() or not _canonical(entry))


def matches(path, entries):
    """Is the repo-relative `path` covered by the scope `entries`?"""
    if invalid(entries) or not _canonical(path):
        return False
    return any(path == entry or (is_pattern(entry) and re.fullmatch(_regex(entry), path, re.S) is not None)
               for entry in entries)
