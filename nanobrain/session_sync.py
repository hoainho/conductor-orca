#!/usr/bin/env python3
"""Incrementally sync local agent session transcripts into a running NanoBrain.

Usage:
  nanobrain_session_sync.py --config ~/.nano-brain/session-sync.json [--dry-run] [--limit N]

One invocation is one finite pass: discover transcripts (OMP, Pi, Claude Code,
Codex incl. .jsonl.zst, Jev worker JSON events, legacy NanoBrain Markdown exports),
upsert through POST /api/v1/write and checkpoint each fully-synced source file in
a private state file. Compact sources index deterministic extracts, not transcripts:
at most 12 KiB UTF-8 per document, without tool bodies, code, attachments or credentials.
Jev keeps only the last completed assistant text, labelled as unverified worker
output. Its user intent comes only from a bounded, validated adjacent Jev state;
worker prompts are never user context, and unavailable context is explicit.
Codex explicitly marked commentary is excluded; unlabelled historical prose is
retained rather than guessed to be final. Pi/legacy retain historical rendering.
Projection versions reprocess unchanged files without changing document identity.
Source transcripts are never modified. Standard library only.
Compact documents carry session_context in addition to session_sync/source tags.
HTTP targets must be local loopback origins; redirects and proxies are disabled.
With `"glob": true`, a source path can match multiple explicit transcript roots;
use this for OMP named profiles, not to crawl unrelated files or directories.
"""
from __future__ import annotations

import argparse
import errno
import fcntl
import fnmatch
import glob
import hashlib
import ipaddress
import json
import os
import pathlib
import re
import shutil
import signal
import stat
import statistics
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request
from collections import Counter
from contextlib import ExitStack
from datetime import datetime, timezone
from typing import Any, Iterator

SOURCE_TYPES = ("omp", "pi", "claude", "codex", "jev", "legacy", "conductor")
MAX_PART_BYTES = 240_000  # UTF-8 bytes per document including the per-part header
HEADER_RESERVE = 4_096  # bytes reserved for the per-part header
HTTP_TIMEOUT = 120
CHECKPOINT_INTERVAL = 2.0
COLLECTION = "sessions"
STATE_VERSION = 1
COMPACT_SOURCES = frozenset({"omp", "claude", "codex", "jev"})
PROJECTION_VERSION = 2
MAX_COMPACT_BYTES = 12 * 1024  # Includes the document header, not the HTTP envelope.
COMPACT_MESSAGE_BYTES = 2048  # Head/tail excerpts preserve initial and latest context.
MAX_JEV_STATE_BYTES = 1024 * 1024  # One adjacent state file; never search for context.
_JEV_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,95}\Z")
_UUID = re.compile(r"[0-9a-fA-F]{8}(?:-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12}\Z")
_JEV_PATH = re.compile(
    r"(?i)(?:https?://|file://|[A-Z]:[\\/]|~/|/|\.\.?/)[^\s<>\"'`]+"
    r"|(?<![\w])(?:[\w.-]+[/\\])+[\w./\\-]+"
    r"|(?<![\w])[\w.-]+\.(?:py|[cm]?[jt]sx?|jsonl?|ya?ml|toml|md|sh|tsx|rs|go|java|cpp|h|env)\b"
)
_JEV_SOURCE_LINE = re.compile(
    r"(?i)^\s*(?:[{}\[\]]|(?:def|class|import|from|export|const|let|var|function|return)\s"
    r"|(?:Traceback|File \"|at \S+\s*\()|[\w.]+\s*(?:=\s*|\()|[\"'][^\"']+[\"']\s*:)"
)

_ROLES = ("user", "assistant")
_TEXT_TYPES_PLAIN = frozenset({"text"})
_TEXT_TYPES_CODEX = frozenset({"input_text", "output_text", "text"})
_DATA_URI = re.compile(r"data:[\w/.+-]+;base64,[A-Za-z0-9+/=_-]+")
_BASE64_RUN = re.compile(r"[A-Za-z0-9+/=]{1500,}")
_LEGACY_MESSAGE = re.compile(r"(?m)^## (?:User|Assistant)\b")
_FENCED = re.compile(r"(?ms)^[ \t]*(`{3,}|~{3,})[^\n]*\n.*?(?:^[ \t]*\1[^\n]*(?:\n|$)|\Z)")
_PAYLOAD_TAGS = (
    "attachment", "attachments", "file", "file_content", "file_contents", "image",
    "file-content", "file-contents", "system", "developer", "environment_details",
    "system-reminder", "environment_context", "instructions", "developer_instructions",
    "system_instruction", "tool_result", "tool_output", "untrusted_text",
)
_PAYLOAD_NAMES = "|".join(sorted(_PAYLOAD_TAGS, key=len, reverse=True))
_PAYLOAD_BLOCK = re.compile(
    r"<(?:" + _PAYLOAD_NAMES + r")\b[^>]*?/\s*>"
    r"|<(" + _PAYLOAD_NAMES + r")\b[^>]*>.*?(?:</\1\s*>|\Z)", re.I | re.S
)
_PEM = re.compile(r"-----BEGIN [^\r\n-]+-----.*?(?:-----END [^\r\n-]+-----|\Z)", re.S)
_JWT = r"eyJ[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+"
_TOKEN = re.compile(
    r"\b(?:sk-(?:proj-|ant-)?[A-Za-z0-9_-]{16,}|gh[pousr]_[A-Za-z0-9_]{16,}"
    r"|github_pat_[A-Za-z0-9_]{16,}|AKIA[A-Z0-9]{16}"
    r"|" + _JWT + r")\b"
)
_CREDENTIAL = re.compile(
    r"(?im)(?<![\w-])[\"']?(?:api[_-]?key|access[_-]?token|refresh[_-]?token|token|password|secret"
    r"|client[_-]?secret|private[_-]?key|secret[_-]?key|authorization)[\"']?"
    r"\s*[:=]\s*(?:Bearer\s+)?(?:[\"'][^\"'\n]*[\"']|[^\s,;]+)"
)
_AUTH_BEARER = re.compile(r"(?i)\bauthorization\s+Bearer\s+[^\s,;\"']+")
_PROSE_URL = re.compile(r"(?:https?://|/|\./|\.\./)[^\s<>\"']+", re.I)
_OPAQUE = re.compile(r"[A-Za-z0-9_+/=-]{160,}|([^\s])\1{159,}")
_TRANSCRIPT_PATH = re.compile(r"(?:[A-Za-z]:[\\/]|/)[^\s<>\"']*\.jsonl(?:\.zst)?")
_SYNTHETIC_PREFIXES = (
    "# agents.md instructions", "# instructions for ", "you are an ai ",
    "you are chatgpt", "you are codex", "you are omp", "<system",
    "<developer", "<environment_context", "<instructions",
    "this session is being continued from a previous conversation",
)
_COUNTERS = (
    "discovered", "changed", "skipped", "deferred", "written",
    "unchanged_documents", "deleted", "empty", "unavailable", "malformed_lines", "errors",
)


class SyncError(Exception):
    """A recoverable per-file or per-request failure."""


# --------------------------------------------------------------------------
# Small helpers
# --------------------------------------------------------------------------

def _clean(text: str) -> str:
    """Make text safe for JSON/UTF-8/Postgres without altering human content."""
    return text.replace("\x00", "").encode("utf-8", "replace").decode("utf-8")


def _one_line(text: str, limit: int) -> str:
    return " ".join(_clean(text).split())[:limit]


def _iso_mtime(path: pathlib.Path) -> str:
    return datetime.fromtimestamp(path.stat().st_mtime, timezone.utc).isoformat()


def _fallback_id(path: pathlib.Path) -> str:
    return hashlib.sha256(str(path.absolute()).encode("utf-8", "replace")).hexdigest()


def _sha256(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _text_of(content: Any, types: frozenset[str]) -> str:
    """Concatenate human text blocks; every other block type is dropped."""
    if isinstance(content, str):
        return content
    if not isinstance(content, list):
        return ""
    out = []
    for block in content:
        if isinstance(block, str):
            out.append(block)
        elif isinstance(block, dict) and block.get("type") in types:
            text = block.get("text")
            if isinstance(text, str):
                out.append(text)
    return "\n".join(out)


def _excerpt(text: str, budget: int) -> str:
    data = text.encode("utf-8")
    if len(data) <= budget:
        return text
    marker = "\n[… excerpt …]\n"
    remaining = budget - len(marker.encode("utf-8"))
    head = remaining // 2
    return data[:head].decode("utf-8", "ignore") + marker + data[-(remaining - head):].decode("utf-8", "ignore")


def _project_text(text: str, *, budget: int | None = COMPACT_MESSAGE_BYTES,
                  redactions: list[bool] | None = None, conductor: bool = False) -> str:
    """Conservative local extraction only; never infer facts or translate prose."""
    text = _clean(text).strip()
    if conductor:
        text = text.replace("\r\n", "\n").replace("\r", "\n")
    text = (_CONDUCTOR_PAYLOAD if conductor else _PAYLOAD_BLOCK).sub("", text).strip()
    if text.lower().startswith(_SYNTHETIC_PREFIXES):
        return ""
    text = (_CONDUCTOR_FENCED if conductor else _FENCED).sub("", text)
    before = text
    text = _PEM.sub("", text)
    if redactions is not None and text != before:
        redactions.append(True)
    if conductor:
        text = _conductor_redact(text, redactions)
        text = _CONDUCTOR_MEDIA.sub(_CONDUCTOR_ATTACHMENT, text)
    text = re.sub(r"!\[[^\]]{0,1000}\]\([^)]{0,1000}\)" if conductor else r"!\[[^\]]*\]\([^)]*\)",
                  _conductor_attachment if conductor else "", text)
    attachment_indent = r"[ \t]*" if conductor else r"\s*"
    text = re.sub(r"(?im)^" + attachment_indent + r"(?:\[?(?:attached|attachment|image|screenshot|transcript_path)"
                  r"\b[^\n]*|(?:file|filename|mime[_-]?type|content[_-]?type|size_bytes)\s*:[^\n]*)$",
                  _conductor_attachment if conductor else "", text)
    text = _DATA_URI.sub("", text)
    # Drop URL parameters wholesale: credentials need not use a recognizable key.
    # This affects prose only, never the stable document source_path identity.
    before = text
    text = _PROSE_URL.sub(lambda m: m[0].split("?", 1)[0].split("#", 1)[0], text)
    text = _AUTH_BEARER.sub("[credential omitted]", text)
    text = (_CONDUCTOR_TOKEN if conductor else _TOKEN).sub("[credential omitted]", text)
    text = (_CONDUCTOR_LABELED.sub(_conductor_omit, text) if conductor
            else _CREDENTIAL.sub("[credential omitted]", text))
    if redactions is not None and text != before:
        redactions.append(True)
    text = _OPAQUE.sub("[opaque payload omitted]", text)
    text = (_CONDUCTOR_TRANSCRIPT_PATH if conductor else _TRANSCRIPT_PATH).sub("[transcript omitted]", text)
    text = re.sub(r"\n{3,}", "\n\n", text).strip()
    return _excerpt(text, budget) if budget is not None and text else text


def projection_version(source: str) -> int:
    return PROJECTION_VERSION if source in COMPACT_SOURCES else 0


# --------------------------------------------------------------------------
# JSONL reading (plain and zstd-compressed) with stable snapshots
# --------------------------------------------------------------------------

def _decode_line(line: bytes, malformed: list[int]) -> Any:
    stripped = line.strip()
    if not stripped:
        return None
    try:
        return json.loads(stripped)
    except (ValueError, RecursionError):
        # Only a final unterminated line may be a partial write by a live process.
        if line.endswith(b"\n"):
            malformed[0] += 1
        return None


def _find_zstd() -> str:
    path = os.pathsep.join(
        filter(None, [os.environ.get("PATH"), "/opt/homebrew/bin", "/usr/local/bin", "/usr/bin"])
    )
    found = shutil.which("zstd", path=path)
    if not found:
        raise SyncError("zstd executable not found (needed for .zst transcripts)")
    return found


def _read_zst(path: pathlib.Path, malformed: list[int]) -> Iterator[Any]:
    with tempfile.TemporaryFile() as err:
        proc = subprocess.Popen(
            [_find_zstd(), "-dc", "--", str(path)],
            stdout=subprocess.PIPE,
            stderr=err,
            stdin=subprocess.DEVNULL,
        )
        try:
            assert proc.stdout is not None
            for line in proc.stdout:
                obj = _decode_line(line, malformed)
                if obj is not None:
                    yield obj
            code = proc.wait()
        finally:
            if proc.poll() is None:
                proc.kill()
                proc.wait()
            if proc.stdout:
                proc.stdout.close()
        if code != 0:
            err.seek(0)
            detail = err.read(2000).decode("utf-8", "replace").strip()
            raise SyncError(f"zstd exited {code} for {path}: {detail}")


def _read_jsonl(path: pathlib.Path, max_bytes: int | None, malformed: list[int]) -> Iterator[Any]:
    if path.name.endswith(".zst"):
        yield from _read_zst(path, malformed)
        return
    with open(path, "rb") as fh:
        remaining = os.fstat(fh.fileno()).st_size if max_bytes is None else max_bytes
        while remaining > 0:
            line = fh.readline(remaining)
            if not line:
                break
            remaining -= len(line)
            obj = _decode_line(line, malformed)
            if obj is not None:
                yield obj


# --------------------------------------------------------------------------
# Session parsing
# --------------------------------------------------------------------------

class _Acc:
    """Accumulates session metadata and rendered messages."""

    def __init__(self, compact: bool = False) -> None:
        self.compact = compact
        self.session_id: str | None = None
        self.cwd: str | None = None
        self.title: str | None = None
        self.created: str | None = None
        self.parent: str | None = None
        self.user_context = "unavailable"
        self.messages: list[tuple[str, str | None, str]] = []

    def set_once(self, attr: str, value: Any) -> None:
        if getattr(self, attr) is None and isinstance(value, str) and value.strip():
            setattr(self, attr, value)

    def add(self, role: str, ts: Any, text: str) -> None:
        text = _project_text(text) if self.compact else _clean(text)
        if text.strip():
            self.messages.append((role, ts if isinstance(ts, str) else None, text))


def _feed_omp(acc: _Acc, obj: dict) -> None:
    kind = obj.get("type")
    if kind == "session":
        acc.set_once("session_id", obj.get("id"))
        acc.set_once("cwd", obj.get("cwd"))
        acc.set_once("created", obj.get("timestamp"))
        acc.set_once("parent", obj.get("parentSession"))
        if isinstance(obj.get("title"), str) and obj["title"].strip():
            acc.title = obj["title"]
    elif kind == "title":
        if isinstance(obj.get("title"), str) and obj["title"].strip():
            acc.title = obj["title"]
    elif kind == "message":
        msg = obj.get("message")
        if isinstance(msg, dict) and msg.get("role") in _ROLES:
            acc.add(msg["role"], obj.get("timestamp"), _text_of(msg.get("content"), _TEXT_TYPES_PLAIN))


def _jev_text(text: str) -> str:
    """Project prose only, with stricter path/source removal than historical sources."""
    text = _FENCED.sub("", _PAYLOAD_BLOCK.sub("", _clean(text)))
    text = re.sub(r"<(think|thinking|reasoning|analysis|source|code)\b[^>]*>.*?(?:</\1\s*>|\Z)",
                  "", text, flags=re.I | re.S)
    text = re.sub(r"`[^`\n]*`", "", text)
    text = "\n".join(line for line in text.splitlines() if not _JEV_SOURCE_LINE.match(line))
    text = _JEV_PATH.sub("[path omitted]", text)
    text = _project_text(text)
    # Redaction markers alone are not an outcome or user intent.
    meaningful = re.sub(r"\[[^\]\n]*omitted\]", "", text)
    return text if any(ch.isalnum() for ch in meaningful) else ""


def _jev_final_text(text: str) -> str:
    """Keep a report's summary, never its file lists, verification logs or extra payload."""
    stripped = text.strip()
    fenced = re.fullmatch(r"```(?:json)?\s*\n(.*?)\n```\s*", stripped, re.S)
    candidate = next((line.strip() for line in reversed(stripped.splitlines())
                      if line.lstrip().startswith("{")), None)
    if stripped.startswith(("{", "[")) or fenced or candidate:
        try:
            report = json.loads(fenced[1] if fenced else stripped
                                if stripped.startswith(("{", "[")) else candidate)
        except (ValueError, RecursionError):
            return ""
        if not isinstance(report, dict) or report.get("status") not in ("done", "blocked"):
            return ""
        summary = report.get("summary")
        if not isinstance(summary, str):
            return ""
        for key in ("changedFiles", "verification"):
            if key in report and (not isinstance(report[key], list)
                                  or not all(isinstance(item, str) for item in report[key])):
                return ""
        summary = _jev_text(summary)
        return f"Worker-reported status: {report['status']} (unverified).\n{summary}" if summary else ""
    return _jev_text(text)


def _feed_jev(acc: _Acc, obj: dict) -> None:
    kind = obj.get("type")
    if kind == "session":
        # Only canonical UUIDs are retained; arbitrary header strings can carry secrets.
        sid = obj.get("id")
        if isinstance(sid, str) and _UUID.fullmatch(sid):
            acc.set_once("session_id", sid)
    elif kind == "auto_retry_end" and obj.get("success") is False:
        acc.messages.clear()
    elif kind == "message_end":
        msg = obj.get("message")
        if not isinstance(msg, dict) or msg.get("role") != "assistant":
            return
        # A later failed, empty or tool turn must not resurrect an earlier outcome.
        acc.messages.clear()
        content = msg.get("content")
        if (msg.get("stopReason") != "stop" or msg.get("errorMessage")
                or any(msg.get(key) in ("analysis", "commentary") for key in ("phase", "channel"))
                or not isinstance(content, list)):
            return
        if any(isinstance(block, dict) and block.get("type") in ("toolCall", "tool_use")
               for block in content):
            return
        text = "".join(block["text"] for block in content
                       if isinstance(block, dict) and block.get("type") == "text"
                       and isinstance(block.get("text"), str))
        text = _jev_final_text(text)
        if text:
            # Already projected with Jev's stricter policy; timestamps are not trusted.
            acc.messages.append(("assistant", None, text))


def _jev_state_bytes(path: pathlib.Path) -> bytes:
    """Read only .jev/runs/<run>/state.json beside this exact artifacts directory."""
    path = path.absolute()
    artifacts = path.parent
    run = artifacts.parent
    if (artifacts.name != "artifacts" or run.parent.name != "runs"
            or run.parent.parent.name != ".jev" or not _JEV_ID.fullmatch(run.name)
            or _TOKEN.search(run.name)):
        return b""
    try:
        # Do not follow a transcript, directory or state link outside the configured tree.
        if path.resolve() != path:
            return b""
        fd = os.open(run / "state.json", os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW)
        with os.fdopen(fd, "rb") as fh:
            info = os.fstat(fh.fileno())
            if not stat.S_ISREG(info.st_mode) or info.st_size > MAX_JEV_STATE_BYTES:
                return b""
            data = fh.read(MAX_JEV_STATE_BYTES + 1)
            return data if len(data) <= MAX_JEV_STATE_BYTES else b""
    except OSError:
        return b""


def _jev_context(acc: _Acc, path: pathlib.Path, data: bytes) -> str:
    """Link validated parent intent, never the giant synthesized worker user message."""
    try:
        state = json.loads(data)
    except (ValueError, UnicodeError, RecursionError):
        return "unavailable"
    run = path.absolute().parent.parent
    repo = run.parent.parent.parent
    if (not isinstance(state, dict) or type(state.get("version")) is not int
            or state["version"] != 1 or state.get("id") != run.name
            or not isinstance(state.get("repo"), str)
            or os.path.abspath(state["repo"]) != str(repo)):
        return "unavailable"
    acc.parent = state["id"]
    intent = state.get("intent")
    if not isinstance(intent, str) or not (intent := _jev_text(intent)):
        return "unavailable"
    if acc.messages:
        acc.messages.insert(0, ("user", None, intent))
    return "recovered"


def _feed_claude(acc: _Acc, obj: dict) -> None:
    kind = obj.get("type")
    acc.set_once("session_id", obj.get("sessionId"))
    acc.set_once("cwd", obj.get("cwd"))
    if kind == "ai-title":
        acc.set_once("title", obj.get("aiTitle"))
    elif kind == "custom-title":
        acc.set_once("title", obj.get("customTitle"))
    if kind not in _ROLES or obj.get("ompImported") or obj.get("isMeta"):
        return
    msg = obj.get("message")
    if not isinstance(msg, dict):
        return
    role = msg.get("role") or kind
    if role in _ROLES:
        acc.set_once("created", obj.get("timestamp"))
        acc.add(role, obj.get("timestamp"), _text_of(msg.get("content"), _TEXT_TYPES_PLAIN))


def _codex_parent(payload: dict) -> str | None:
    src = payload.get("source")
    if isinstance(src, dict):
        sub = src.get("subagent")
        spawn = sub.get("thread_spawn") if isinstance(sub, dict) else None
        if isinstance(spawn, dict) and isinstance(spawn.get("parent_thread_id"), str):
            return spawn["parent_thread_id"]
    for key in ("forked_from_id", "parent_session_id"):
        if isinstance(payload.get(key), str):
            return payload[key]
    return None


def _feed_codex(acc: _Acc, obj: dict) -> None:
    kind = obj.get("type")
    payload = obj.get("payload")
    if not isinstance(payload, dict):
        return
    if kind == "session_meta":
        acc.set_once("session_id", payload.get("id") or payload.get("session_id"))
        acc.set_once("cwd", payload.get("cwd"))
        acc.set_once("created", payload.get("timestamp"))
        acc.set_once("parent", _codex_parent(payload))
    elif kind == "turn_context":
        acc.set_once("cwd", payload.get("cwd"))
    elif kind == "response_item" and payload.get("type") == "message":
        role = payload.get("role")
        if role not in _ROLES or any(
            label in ("analysis", "commentary") for label in (payload.get("phase"), payload.get("channel"))
        ):
            return
        acc.add(role, obj.get("timestamp"), _text_of(payload.get("content"), _TEXT_TYPES_CODEX))


_FEEDERS = {"omp": _feed_omp, "pi": _feed_omp, "claude": _feed_claude, "codex": _feed_codex, "jev": _feed_jev}


def _render(source: str, path: pathlib.Path, acc: _Acc, updated: str, malformed: int) -> dict:
    session_id = _clean(acc.session_id).strip() if acc.session_id else _fallback_id(path)
    parent = acc.parent
    if source == "claude" and "subagents" in path.parts:
        parent = parent or session_id
        session_id = f"{session_id}.{path.stem}"
    title = _one_line(_project_text(acc.title) if acc.compact else acc.title, 300) if acc.title else ""
    if not title:
        first_user = next((t for r, _, t in acc.messages if r == "user"), "")
        title = _one_line(first_user, 100) or session_id
    created = acc.created or (acc.messages[0][1] if acc.messages else None) or _iso_mtime(path)
    last_ts = next((ts for _, ts, _ in reversed(acc.messages) if ts), None)
    session = {
        "session_id": session_id,
        "cwd": _clean(acc.cwd) if acc.cwd else "",
        "title": title,
        "created_at": created,
        "updated_at": last_ts or updated or created,
        "parent_session": _clean(parent) if parent else None,
        "message_count": len(acc.messages),
        "malformed_lines": malformed,
        "source": source,
        "transcript_path": str(path),
        **({"user_context": acc.user_context} if source == "jev" else {}),
        "content": "",
    }
    if acc.messages:
        if source in COMPACT_SOURCES:
            # Preserve chronological order, while covering both the original task
            # and latest user context; do not relabel unmarked prose as "final".
            selected = set()
            for role in _ROLES:
                indices = [i for i, (r, _, _) in enumerate(acc.messages) if r == role]
                selected.update(indices[:1])
                selected.update(indices[-3:])
            messages = [m for i, m in enumerate(acc.messages) if i in selected]
            header = _provenance_header(session)
            separators = sum(len(f"## {role.capitalize()}\n\n\n\n".encode("utf-8")) for role, _, _ in messages)
            budget = (MAX_COMPACT_BYTES - 1024 - len(header.encode("utf-8")) - separators) // len(messages)
            session["content"] = header + "".join(
                f"## {role.capitalize()}\n\n{_excerpt(text, budget)}\n\n" for role, _, text in messages
            )
        else:
            session["content"] = _provenance_header(session) + "".join(
                f"## {role.capitalize()}{' · ' + ts if ts else ''}\n\n{text}\n\n" for role, ts, text in acc.messages
            )
    return session


def _provenance_header(session: dict) -> str:
    if session["source"] == "jev":
        context = ("recovered from validated adjacent Jev state (run intent)"
                   if session.get("user_context") == "recovered"
                   else "unavailable; synthesized worker prompts are excluded")
        parent = f"- Parent Jev run: {session['parent_session']}\n" if session.get("parent_session") else ""
        return (
            "# Jev worker context\n\n"
            "- Source: jev\n"
            f"- Session ID: {session['session_id']}\n"
            f"{parent}- Actual user context: {context}\n"
            f"- Projection: compact-v{PROJECTION_VERSION}; final assistant excerpt, not a transcript\n"
            "- Assistant text is worker-reported and unverified, not evidence of run success.\n\n"
        )
    if session["source"] in COMPACT_SOURCES:
        project = _one_line(_project_text(pathlib.Path(session["cwd"]).name), 120)
        return (
            f"# {_one_line(session['title'], 200)}\n\n"
            f"- Source: {session['source']}\n"
            f"- Session ID: {_one_line(session['session_id'], 200)}\n"
            f"- Project: {project}\n"
            f"- Projection: compact-v{PROJECTION_VERSION}; initial and recent excerpts, not a full transcript\n\n"
        )
    lines = [
        f"# {session['title']}",
        "",
        f"- Source: {session['source']}",
        f"- Session ID: {session['session_id']}",
    ]
    if session["cwd"]:
        lines.append(f"- Working directory: {session['cwd']}")
    if session["parent_session"]:
        lines.append(f"- Parent session: {session['parent_session']}")
    lines += [
        f"- Created: {session['created_at']}",
        f"- Updated: {session['updated_at']}",
        f"- Transcript: {session['transcript_path']}",
        f"- Messages: {session['message_count']}",
        "",
        "---",
        "",
        "",
    ]
    return "\n".join(lines)


def _strip_images(text: str) -> str:
    text = _DATA_URI.sub("[image data omitted]", text)
    return _BASE64_RUN.sub("[base64 data omitted]", text)


def _parse_legacy(path: pathlib.Path, max_bytes: int | None) -> dict:
    with open(path, "rb") as fh:
        size = os.fstat(fh.fileno()).st_size if max_bytes is None else max_bytes
        raw = fh.read(size)
    text = _clean(raw.decode("utf-8", "replace"))
    front: dict[str, str] = {}
    body = text
    if text.startswith("---\n"):
        end = text.find("\n---", 4)
        if end != -1:
            for line in text[4:end].splitlines():
                key, sep, value = line.partition(":")
                if not sep:
                    continue
                value = value.strip()
                if value.startswith('"'):
                    try:
                        value = json.loads(value)
                    except ValueError:
                        value = value.strip('"')
                front[key.strip()] = str(value)
            body = text[end + 4:].lstrip("\n")
    body = _strip_images(body).strip()
    count = len(_LEGACY_MESSAGE.findall(body))
    if body and not count:
        count = 1
    acc = _Acc()
    acc.session_id = front.get("session") or None
    acc.cwd = front.get("project") or None
    acc.title = front.get("title") or None
    acc.created = front.get("date") or None
    session = _render("legacy", path, acc, _iso_mtime(path), 0)
    session["message_count"] = count
    session["content"] = ""
    if body:
        session["content"] = _provenance_header(session) + body + "\n"
    session["agent"] = front.get("agent", "")
    return session


def _parse(source: str, path: pathlib.Path, max_bytes: int | None) -> dict:
    if source not in _FEEDERS and source != "legacy":
        raise ValueError(f"unknown source type: {source!r}")
    path = pathlib.Path(path)
    if source == "legacy":
        return _parse_legacy(path, max_bytes)
    feed = _FEEDERS[source]
    acc = _Acc(source in COMPACT_SOURCES)
    malformed = [0]
    for obj in _read_jsonl(path, max_bytes, malformed):
        if isinstance(obj, dict):
            feed(acc, obj)
    state_data = _jev_state_bytes(path) if source == "jev" else b""
    if source == "jev":
        acc.title = "Jev worker context"
        acc.user_context = _jev_context(acc, path, state_data)
    session = _render(source, path, acc, _iso_mtime(path), malformed[0])
    if source == "jev":
        session["context_signature"] = hashlib.sha256(state_data).hexdigest()
    return session


def parse_session(source: str, path: pathlib.Path) -> dict:
    """Parse one transcript into the rendered session dict.

    Keys: session_id, cwd, title, created_at, updated_at, parent_session, content,
    message_count (plus malformed_lines, source, transcript_path). Empty content
    means the transcript has no user/assistant text. A final unterminated JSON
    line is ignored; malformed completed lines are counted in malformed_lines.
    """
    return _parse(source, path, None)


# --------------------------------------------------------------------------
# Documents
# --------------------------------------------------------------------------

# OMP/Pi header IDs repeat across copies; Jev workers also need per-artifact identity.
_TRANSCRIPT_SOURCES = frozenset({"omp", "pi", "jev"})


def identity_version(source: str) -> int:
    return 2 if source in _TRANSCRIPT_SOURCES else 1


def _transcript_id(path: pathlib.Path) -> str:
    return hashlib.sha256(str(pathlib.Path(path).resolve()).encode()).hexdigest()[:16]


def _source_path(source: str, path: pathlib.Path, session_id: str, number: int) -> str:
    transcript = f"/transcript/{_transcript_id(path)}" if source in _TRANSCRIPT_SOURCES else ""
    return f"session://{source}/{session_id}{transcript}/part/{number:06d}"


def _split_utf8(text: str, budget: int) -> list[str]:
    """Split text into chunks of at most budget UTF-8 bytes without losing a byte."""
    data = text.encode("utf-8")
    if len(data) <= budget:
        return [text]
    chunks = []
    pos = 0
    while pos < len(data):
        end = min(pos + budget, len(data))
        if end < len(data):
            cut = data.rfind(b"\n\n", pos + budget // 2, end)
            if cut != -1:
                end = cut + 2
            else:
                cut = data.rfind(b"\n", pos + budget // 2, end)
                if cut != -1:
                    end = cut + 1
                else:
                    while end > pos and (data[end] & 0xC0) == 0x80:
                        end -= 1
        chunks.append(data[pos:end].decode("utf-8"))
        pos = end
    return chunks


def make_documents(source: str, path: pathlib.Path, session: dict, workspace: str) -> list[dict]:
    """Build the stable-path NanoBrain write bodies for a parsed session."""
    content = _clean(session.get("content") or "")
    if not content.strip():
        return []
    session_id = session.get("session_id") or _fallback_id(pathlib.Path(path))
    chunks = _split_utf8(content, MAX_PART_BYTES - HEADER_RESERVE)
    total = len(chunks)
    base_title = _one_line(session.get("title") or session_id, 200)
    docs = []
    for number, chunk in enumerate(chunks, 1):
        header = (
            f"> Session sync: source={source} session={_one_line(str(session_id), 200)} "
            f"part={number}/{total}\n\n"
        )
        body = header + chunk
        if len(body.encode("utf-8")) > MAX_PART_BYTES:
            raise SyncError(f"document part {number} of {session_id} exceeds {MAX_PART_BYTES} bytes")
        if source in COMPACT_SOURCES and len(body.encode("utf-8")) > MAX_COMPACT_BYTES:
            raise SyncError(f"compact document of {session_id} exceeds {MAX_COMPACT_BYTES} bytes")
        docs.append({
            "workspace": workspace,
            "collection": COLLECTION,
            "tags": ["session", "session_sync", source] + (["session_context"] if source in COMPACT_SOURCES else []),
            "title": f"{base_title} (part {number}/{total})" if total > 1 else base_title,
            "content": body,
            "source_path": _source_path(source, path, session_id, number),
            "metadata": {
                "source": source,
                "session_id": session_id,
                **({"transcript_id": _transcript_id(path)} if source in _TRANSCRIPT_SOURCES else {}),
                **(
                    {"cwd": _one_line(_project_text(pathlib.Path(session.get("cwd") or "").name), 120),
                     "projection_version": PROJECTION_VERSION}
                    if source in COMPACT_SOURCES else
                    {"transcript_path": str(path), "cwd": session.get("cwd") or ""}
                ),
                **({"user_context": session.get("user_context", "unavailable")} if source == "jev" else {}),
                "created_at": session.get("created_at"),
                "updated_at": session.get("updated_at"),
                "parent_session": (
                    _one_line(_project_text(session["parent_session"]), 200)
                    if source in COMPACT_SOURCES and session.get("parent_session")
                    else session.get("parent_session")
                ),
                "message_count": session.get("message_count", 0),
                "part": number,
                "parts": total,
            },
        })
    return docs


# --------------------------------------------------------------------------
# NanoBrain HTTP client
# --------------------------------------------------------------------------

def _local_base_url(base_url: str) -> str:
    """Validate an origin without resolving arbitrary hostnames or exposing secrets."""
    try:
        if not isinstance(base_url, str) or any(ord(c) <= 32 or ord(c) == 127 for c in base_url):
            raise ValueError
        parsed = urllib.parse.urlsplit(base_url)
        if (
            parsed.scheme not in ("http", "https") or not parsed.hostname
            or parsed.username is not None or parsed.password is not None
            or parsed.path or "?" in base_url or "#" in base_url or "\\" in base_url
            or (parsed.port is not None and not 1 <= parsed.port <= 65535)
            or parsed.netloc.endswith(":")
        ):
            raise ValueError
        if parsed.hostname != "localhost" and not ipaddress.ip_address(parsed.hostname).is_loopback:
            raise ValueError
    except ValueError as exc:
        raise SyncError("base_url must be an http(s) localhost or literal loopback origin without credentials, path, query or fragment") from exc
    return base_url


class _NoRedirects(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        raise urllib.error.HTTPError(req.full_url, code, "redirect refused for local session sync", headers, fp)


class Client:
    def __init__(self, base_url: str, workspace: str, timeout: float = HTTP_TIMEOUT) -> None:
        self.base_url = _local_base_url(base_url)
        self.workspace = workspace
        self.timeout = timeout
        self._opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), _NoRedirects())

    def _request(self, method: str, path: str, body: dict | None = None, ok_missing: bool = False) -> Any:
        data = None if body is None else json.dumps(body, ensure_ascii=False).encode("utf-8")
        req = urllib.request.Request(self.base_url + path, data=data, method=method)
        if data is not None:
            req.add_header("Content-Type", "application/json")
        req.add_header("Accept", "application/json")
        try:
            with self._opener.open(req, timeout=self.timeout) as resp:
                raw = resp.read()
        except urllib.error.HTTPError as exc:
            if exc.code == 404 and ok_missing:
                return None
            detail = exc.read(500).decode("utf-8", "replace")
            raise SyncError(f"{method} {path} -> HTTP {exc.code}: {detail}") from exc
        except (urllib.error.URLError, OSError, TimeoutError) as exc:
            raise SyncError(f"{method} {path} failed: {exc}") from exc
        if not raw.strip():
            return {}
        try:
            return json.loads(raw)
        except ValueError as exc:
            raise SyncError(f"{method} {path} returned non-JSON body") from exc

    def verify_workspace(self) -> None:
        resp = self._request("GET", "/api/v1/workspaces")
        items = resp.get("workspaces", []) if isinstance(resp, dict) else resp
        if not any(isinstance(w, dict) and w.get("hash") == self.workspace for w in items or []):
            raise SyncError(f"workspace {self.workspace} is not registered at {self.base_url}")

    def write(self, doc: dict) -> dict:
        resp = self._request("POST", "/api/v1/write", doc)
        if not isinstance(resp, dict) or not resp.get("id"):
            raise SyncError(f"write of {doc['source_path']} returned no document id")
        return resp

    def delete(self, doc_id: str) -> None:
        query = urllib.parse.urlencode({"workspace": self.workspace})
        self._request("DELETE", f"/api/v1/documents/{urllib.parse.quote(doc_id, safe='')}?{query}", ok_missing=True)


# --------------------------------------------------------------------------
# State
# --------------------------------------------------------------------------

def _load_state(path: pathlib.Path) -> dict:
    try:
        raw = path.read_text("utf-8")
    except FileNotFoundError:
        return {"version": STATE_VERSION, "files": {}}
    try:
        state = json.loads(raw)
    except ValueError as exc:
        raise SyncError(f"state file {path} is corrupt: {exc}") from exc
    if not isinstance(state, dict) or not isinstance(state.get("files"), dict):
        raise SyncError(f"state file {path} has an unexpected layout")
    return state


def _write_state(path: pathlib.Path, state: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    tmp = path.with_name(f"{path.name}.{os.getpid()}.tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(state, fh, ensure_ascii=False, separators=(",", ":"))
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except FileNotFoundError:
            pass
        raise


class _Checkpointer:
    def __init__(self, path: pathlib.Path, state: dict, enabled: bool) -> None:
        self.path, self.state, self.enabled = path, state, enabled
        self.dirty = False
        self.last = time.monotonic()

    def touch(self) -> None:
        self.dirty = True
        if time.monotonic() - self.last >= CHECKPOINT_INTERVAL:
            self.flush()

    def flush(self) -> None:
        if self.enabled and self.dirty:
            _write_state(self.path, self.state)
            self.dirty = False
        self.last = time.monotonic()


# --------------------------------------------------------------------------
# Config / discovery
# --------------------------------------------------------------------------

def load_config(path: str | os.PathLike) -> dict:
    cfg_path = pathlib.Path(os.path.expanduser(str(path)))
    try:
        cfg = json.loads(cfg_path.read_text("utf-8"))
    except (OSError, ValueError) as exc:
        raise SyncError(f"cannot read config {cfg_path}: {exc}") from exc
    if not isinstance(cfg, dict):
        raise SyncError("config must be a JSON object")
    for key in ("base_url", "workspace", "state_path"):
        if not isinstance(cfg.get(key), str) or not cfg[key]:
            raise SyncError(f"config.{key} must be a non-empty string")
    sources = cfg.get("sources")
    if not isinstance(sources, list) or not sources:
        raise SyncError("config.sources must be a non-empty list")
    normalized = []
    for item in sources:
        if not isinstance(item, dict) or item.get("type") not in SOURCE_TYPES or not isinstance(item.get("path"), str):
            raise SyncError(f"invalid source entry {item!r}; type must be one of {SOURCE_TYPES}")
        exclude = item.get("exclude", [])
        if not isinstance(exclude, list) or not all(isinstance(p, str) for p in exclude):
            raise SyncError(f"source exclude must be a list of strings: {item!r}")
        use_glob = item.get("glob", False)
        if not isinstance(use_glob, bool):
            raise SyncError("source glob must be a boolean")
        normalized.append({
            "type": item["type"],
            "path": os.path.abspath(os.path.expanduser(item["path"])),
            "exclude": exclude,
            "glob": use_glob,
        })
    return {
        "base_url": _local_base_url(cfg["base_url"]),
        "workspace": cfg["workspace"],
        "state_path": os.path.abspath(os.path.expanduser(cfg["state_path"])),
        "sources": normalized,
    }


def discover(source: dict) -> list[pathlib.Path] | None:
    """Return transcripts under configured roots; a profile glob may match zero roots."""
    pattern = source["path"]
    use_glob = source.get("glob", False)
    roots = [root for root in (glob.glob(pattern) if use_glob else [pattern]) if os.path.isdir(root)]
    if not roots and not use_glob:
        return None
    suffixes = (".md",) if source["type"] == "legacy" else (".jsonl", ".jsonl.zst")
    found = set()
    for root in roots:
        for dirpath, _dirs, files in os.walk(root):
            for name in files:
                if not name.endswith(suffixes):
                    continue
                full = os.path.join(dirpath, name)
                rel = os.path.relpath(full, root).replace(os.sep, "/")
                if any(fnmatch.fnmatch(rel, pat) for pat in source["exclude"]):
                    continue
                found.add(pathlib.Path(full))
    return sorted(found)


# --------------------------------------------------------------------------
# Sync pass
# --------------------------------------------------------------------------

def _owned_elsewhere(state: dict, own_key: str, doc_id: str) -> bool:
    return any(
        key != own_key and any(d.get("id") == doc_id for d in entry.get("documents", {}).values())
        for key, entry in state["files"].items()
    )


def _sync_file(
    client: Client | None, state: dict, key: str, source: str, path: pathlib.Path,
    st: os.stat_result, workspace: str, stats: dict,
) -> dict | None:
    """Sync one changed file. Returns the new state entry (None in dry-run)."""
    session = _parse(source, path, st.st_size)
    stats["malformed_lines"] += session["malformed_lines"]
    docs = make_documents(source, path, session, workspace)
    previous = state["files"].get(key, {})
    if not docs and previous.get("documents") and source in COMPACT_SOURCES and source != "jev":
        # Replace an obsolete raw document before retiring its surplus owned parts,
        # even when every old message is now excluded by the projection policy.
        session["title"] = "Session content excluded by compact projection"
        session["content"] = _provenance_header(session) + "No indexable task or outcome remained after filtering.\n"
        docs = make_documents(source, path, session, workspace)
    if not docs:
        stats["empty"] += 1
    owned = dict(previous.get("documents", {}))
    wanted = set()
    failure: SyncError | None = None
    try:
        for doc in docs:
            sp = doc["source_path"]
            digest = _sha256(doc["content"])
            wanted.add(sp)
            if owned.get(sp, {}).get("hash") == digest:
                stats["unchanged_documents"] += 1
                continue
            if client is not None:
                resp = client.write(doc)
                owned[sp] = {"id": resp["id"], "hash": digest}
            stats["written"] += 1
        for sp in [p for p in owned if p not in wanted]:
            if client is not None:
                doc_id = owned[sp].get("id")
                if doc_id and not _owned_elsewhere(state, key, doc_id):
                    client.delete(doc_id)
                del owned[sp]
            stats["deleted"] += 1
    except SyncError as exc:
        failure = exc
    if client is None:
        return None
    complete = failure is None
    entry = {
        "size": st.st_size if complete else -1,
        "mtime_ns": st.st_mtime_ns if complete else -1,
        "identity_version": identity_version(source),
        "projection_version": projection_version(source) if complete else -1,
        **({"context_signature": session["context_signature"]} if source == "jev" else {}),
        "session_id": session["session_id"],
        "malformed_lines": session["malformed_lines"],
        "documents": owned,
    }
    if failure is not None:
        # Keep partial ownership so the retry skips written parts and can retire stale ones.
        if owned or key in state["files"]:
            state["files"][key] = entry
        raise failure
    state["files"][key] = entry
    return entry


# A Conductor checkpoint belongs to one dispatch lineage, not to a transcript.
_CONDUCTOR_VERSION = 3
_CONDUCTOR_BYTES = 2500
_CONDUCTOR_CHECKPOINT_BYTES = 256 * 1024
_CONDUCTOR_TOO_LARGE = "Ghi chú quá lớn, đọc tệp checkpoint trên máy"
_CONDUCTOR_COMPANIES = ("personal", "pixelforge")
_CONDUCTOR_FENCED = re.compile(
    r"(?ms)^[ \t]*(?:(?:-|>)[ \t]+)*(`{3,}|~{3,})[^\n]*\n"
    r".*?(?:^[ \t]*(?:(?:-|>)[ \t]+)*\1[^\n]*(?:\n|$)|\Z)"
)
# Bound unsuccessful matches to one tag or path token, not the rest of the checkpoint.
_CONDUCTOR_PAYLOAD = re.compile(_PAYLOAD_BLOCK.pattern.replace("[^>]", "[^<>]"), _PAYLOAD_BLOCK.flags)
_CONDUCTOR_TOKEN = re.compile(
    _TOKEN.pattern.replace("|" + _JWT, "")
    # Scan a candidate JWT at most once per first segment, including when preceded by a hyphenated prefix.
    + r"|(?<![A-Za-z0-9_-])(?=[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+\b)"
    + r"(?:[A-Za-z0-9_-]*-)?" + _JWT + r"\b"
)
_CONDUCTOR_PATH_START = r"(?<![^\s<>\"'()\[\]`])"
_CONDUCTOR_PATH_CHARS = r"[^\s<>\"'()\[\]`?#]"
_CONDUCTOR_TRANSCRIPT_PATH = re.compile(
    _CONDUCTOR_PATH_START + r"[^\s<>\"'()\[\]`?#/\\]*[/\\]" + _CONDUCTOR_PATH_CHARS + r"*\.jsonl(?:\.zst)?"
)
_CONDUCTOR_ATTACHMENT = "[tệp đính kèm]"
_CONDUCTOR_MEDIA_EXT = (
    r"\.(?:apng|avif|bmp|gif|heic|heif|ico|jpe?g|png|svg|tiff?|webp|"
    r"avi|m4v|mkv|mov|mp4|mpe?g|ogv|webm|wmv|aac|aiff?|flac|m4a|mp3|ogg|opus|wav|wma)"
)
_CONDUCTOR_MEDIA = re.compile(
    r"(?P<quote>[\"'`])[^\n<>\"'`]+" + _CONDUCTOR_MEDIA_EXT + r"(?P=quote)"
    r"|<[^\n<>\"'`]+" + _CONDUCTOR_MEDIA_EXT + r">"
    r"|" + _CONDUCTOR_PATH_START + _CONDUCTOR_PATH_CHARS + r"+" + _CONDUCTOR_MEDIA_EXT
    + r"(?:[?#][^\s<>\"'()\[\]`]*)?(?![\w/\\-]|\.\w)", re.I
)
_CONDUCTOR_URL_USERINFO = re.compile(r"((?<![\w+.-])[\w+.-]*://)[^/\s<>\"']+@")
_CONDUCTOR_TOKEN_PREFIX = re.compile(
    r"\b(?:glpat-[\w-]+|xox[a-z]-[\w-]+|AIza[\w-]+|hf_[\w-]+|lin_api_[\w-]+"
    r"|sk_live_[\w-]+|SG\.[\w.-]+|npm_[A-Za-z0-9]{36}(?![\w-]))"
)
# Atomic (Python 3.11+): a key always runs to the end of its word, so retrying other splits is only slow.
_CONDUCTOR_SECRET_KEY = (
    r"(?>(?<![\w-])(?:[\w-]*(?:[_-]|(?-i:(?<=[^\W_])(?=[A-Z][a-z]))))?"
    r"(?:token|secret|password|passwd|passphrase|private[ \t]+key|key|credentials?"
    r"|apikey|accesstoken|refreshtoken|clientsecret|privatekey|secretkey"
    r"|mật[ \t]+khẩu|khóa)(?:[_-][\w-]+)?(?![\w-]))"
)
_CONDUCTOR_SECRET_NAME = re.compile(_CONDUCTOR_SECRET_KEY + r"|\bauthorization\b", re.I)
_CONDUCTOR_MARKS = r"(?:\\*[\"'`*])*"  # Markdown emphasis, quotes, or escaped JSON quotes around a label.
# Statuses are not credentials; short numbers are counts only after a token, secret or key label.
_CONDUCTOR_NOT_STATUS = r"(?![\"'`* \t]*(?:ok|không|none|pass)[.\"'`*)}\]|]*(?![^\s,;]))"
_CONDUCTOR_COUNT = re.compile(
    r"[\s\"'`*]*(?![\w-]*(?:passw|passphrase|khẩu|khóa|credential|authorization))(?=[\w-]*(?:token|secret|key))[\w-]++"
    r"[\s:=|,\"'`*\\]*\d{1,6}[.\"'`*)}\]|]*", re.I
)
_CONDUCTOR_LABELED = re.compile(_CREDENTIAL.pattern.replace(r"[:=]\s*", r"[:=][\s*`]*" + _CONDUCTOR_NOT_STATUS))
_CONDUCTOR_NEXT_LINE_BEARER = re.compile(
    r"\bauthorization\b" + _CONDUCTOR_MARKS + r"[ \t]*[:=]?[ \t]*[\"']?bearer[ \t]*\n[\s>]*[^\s,;\"']+", re.I
)
_CONDUCTOR_CREDENTIAL = re.compile(
    r"[\"']?\bauthorization\b(?:" + _CONDUCTOR_MARKS + r"[ \t]*[:=]|[\"']?[ \t])[^\r\n]+"
    r"|(?:[\"']?" + _CONDUCTOR_SECRET_KEY + _CONDUCTOR_MARKS + r"[ \t]*(?:,[ \t]+)?[:=][*`]*[ \t]*"
    r"|(?<=\|)[ \t]*[*`]*" + _CONDUCTOR_SECRET_KEY + r"[*`]*[ \t]*\|[ \t]*(?!\|)"
    r"|(?=--)" + _CONDUCTOR_SECRET_KEY + r"[ \t]+(?!-)"
    r"|\b(?:mật[ \t]+khẩu|khóa)[ \t]+là[ \t]+|\bbearer[ \t]+)" + _CONDUCTOR_NOT_STATUS +
    r"(?:Bearer[ \t]+)?(?:\"(?:[^\"\\\r\n]|\\.)*\"|'[^'\r\n]*'|\\\"[^\r\n]*?(?<!\\)\\\"|[^\s,;]+)", re.I
)
_CONDUCTOR_HEX_PATTERN = r"(?<!\w)(?:[0-9a-f]{64}|[0-9a-f]{40})(?!\w)"
_CONDUCTOR_HEX = re.compile(_CONDUCTOR_HEX_PATTERN, re.I)
_CONDUCTOR_GITHUB = r"(?<![\w+.-])https?://github\.com/[A-Za-z0-9_.-]{1,39}/[A-Za-z0-9_.-]{1,100}/"
_CONDUCTOR_REFS = re.compile(
    _CONDUCTOR_GITHUB + r"(?:commit|tree|blob|pull/[0-9]{1,20}/commits)/(?P<github_sha>" + _CONDUCTOR_HEX_PATTERN + r")(?![-.]\w)"
    r"|(?P<pr>" + _CONDUCTOR_GITHUB + r"pull/[0-9]{1,20}(?!\d))"
    r"|\b(?P<label>commit|head|sha|base|merge|tree|digest|sha256|mã[ \t]+băm)\b"
    r"[ \t]*(?:[:=][ \t]*)?[`\"']?(?P<sha>" + _CONDUCTOR_HEX_PATTERN + r")", re.I
)


def _conductor_rows(root: pathlib.Path, stats: dict, skips: Counter) -> tuple[dict, dict]:
    # Direct execution puts nanobrain/, not the toolkit root, on sys.path.
    if not __package__:
        sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))
    try:
        from conductor_orca.ledger import _dispatch_row_valid, final_outcome
    except ImportError as exc:
        raise SyncError(f"conductor_orca is unavailable; run the script from a toolkit checkout: {exc}") from exc

    launches, results, excluded = {}, {}, set()
    fd = os.open(root / "orca-ledger.jsonl", os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as ledger:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            raise SyncError("Conductor ledger must be a regular file")
        for raw in ledger:
            if not raw.strip():
                continue
            try:
                row = json.loads(raw.decode("utf-8"))
            except (ValueError, RecursionError):
                row = None
            if not isinstance(row, dict):
                stats["malformed_lines"] += 1
                continue

            company, dispatch = row.get("company"), row.get("dispatch")
            opening = row.get("dispatch_event") in ("dispatch", "handoff")
            if company not in _CONDUCTOR_COMPANIES:
                if opening:
                    skips["company_not_allowed" if company else "company_missing"] += 1
                    checkpoint_id = row.get("checkpoint_id")
                    if isinstance(checkpoint_id, str) and _UUID.fullmatch(checkpoint_id):
                        excluded.add(checkpoint_id.lower())
                continue
            if not _dispatch_row_valid(row):
                stats["malformed_lines"] += 1
                continue
            if opening:
                checkpoint_id = row.get("checkpoint_id")
                if not isinstance(checkpoint_id, str) or not _UUID.fullmatch(checkpoint_id):
                    skips["invalid_checkpoint_id"] += 1
                    continue
                launches[checkpoint_id] = row, hashlib.sha256(raw.rstrip(b"\r\n")).hexdigest()
            elif dispatch is not None and final_outcome(row):
                results[company, dispatch] = row, hashlib.sha256(raw.rstrip(b"\r\n")).hexdigest()
    if excluded:
        for checkpoint_id in tuple(launches):
            if checkpoint_id.lower() in excluded:
                del launches[checkpoint_id]
                skips["checkpoint_company_conflict"] += 1
    if stats["malformed_lines"]:
        skips["malformed_line"] += stats["malformed_lines"]
    return launches, results


def _conductor_attachment(match: re.Match) -> str:
    return _CONDUCTOR_ATTACHMENT if _CONDUCTOR_ATTACHMENT in match[0] else ""


def _conductor_omit(match: re.Match) -> str:
    return match[0] if _CONDUCTOR_COUNT.fullmatch(match[0]) else "[credential omitted]"


def _conductor_redact(text: str, redactions: list[bool] | None) -> str:
    before = text
    omitted = "[credential omitted]"

    def values(line: str) -> str:
        # Redact userinfo before the shared URL filter strips ? or # in a password.
        line = _CONDUCTOR_URL_USERINFO.sub(r"\1", line)
        line = _CONDUCTOR_CREDENTIAL.sub(_conductor_omit, line)
        return _CONDUCTOR_TOKEN_PREFIX.sub(omitted, line)

    def hashes(line: str) -> str:
        # A sensitive label vetoes hashes even if another label looks like evidence.
        cleaned = values(line)
        return _CONDUCTOR_HEX.sub(omitted, cleaned) if _CONDUCTOR_SECRET_NAME.search(line) else cleaned

    text = _CONDUCTOR_NEXT_LINE_BEARER.sub(omitted, text)
    text = "\n".join(map(hashes, text.split("\n"))) if _CONDUCTOR_HEX.search(text) else values(text)
    if redactions is not None and text != before:
        redactions.append(True)
    return text


def _conductor_text(text: str, redactions: list[bool]) -> str:
    return _project_text(text, budget=None, redactions=redactions, conductor=True)


def _conductor_refs(note: str) -> Iterator[str]:
    for match in _CONDUCTOR_REFS.finditer(note):
        if pr := match["pr"]:
            yield pr
        elif sha := match["github_sha"]:
            yield f"commit {sha}"
        else:
            yield f"{match['label'].lower()} {match['sha']}"


def _conductor_doc(checkpoint_id: str, launch: dict, result: dict, note: str, workspace: str) -> tuple[dict, bool]:
    redactions: list[bool] = []

    def field(value: Any, limit: int = 96) -> str:
        if not isinstance(value, str) and type(value) is not int:
            return "chưa rõ"
        text = _conductor_text(str(value), redactions)
        return " ".join(text.split()).encode()[:limit].decode("utf-8", "ignore") or "chưa rõ"

    def model(row: dict) -> Any:
        return (row.get("model_actual") if row.get("model_actual") not in (None, "", "unknown") else
                row.get("model_launched") or row.get("model_requested"))

    def flags():
        for row in (launch, result):
            for name in ("flags", "risk_flags"):
                values = row.get(name)
                if isinstance(values, list):
                    yield from (v for v in values if isinstance(v, str))

    item, role = field(launch.get("item"), 32), field(launch.get("role"), 48)
    outcome = result.get("outcome", "unknown")
    title = f"Việc {item} · {role} · {outcome if result else 'chưa rõ'} · {field(launch.get('task'), 200)}"
    header = "\n".join([
        title,
        f"Model: {field(model(result) or model(launch))}",
        f"Giao: {field(result.get('dispatched_at') or launch.get('dispatched_at') or launch.get('ts'), 48)}",
        f"Kết thúc: {field(result.get('completed_at'), 48)}",
        f"Dispatch: {field(launch['dispatch'])}",
        f"Lineage: {field(launch.get('lineage'))}",
        f"Bàn giao từ: {field(launch.get('retry_of'))}",
        f"Bằng chứng kết quả: {field(result.get('result_evidence') or result.get('evidence'), 256)}",
        f"Cờ: {field(', '.join(dict.fromkeys(flags())) or None, 160)}",
    ])
    note = _conductor_text(note, redactions)
    content = header
    if note:
        content += "\n\nLời worker (chưa xác minh):\n"
        budget = min(COMPACT_MESSAGE_BYTES, _CONDUCTOR_BYTES - len(content.encode()))
        body = _excerpt(note, budget)
        if body != note:
            # Keep evidence that falls outside the head/tail excerpt. Extract only after projection.
            refs = dict.fromkeys(_conductor_refs(note))
            if any(ref not in body for ref in refs):
                kept, left = [], budget - 256
                for ref in refs:
                    if (cost := len(ref.encode()) + 1) <= left:
                        kept.append(ref)
                        left -= cost
                evidence = "\n".join(kept)
                if evidence:
                    body = _excerpt(note, budget - len(evidence.encode()) - 2) + "\n\n" + evidence
        content += body
    return {
        "workspace": workspace, "collection": COLLECTION,
        "source_path": f"session://conductor/{checkpoint_id}",
        "title": title,
        "tags": ["session_context", "conductor_run", f"item:{item}", f"company:{launch['company']}",
                 f"outcome:{outcome}", f"role:{role}"],
        "content": content,
    }, bool(redactions)


def _conductor_stat(st: os.stat_result) -> list[int]:
    return [st.st_dev, st.st_ino, st.st_size, st.st_mtime_ns, st.st_ctime_ns]


def _conductor_checkpoint(dir_fd: int, name: str, signature: list[int]) -> bytes:
    # Open relative to the verified directory and never follow even a raced-in symlink.
    fd = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=dir_fd)
    with os.fdopen(fd, "rb", buffering=0) as handle:
        if _conductor_stat(os.fstat(fd)) != signature:
            raise SyncError("checkpoint changed during sync")
        data = handle.read(signature[2])
        if _conductor_stat(os.fstat(fd)) != signature:
            raise SyncError("checkpoint changed during sync")
        return data


def _sync_conductor(config, source, client, checkpoint, stats, errors, remaining):
    root = pathlib.Path(source["path"])
    skips: Counter = Counter()
    sizes = []
    stats.update(documents=0, total_bytes=0, median_bytes=0, secret_filtered_documents=0,
                 checkpoint_truncated=0, skipped_by_reason=skips)
    try:
        launches, results = _conductor_rows(root, stats, skips)
    except FileNotFoundError:
        skips["ledger_missing"] += 1
        return remaining
    stats["discovered"] = len(launches)
    if not launches:
        return remaining

    files = checkpoint.state["files"]
    workspace = config["workspace"]
    with ExitStack() as stack:
        dir_fd, dir_skip = None, None
        try:
            dir_fd = os.open(root / "checkpoints", os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        except FileNotFoundError:
            dir_skip = "checkpoint_missing"
        except NotADirectoryError:
            dir_skip = "checkpoint_unsafe"
        except OSError as exc:
            if exc.errno != errno.ELOOP:
                raise
            dir_skip = "checkpoint_unsafe"
        else:
            stack.callback(os.close, dir_fd)
        for checkpoint_id, (launch, launch_hash) in launches.items():
            result, result_hash = results.get((launch["company"], launch["dispatch"]), ({}, None))
            path = f"session://conductor/{checkpoint_id}"
            key = f"{config['base_url']}|{workspace}|{path}"
            entry = files.get(key, {})
            name = f"{checkpoint_id}.md"
            note_sig, too_large = None, False
            try:
                if dir_skip:
                    skips[dir_skip] += 1
                else:
                    try:
                        st = os.stat(name, dir_fd=dir_fd, follow_symlinks=False)
                    except FileNotFoundError:
                        skips["checkpoint_missing"] += 1
                    else:
                        if stat.S_ISREG(st.st_mode):
                            note_sig = _conductor_stat(st)
                            too_large = st.st_size > _CONDUCTOR_CHECKPOINT_BYTES
                            stats["checkpoint_truncated"] += too_large
                        else:
                            skips["checkpoint_unsafe"] += 1
                signature = [_CONDUCTOR_VERSION, launch_hash, result_hash, note_sig]
                if entry.get("signature") == signature:
                    stats["skipped"] += 1
                else:
                    if remaining is not None and remaining <= 0:
                        stats["deferred"] += 1
                        skips["limit"] += 1
                        continue
                    if remaining is not None:
                        remaining -= 1
                    stats["changed"] += 1
                    read = note_sig is not None and not too_large
                    note = _conductor_checkpoint(dir_fd, name, note_sig) if read else b""
                    note_hash = hashlib.sha256(note).hexdigest() if read else too_large
                    inputs = [*signature[:3], note_hash]
                    doc, filtered = _conductor_doc(checkpoint_id, launch, result, note.decode("utf-8", "replace"), workspace)
                    if too_large:
                        doc["content"] += "\n\n" + _CONDUCTOR_TOO_LARGE
                    owned = entry.get("documents", {})
                    if entry.get("inputs") != inputs:
                        if client is not None:
                            resp = client.write(doc)
                            owned = {path: {"id": resp["id"], "hash": _sha256(doc["content"])}}
                        stats["written"] += 1
                    else:
                        stats["unchanged_documents"] += 1
                    entry = {"signature": signature, "inputs": inputs, "documents": owned,
                             "bytes": len(doc["content"].encode()), "secret_filtered": filtered}
                    if client is not None:
                        files[key] = entry
                        checkpoint.touch()
                sizes.append(entry["bytes"])
                stats["secret_filtered_documents"] += entry["secret_filtered"]
            except (SyncError, OSError, ValueError) as exc:
                stats["errors"] += 1
                errors.append({"source": "conductor", "path": path, "error": str(exc)})
    stats.update(documents=len(sizes), total_bytes=sum(sizes),
                 median_bytes=statistics.median(sizes) if sizes else 0)
    return remaining


def _new_stats(source: dict) -> dict:
    stats: dict[str, Any] = {"type": source["type"], "path": source["path"]}
    stats.update({name: 0 for name in _COUNTERS})
    return stats


def run_sync(config: dict, dry_run: bool = False, limit: int = 0, client: Client | None = None) -> dict:
    """Run one incremental pass and return the JSON-serializable report."""
    state_path = pathlib.Path(config["state_path"])
    errors: list[dict] = []
    report: dict[str, Any] = {"dry_run": dry_run, "sources": [], "totals": {}, "errors": errors}
    lock_fh = None
    try:
        _local_base_url(config["base_url"])
        if not dry_run:
            state_path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
            lock_fh = open(state_path.with_name(state_path.name + ".lock"), "a")
            try:
                fcntl.flock(lock_fh, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                report["locked"] = True
                report["totals"] = {name: 0 for name in _COUNTERS}
                return report
        state = _load_state(state_path)
        if not dry_run:
            if client is None:
                client = Client(config["base_url"], config["workspace"])
            client.verify_workspace()
        live_client = None if dry_run else client
        checkpoint = _Checkpointer(state_path, state, not dry_run)
        remaining = limit if limit > 0 else None
        try:
            for source in config["sources"]:
                stats = _new_stats(source)
                report["sources"].append(stats)
                if source["type"] == "conductor":
                    try:
                        remaining = _sync_conductor(config, source, live_client, checkpoint, stats, errors, remaining)
                    except (SyncError, OSError) as exc:
                        stats["errors"] += 1
                        errors.append({"source": "conductor", "path": source["path"], "error": str(exc)})
                    continue
                paths = discover(source)
                if paths is None:
                    stats["missing_root"] = True
                    continue
                stats["discovered"] = len(paths)
                for path in paths:
                    key = f"{config['base_url']}|{config['workspace']}|{source['type']}|{path}"
                    try:
                        st = path.stat()
                    except OSError:
                        stats["unavailable"] += 1
                        continue
                    entry = state["files"].get(key)
                    if (
                        entry
                        and entry.get("identity_version", 1) == identity_version(source["type"])
                        and entry.get("projection_version", 0) == projection_version(source["type"])
                        and entry.get("size") == st.st_size
                        and entry.get("mtime_ns") == st.st_mtime_ns
                        and (source["type"] != "jev" or entry.get("context_signature")
                             == hashlib.sha256(_jev_state_bytes(path)).hexdigest())
                    ):
                        stats["skipped"] += 1
                        continue
                    if remaining is not None and remaining <= 0:
                        stats["deferred"] += 1
                        continue
                    if remaining is not None:
                        remaining -= 1
                    stats["changed"] += 1
                    try:
                        _sync_file(live_client, state, key, source["type"], path, st, config["workspace"], stats)
                    except (SyncError, OSError, ValueError) as exc:
                        stats["errors"] += 1
                        errors.append({"source": source["type"], "path": str(path), "error": str(exc)})
                    checkpoint.touch()
        finally:
            checkpoint.flush()
    except (SyncError, OSError) as exc:
        errors.append({"source": None, "path": None, "error": str(exc)})
    finally:
        if lock_fh is not None:
            lock_fh.close()
    totals = {name: sum(s[name] for s in report["sources"]) for name in _COUNTERS}
    totals["errors"] = len(errors)
    report["totals"] = totals
    return report


# --------------------------------------------------------------------------
# CLI
# --------------------------------------------------------------------------

def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Sync local agent sessions into NanoBrain (one pass).")
    parser.add_argument("--config", required=True, help="path to session-sync.json")
    parser.add_argument("--dry-run", action="store_true", help="parse and report only; no HTTP writes or state changes")
    parser.add_argument("--limit", type=int, default=0, help="max changed source files or Conductor records (0 = unlimited)")
    parser.add_argument("--only", choices=SOURCE_TYPES, help="include only this source type")
    args = parser.parse_args(argv)
    if args.limit < 0:
        parser.error("--limit must be >= 0")
    try:
        config = load_config(args.config)
    except SyncError as exc:
        print(json.dumps({"errors": [{"source": None, "path": None, "error": str(exc)}]}), file=sys.stderr)
        return 2

    def _terminate(signum: int, _frame: Any) -> None:
        raise SystemExit(128 + signum)

    if args.only:
        config["sources"] = [source for source in config["sources"] if source["type"] == args.only]
    signal.signal(signal.SIGTERM, _terminate)
    report = run_sync(config, dry_run=args.dry_run, limit=args.limit)
    json.dump(report, sys.stdout, ensure_ascii=False, indent=2)
    sys.stdout.write("\n")
    return 1 if report["errors"] else 0


if __name__ == "__main__":
    sys.exit(main())
