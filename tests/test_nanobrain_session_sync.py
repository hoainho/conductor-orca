"""Regression tests for tools/nanobrain_session_sync.py.

Parser and document tests use the public parse_session/make_documents APIs on
tempfile fixtures. Integration tests run the CLI in a subprocess against an
isolated loopback HTTP service that models NanoBrain's write/get/delete
semantics (upsert on workspace + source_path, 307200-byte content cap).
Nothing here touches a production NanoBrain, its database, or real sessions.
"""

from __future__ import annotations

import hashlib
import json
import os
import pathlib
import shutil
import subprocess
import sys
import tempfile
import threading
import unittest
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from unittest import mock
from urllib.parse import parse_qs, urlparse

from nanobrain import session_sync as SYNC

SCRIPT = pathlib.Path(SYNC.__file__).resolve()
WS = "a" * 64
OTHER_WS = "b" * 64
PART_LIMIT = 240_000
SERVER_LIMIT = 307_200


def _zstd_binary() -> str | None:
    return shutil.which("zstd") or (
        "/opt/homebrew/bin/zstd" if os.access("/opt/homebrew/bin/zstd", os.X_OK) else None
    )


# --------------------------------------------------------------------------
# Transcript fixture builders
# --------------------------------------------------------------------------

def source_path(source: str, session_id: str, path: pathlib.Path, part: int = 1) -> str:
    """Expected stable identity; copied OMP/Pi/Jev header IDs need per-transcript IDs."""
    if source in ("omp", "pi", "jev"):
        transcript = hashlib.sha256(str(path.resolve()).encode()).hexdigest()[:16]
        return f"session://{source}/{session_id}/transcript/{transcript}/part/{part:06d}"
    return f"session://{source}/{session_id}/part/{part:06d}"


def write_jsonl(path: pathlib.Path, records: list[dict], tail: str = "") -> pathlib.Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    body = "".join(json.dumps(r, ensure_ascii=False) + "\n" for r in records) + tail
    path.write_bytes(body.encode("utf-8"))
    return path


def ts(minute: int, day: int = 1) -> str:
    return f"2026-03-{day:02d}T10:{minute:02d}:00.000Z"


def omp_records(sid, msgs, parent=None, title=None, cwd="/work/proj", minute0=0):
    header = {"type": "session", "version": 3, "id": sid, "timestamp": ts(minute0), "cwd": cwd}
    if parent:
        header["parentSession"] = parent
    if title:
        header["title"] = title
    records = [header]
    for i, (role, content) in enumerate(msgs, start=1):
        records.append(
            {
                "type": "message",
                "id": f"m{i}",
                "timestamp": ts(minute0 + i),
                "message": {"role": role, "content": content},
            }
        )
    return records


JEV_SESSION = "06ec18d5-8c4a-44aa-b4bc-129d663a18b9"
JEV_RUN = "20261120-121500-a1b2c3"


def jev_end(text="Worker finished; tests were not run.", stop="stop", **extra):
    return {
        "type": "message_end",
        "message": {
            "role": "assistant", "provider": "openai-codex", "model": "gpt-6-luna",
            "stopReason": stop,
            "content": [{"type": "thinking", "thinking": "JEV_REASONING_SECRET"},
                        {"type": "text", "text": text}],
            **extra,
        },
    }


def jev_records(final="Worker finished; tests were not run."):
    user = {"role": "user", "content": [{"type": "text", "text": "JEV_WORKER_PROMPT_SECRET " * 4000}]}
    tool = {"role": "toolResult", "content": [{"type": "text", "text": "JEV_TOOL_RESULT_SECRET"}]}
    return [
        {"type": "session", "id": JEV_SESSION, "cwd": "/private/JEV_CWD_SECRET",
         "title": "JEV_TITLE_SECRET", "parentSession": "JEV_UNTRUSTED_PARENT_SECRET"},
        {"type": "message_start", "message": user},
        {"type": "message_end", "message": user},
        {"type": "message_end", "message": {"role": "system", "content": "JEV_SYSTEM_SECRET"}},
        {"type": "message_start", "message": jev_end("JEV_PARTIAL_START_SECRET")["message"]},
        {"type": "message_update", "assistantMessageEvent": {
            "type": "text_delta", "delta": "JEV_DELTA_SECRET",
            "partial": jev_end("JEV_PARTIAL_UPDATE_SECRET")["message"],
        }},
        jev_end("JEV_INTERMEDIATE_TOOL_PROSE_SECRET", "toolUse", content=[
            {"type": "text", "text": "JEV_INTERMEDIATE_TOOL_PROSE_SECRET"},
            {"type": "toolCall", "name": "bash", "arguments": {"command": "JEV_TOOL_ARGUMENT_SECRET"}},
        ]),
        {"type": "tool_execution_end", "result": "JEV_TOOL_EVENT_SECRET"},
        {"type": "message_start", "message": tool},
        {"type": "message_end", "message": tool},
        {"type": "message_start", "message": jev_end(final)["message"]},
        jev_end(final),
    ]


def write_jev_state(path, intent="Fix the sign-in bug without changing the public API.", **changes):
    run = path.parent.parent
    state = {
        "version": 1, "id": run.name, "repo": str(run.parent.parent.parent),
        "intent": intent, "stage": "failed",
        "failure": "JEV_PARENT_FAILURE_SECRET",
        "tasks": [{"description": "JEV_TASK_PROMPT_SECRET", "lastFailure": "JEV_TASK_ERROR_SECRET"}],
        **changes,
    }
    state_path = run / "state.json"
    state_path.write_text(json.dumps(state), encoding="utf-8")
    return state_path


def codex_records(sid, msgs, cwd="/work/codex", id_key="id"):
    records = [
        {
            "timestamp": ts(0),
            "type": "session_meta",
            "payload": {id_key: sid, "cwd": cwd, "timestamp": ts(0)},
        }
    ]
    for i, (role, text) in enumerate(msgs, start=1):
        kind = "input_text" if role == "user" else "output_text"
        records.append(
            {
                "timestamp": ts(i),
                "type": "response_item",
                "payload": {"type": "message", "role": role, "content": [{"type": kind, "text": text}]},
            }
        )
    return records


def claude_records(sid, cwd="/work/claude"):
    def rec(kind, content, **extra):
        return {
            "type": kind,
            "sessionId": sid,
            "cwd": cwd,
            "timestamp": ts(extra.pop("minute", 1)),
            "message": {"role": kind, "content": content},
            **extra,
        }

    return [
        rec("user", "CLAUDE_USER_ONE", minute=1),
        rec(
            "assistant",
            [
                {"type": "thinking", "thinking": "CLAUDE_THINKING_SECRET"},
                {"type": "text", "text": "CLAUDE_ASSISTANT_ONE"},
                {"type": "tool_use", "id": "t1", "name": "Bash", "input": {"cmd": "CLAUDE_TOOLUSE_SECRET"}},
            ],
            minute=2,
        ),
        rec(
            "user",
            [{"type": "tool_result", "tool_use_id": "t1", "content": "CLAUDE_TOOLRESULT_SECRET"}],
            minute=3,
        ),
        rec(
            "user",
            [
                {"type": "text", "text": "CLAUDE_USER_TWO"},
                {"type": "image", "source": {"type": "base64", "data": "CLAUDE_IMAGE_SECRET"}},
            ],
            minute=4,
        ),
        rec("assistant", "CLAUDE_IMPORTED_SECRET", minute=5, ompImported=True),
        {"type": "summary", "summary": "CLAUDE_SUMMARY_SECRET", "leafUuid": "x"},
    ]


def legacy_markdown(sid="ses_legacy_1", title="Legacy export title") -> str:
    return (
        "---\n"
        f"session: {sid}\n"
        "agent: explore\n"
        'date: "2026-03-17"\n'
        f'title: "{title}"\n'
        "project: /Users/someone/projects/legacy\n"
        "projectHash: a3657455204f\n"
        "---\n\n"
        "## User\n\nLEGACY_USER_TEXT find the purchase modal\n\n"
        "![shot](data:image/png;base64,LEGACYBASE64SECRETAAAAAAAAAAAAAAAAAAAAAAAAAAAA)\n\n"
        "data:image/jpeg;base64,LEGACYRAWBASE64SECRETBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBB\n\n"
        "## Assistant\n\nLEGACY_ASSISTANT_TEXT found it in Header.tsx\n"
    )


OMP_EXCLUDED = ("TOOLRESULT_SECRET", "THINKING_SECRET", "TOOLCALL_SECRET", "IMAGE_DATA_SECRET", "SYSTEM_SECRET", "DEVELOPER_SECRET")


def omp_mixed_messages():
    return [
        ("system", "SYSTEM_SECRET prompt"),
        ("developer", "DEVELOPER_SECRET prompt"),
        ("user", "OMP_USER_ONE how do I fix the build"),
        (
            "assistant",
            [
                {"type": "thinking", "thinking": "THINKING_SECRET"},
                {"type": "text", "text": "OMP_ASSISTANT_ONE run the formatter"},
                {"type": "toolCall", "id": "c1", "name": "bash", "arguments": {"command": "TOOLCALL_SECRET"}},
            ],
        ),
        ("toolResult", [{"type": "text", "text": "TOOLRESULT_SECRET"}]),
        (
            "user",
            [
                {"type": "text", "text": "OMP_USER_TWO thanks"},
                {"type": "image", "data": "IMAGE_DATA_SECRET", "mimeType": "image/png"},
            ],
        ),
    ]


# --------------------------------------------------------------------------
# Parser tests
# --------------------------------------------------------------------------


class TempDirCase(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.tmp = pathlib.Path(self._tmp.name).resolve()


class ParseSessionTests(TempDirCase):
    def assert_clean(self, content: str, secrets=OMP_EXCLUDED):
        for secret in secrets:
            self.assertNotIn(secret, content)

    def check_omp_like(self, source: str):
        path = write_jsonl(
            self.tmp / f"{source}.jsonl",
            omp_records("sid-main-1", omp_mixed_messages(), parent="sid-parent-0", title="Build fix chat"),
        )
        session = SYNC.parse_session(source, path)
        self.assertEqual(session["session_id"], "sid-main-1")
        self.assertEqual(session["cwd"], "/work/proj")
        self.assertEqual(session["title"], "Build fix chat")
        self.assertEqual(session["parent_session"], "sid-parent-0")
        self.assertIn("2026-03-01", session["created_at"])
        self.assertTrue(session["updated_at"])
        self.assertEqual(session["message_count"], 3)
        content = session["content"]
        self.assertIn("sid-main-1", content)
        self.assertLess(content.index("OMP_USER_ONE"), content.index("OMP_ASSISTANT_ONE"))
        self.assertLess(content.index("OMP_ASSISTANT_ONE"), content.index("OMP_USER_TWO"))
        self.assert_clean(content)

    def test_omp_extracts_only_human_text_and_metadata(self):
        self.check_omp_like("omp")

    def test_pi_uses_same_transcript_shape(self):
        self.check_omp_like("pi")

    def test_title_record_is_used_when_header_has_no_title(self):
        records = omp_records("sid-t", [("user", "hello title")])
        records.insert(1, {"type": "title", "title": "Late title"})
        path = write_jsonl(self.tmp / "t.jsonl", records)
        session = SYNC.parse_session("omp", path)
        self.assertEqual(session["title"], "Late title")
        self.assertIsNone(session["parent_session"] or None)

    def test_no_messages_means_empty_content(self):
        records = omp_records("sid-empty", [("toolResult", "TOOLRESULT_SECRET"), ("system", "SYSTEM_SECRET")])
        path = write_jsonl(self.tmp / "e.jsonl", records)
        session = SYNC.parse_session("omp", path)
        self.assertEqual(session["content"], "")
        self.assertEqual(session["message_count"], 0)
        self.assertEqual(SYNC.make_documents("omp", path, session, WS), [])

    def test_unterminated_tail_is_ignored_but_completed_garbage_is_counted(self):
        path = write_jsonl(
            self.tmp / "tail.jsonl",
            omp_records("sid-tail", [("user", "TAIL_BEFORE")]),
            tail='{"type":"message","message":{"role":"assistant","content":"TAIL_UNFINISHED',
        )
        session = SYNC.parse_session("omp", path)
        self.assertIn("TAIL_BEFORE", session["content"])
        self.assertNotIn("TAIL_UNFINISHED", session["content"])
        self.assertEqual(session.get("malformed_lines", 0), 0)

        broken = write_jsonl(
            self.tmp / "broken.jsonl",
            omp_records("sid-broken", [("user", "BROKEN_BEFORE")]),
            tail='{"type":"message", this is not json\n'
            + json.dumps(
                {"type": "message", "timestamp": ts(9), "message": {"role": "assistant", "content": "BROKEN_AFTER"}}
            )
            + "\n",
        )
        session = SYNC.parse_session("omp", broken)
        self.assertEqual(session["malformed_lines"], 1)
        self.assertIn("BROKEN_BEFORE", session["content"])
        self.assertIn("BROKEN_AFTER", session["content"])

    def test_claude_drops_tools_images_thinking_and_omp_imports(self):
        path = write_jsonl(self.tmp / "c.jsonl", claude_records("claude-sid-1"))
        session = SYNC.parse_session("claude", path)
        self.assertEqual(session["session_id"], "claude-sid-1")
        self.assertEqual(session["cwd"], "/work/claude")
        self.assertEqual(session["message_count"], 3)
        content = session["content"]
        for text in ("CLAUDE_USER_ONE", "CLAUDE_ASSISTANT_ONE", "CLAUDE_USER_TWO"):
            self.assertIn(text, content)
        for secret in (
            "CLAUDE_THINKING_SECRET",
            "CLAUDE_TOOLUSE_SECRET",
            "CLAUDE_TOOLRESULT_SECRET",
            "CLAUDE_IMAGE_SECRET",
            "CLAUDE_IMPORTED_SECRET",
            "CLAUDE_SUMMARY_SECRET",
        ):
            self.assertNotIn(secret, content)

    def codex_fixture(self, id_key="id"):
        records = codex_records("codex-sid-1", [("user", "CODEX_USER_ONE"), ("assistant", "CODEX_ASSISTANT_ONE")], id_key=id_key)
        records += [
            {"type": "response_item", "payload": {"type": "message", "role": "developer", "content": [{"type": "input_text", "text": "CODEX_DEVELOPER_SECRET"}]}},
            {"type": "response_item", "payload": {"type": "message", "role": "assistant", "channel": "analysis", "content": [{"type": "output_text", "text": "CODEX_ANALYSIS_SECRET"}]}},
            {"type": "response_item", "payload": {"type": "reasoning", "summary": [{"type": "summary_text", "text": "CODEX_REASONING_SECRET"}]}},
            {"type": "response_item", "payload": {"type": "function_call", "name": "shell", "arguments": "CODEX_CALL_SECRET"}},
            {"type": "response_item", "payload": {"type": "function_call_output", "output": "CODEX_OUTPUT_SECRET"}},
            {"type": "event_msg", "payload": {"type": "user_message", "message": "CODEX_USER_ONE"}},
            {"type": "event_msg", "payload": {"type": "agent_message", "message": "CODEX_ASSISTANT_ONE"}},
        ]
        records += codex_records("ignored", [("user", "CODEX_USER_TWO")])[1:]
        return records

    def assert_codex(self, session):
        self.assertEqual(session["session_id"], "codex-sid-1")
        self.assertEqual(session["cwd"], "/work/codex")
        self.assertEqual(session["message_count"], 3)
        content = session["content"]
        for text in ("CODEX_USER_ONE", "CODEX_ASSISTANT_ONE", "CODEX_USER_TWO"):
            self.assertIn(text, content)
        for secret in (
            "CODEX_DEVELOPER_SECRET",
            "CODEX_ANALYSIS_SECRET",
            "CODEX_REASONING_SECRET",
            "CODEX_CALL_SECRET",
            "CODEX_OUTPUT_SECRET",
        ):
            self.assertNotIn(secret, content)

    def test_codex_keeps_response_messages_once(self):
        path = write_jsonl(self.tmp / "rollout.jsonl", self.codex_fixture())
        self.assert_codex(SYNC.parse_session("codex", path))

    def test_codex_accepts_session_id_key(self):
        path = write_jsonl(self.tmp / "rollout2.jsonl", self.codex_fixture(id_key="session_id"))
        self.assert_codex(SYNC.parse_session("codex", path))

    @unittest.skipUnless(_zstd_binary(), "zstd binary unavailable")
    def test_codex_zst_matches_plain_and_leaves_source_untouched(self):
        plain = write_jsonl(self.tmp / "rollout3.jsonl", self.codex_fixture())
        compressed = self.tmp / "rollout3.jsonl.zst"
        subprocess.run([_zstd_binary(), "-q", "-f", str(plain), "-o", str(compressed)], check=True)
        before = compressed.read_bytes()
        session = SYNC.parse_session("codex", compressed)
        self.assert_codex(session)
        self.assertEqual(compressed.read_bytes(), before)
        self.assertEqual(sorted(p.name for p in self.tmp.iterdir()), ["rollout3.jsonl", "rollout3.jsonl.zst"])

    def test_legacy_markdown_keeps_text_and_suppresses_base64_images(self):
        path = self.tmp / "2026-03-17-legacy.md"
        path.write_text(legacy_markdown(), encoding="utf-8")
        session = SYNC.parse_session("legacy", path)
        self.assertEqual(session["session_id"], "ses_legacy_1")
        self.assertEqual(session["title"], "Legacy export title")
        content = session["content"]
        self.assertIn("LEGACY_USER_TEXT", content)
        self.assertIn("LEGACY_ASSISTANT_TEXT", content)
        self.assertNotIn("LEGACYBASE64SECRET", content)
        self.assertNotIn("LEGACYRAWBASE64SECRET", content)

    def test_missing_header_id_falls_back_to_path_hash(self):
        path = write_jsonl(
            self.tmp / "noid.jsonl",
            [{"type": "message", "timestamp": ts(1), "message": {"role": "user", "content": "NOID_TEXT"}}],
        )
        session = SYNC.parse_session("omp", path)
        self.assertEqual(session["session_id"], hashlib.sha256(str(path.resolve()).encode()).hexdigest())
        self.assertIn("NOID_TEXT", session["content"])

    def test_parsing_never_mutates_the_source(self):
        path = write_jsonl(self.tmp / "ro.jsonl", omp_records("ro", [("user", "RO_TEXT")]))
        before, mtime = path.read_bytes(), path.stat().st_mtime_ns
        SYNC.parse_session("omp", path)
        self.assertEqual((path.read_bytes(), path.stat().st_mtime_ns), (before, mtime))


# --------------------------------------------------------------------------
# make_documents tests
# --------------------------------------------------------------------------


def compact_records(source, sid, messages):
    if source == "omp":
        return omp_records(sid, messages)
    if source == "codex":
        records = codex_records(sid, messages)
        for record in records[1:]:
            if record["payload"]["role"] == "assistant":
                record["payload"]["channel"] = "final"
        return records
    return [
        {
            "type": role, "sessionId": sid, "cwd": "/work/proj", "timestamp": ts(i),
            "message": {"role": role, "content": content},
        }
        for i, (role, content) in enumerate(messages, 1)
    ]


class CompactProjectionTests(TempDirCase):
    def test_three_live_formats_bound_utf8_and_cover_initial_and_recent_context(self):
        filler = "Giữ nguyên tiếng Việt và ràng buộc, không đổi API. " * 140
        messages = [
            ("user", f"TASK_INITIAL {filler} INITIAL_CONSTRAINT"),
            ("assistant", f"INITIAL_RECAP {filler} INITIAL_RECAP_END"),
        ]
        for i in range(1, 13):
            messages += [
                ("user", f"USER_{i} {filler} USER_END_{i}"),
                ("assistant", f"OUTCOME_{i} {filler} OUTCOME_END_{i}"),
            ]
        for source in ("omp", "claude", "codex"):
            with self.subTest(source=source):
                path = write_jsonl(self.tmp / source / "session.jsonl", compact_records(source, source, messages))
                before = (path.read_bytes(), path.stat().st_mtime_ns)
                session = SYNC.parse_session(source, path)
                docs = SYNC.make_documents(source, path, session, WS)
                self.assertEqual(len(docs), 1)
                doc = docs[0]
                self.assertEqual(doc["tags"], ["session", "session_sync", source, "session_context"])
                self.assertLessEqual(len(doc["content"].encode("utf-8")), 12 * 1024)
                for text in (
                    "TASK_INITIAL", "INITIAL_CONSTRAINT", "INITIAL_RECAP", "INITIAL_RECAP_END",
                    "USER_12", "USER_END_12", "OUTCOME_12", "OUTCOME_END_12", "tiếng Việt",
                    "initial and recent excerpts", "[… excerpt …]",
                ):
                    self.assertIn(text, doc["content"])
                self.assertNotIn("USER_5", doc["content"])
                self.assertNotIn("OUTCOME_5", doc["content"])
                self.assertNotIn("\ufffd", doc["content"])
                self.assertNotIn(str(path), json.dumps(doc))
                self.assertNotIn("transcript_path", doc["metadata"])
                self.assertNotIn("/work/", json.dumps(doc))
                self.assertEqual(doc["source_path"], source_path(source, source, path))
                self.assertEqual(doc["metadata"]["projection_version"], SYNC.PROJECTION_VERSION)
                self.assertEqual(docs, SYNC.make_documents(source, path, SYNC.parse_session(source, path), WS))
                self.assertEqual(before, (path.read_bytes(), path.stat().st_mtime_ns))

    def test_three_live_formats_reject_payloads_without_erasing_human_prose(self):
        payload = (
            "<system-reminder>BOOTSTRAP_SECRET</system-reminder>\n"
            "Sửa lỗi đăng nhập, giữ nguyên API.\n"
            "```python\nFENCED_SECRET = 42\n```\n"
            "~~~text\nTILDE_SECRET\n~~~\n"
            "<attachment filename='PRIVATE_SHOT.png'>ATTACHMENT_SECRET</attachment>\n"
            "<attachment filename='SELF_CLOSE_SECRET.png' />\n"
            "<file path='/private/raw.txt'>FILE_BODY_SECRET</file>\n"
            "<file-content>HYPHEN_FILE_SECRET</file-content>\n"
            "<image>IMAGE_BODY_SECRET</image>\n"
            "![PRIVATE_ALT](https://example.test/PRIVATE_IMAGE.png)\n"
            "Attachment: /private/ATTACHMENT_METADATA.png\n"
            "MimeType: PRIVATE_MIME\n"
            "-----BEGIN PRIVATE KEY-----\nPEM_SECRET\n-----END PRIVATE KEY-----\n"
            "api_key=PRIVATE_CREDENTIAL\n"
            "token=PRIVATE_SHORT_TOKEN\n"
            "sk-proj-" + "x" * 40 + "\n"
            "ghp_" + "y" * 40 + "\n"
            "eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiIxIn0.PRIVATE_SIGNATURE\n"
            "data:image/png;base64,PRIVATE_BASE64_PAYLOAD\n"
            + "OPAQUE_PRIVATE_" * 100 + "\n"
            "See /private/sessions/PRIVATE_TRANSCRIPT.jsonl.zst\n"
            "Không sửa cấu hình production."
        )
        messages = [
            ("user", "# AGENTS.md instructions for /private\nAGENT_WRAPPER_SECRET"),
            ("user", "You are Codex, a coding agent. PROMPT_WRAPPER_SECRET"),
            ("user", payload),
            ("assistant", "Đã sửa lỗi; chưa chạy kiểm thử.\n```text\nOUTCOME_CODE_SECRET\n```"),
        ]
        forbidden = (
            "BOOTSTRAP_SECRET", "FENCED_SECRET", "TILDE_SECRET", "ATTACHMENT_SECRET",
            "SELF_CLOSE_SECRET", "PRIVATE_SHORT_TOKEN",
            "FILE_BODY_SECRET", "HYPHEN_FILE_SECRET", "IMAGE_BODY_SECRET", "PRIVATE_ALT",
            "PRIVATE_IMAGE", "ATTACHMENT_METADATA", "PRIVATE_MIME", "PEM_SECRET",
            "PRIVATE_CREDENTIAL", "x" * 40, "y" * 40, "PRIVATE_SIGNATURE",
            "PRIVATE_BASE64_PAYLOAD", "OPAQUE_PRIVATE_", "PRIVATE_TRANSCRIPT",
            "AGENT_WRAPPER_SECRET", "PROMPT_WRAPPER_SECRET", "OUTCOME_CODE_SECRET",
        )
        for source in ("omp", "claude", "codex"):
            with self.subTest(source=source):
                path = write_jsonl(self.tmp / source / "reject.jsonl", compact_records(source, "reject", messages))
                session = SYNC.parse_session(source, path)
                serialized = json.dumps(SYNC.make_documents(source, path, session, WS), ensure_ascii=False)
                self.assertIn("Sửa lỗi đăng nhập", serialized)
                self.assertIn("Không sửa cấu hình production", serialized)
                self.assertIn("Đã sửa lỗi; chưa chạy kiểm thử", serialized)
                for secret in forbidden:
                    self.assertNotIn(secret, serialized)

    def test_codex_explicit_commentary_cannot_replace_final_or_latest_user(self):
        records = compact_records("codex", "channels", [
            ("user", "INITIAL_TASK"), ("assistant", "FINAL_OUTCOME"), ("user", "LATEST_USER_CONTEXT"),
        ])
        for key in ("channel", "phase"):
            item = codex_records("ignored", [("assistant", f"COMMENTARY_SECRET_{key}")])[1]
            item["payload"][key] = "commentary"
            records.append(item)
        path = write_jsonl(self.tmp / "channels.jsonl", records)
        content = SYNC.parse_session("codex", path)["content"]
        for text in ("INITIAL_TASK", "FINAL_OUTCOME", "LATEST_USER_CONTEXT"):
            self.assertIn(text, content)
        self.assertNotIn("COMMENTARY_SECRET", content)

    def test_synthetic_or_code_only_sessions_create_no_new_document(self):
        for source in ("omp", "claude", "codex"):
            with self.subTest(source=source):
                path = write_jsonl(self.tmp / source / "empty.jsonl", compact_records(source, "empty", [
                    ("user", "<environment_context>WRAPPER_SECRET</environment_context>"),
                    ("assistant", "```text\nUNTERMINATED_CODE_SECRET"),
                ]))
                self.assertEqual(SYNC.make_documents(source, path, SYNC.parse_session(source, path), WS), [])

    def test_url_and_quoted_credential_redaction_preserves_source_identity(self):
        prose = (
            "Giữ nguyên API.\n"
            "https://example.test/callback?custom=QUERY_SECRET#FRAGMENT_SECRET\n"
            "https://example.test/result#BARE_FRAGMENT_SECRET\n"
            "/relative/callback?opaque=RELATIVE_QUERY_SECRET#RELATIVE_FRAGMENT_SECRET\n"
            "Authorization Bearer BARE_BEARER_SECRET\n"
            '{"api_key": "JSON_API_SECRET", "access_token": "JSON_ACCESS_SECRET"}\n'
            "'password': 'YAML_PASSWORD_SECRET'\n"
            '"client-secret": "YAML_CLIENT_SECRET"\n'
            "Không gửi thông tin bí mật."
        )
        for source in ("omp", "claude", "codex"):
            with self.subTest(source=source):
                path = write_jsonl(self.tmp / source / "credentials.jsonl", compact_records(source, "identity-unchanged", [
                    ("user", prose), ("assistant", "Kết quả vẫn hữu ích."),
                ]))
                doc = SYNC.make_documents(source, path, SYNC.parse_session(source, path), WS)[0]
                self.assertEqual(doc["source_path"], source_path(source, "identity-unchanged", path))
                for secret in (
                    "QUERY_SECRET", "FRAGMENT_SECRET", "BARE_FRAGMENT_SECRET", "RELATIVE_QUERY_SECRET",
                    "RELATIVE_FRAGMENT_SECRET", "BARE_BEARER_SECRET", "JSON_API_SECRET", "JSON_ACCESS_SECRET",
                    "YAML_PASSWORD_SECRET", "YAML_CLIENT_SECRET",
                ):
                    self.assertNotIn(secret, doc["content"])
                for kept in ("https://example.test/callback", "https://example.test/result",
                             "/relative/callback", "Giữ nguyên API", "Không gửi thông tin bí mật"):
                    self.assertIn(kept, doc["content"])


class JevProjectionTests(TempDirCase):
    def worker_path(self, name="task-login-1.jsonl", run=JEV_RUN):
        return self.tmp / "repo" / ".jev" / "runs" / run / "artifacts" / name

    def document(self, path):
        session = SYNC.parse_session("jev", path)
        docs = SYNC.make_documents("jev", path, session, WS)
        self.assertEqual(len(docs), 1)
        return session, docs[0]

    def test_realistic_start_update_end_events_project_only_one_final_assistant(self):
        final = "Đã sửa đăng nhập, chưa chạy kiểm thử. " * 500 + "FINAL_CONTEXT_END"
        path = write_jsonl(self.worker_path(), jev_records(final) + [jev_end(final)])
        before = (path.read_bytes(), path.stat().st_mtime_ns)
        session, doc = self.document(path)
        blob = json.dumps(doc, ensure_ascii=False)
        self.assertEqual(session["message_count"], 1)
        self.assertEqual(doc["content"].count("## Assistant"), 1)
        self.assertIn("Đã sửa đăng nhập", doc["content"])
        self.assertIn("FINAL_CONTEXT_END", doc["content"])
        self.assertIn("Actual user context: unavailable", doc["content"])
        self.assertIn("unverified, not evidence of run success", doc["content"])
        self.assertEqual(doc["metadata"]["user_context"], "unavailable")
        self.assertIsNone(doc["metadata"]["parent_session"])
        self.assertEqual(doc["tags"], ["session", "session_sync", "jev", "session_context"])
        self.assertEqual(doc["source_path"], source_path("jev", JEV_SESSION, path))
        self.assertLessEqual(len(doc["content"].encode("utf-8")), 12 * 1024)
        for secret in (
            "JEV_REASONING_SECRET", "JEV_WORKER_PROMPT_SECRET", "JEV_SYSTEM_SECRET",
            "JEV_CWD_SECRET", "JEV_TITLE_SECRET", "JEV_UNTRUSTED_PARENT_SECRET",
            "JEV_PARTIAL_START_SECRET", "JEV_DELTA_SECRET", "JEV_PARTIAL_UPDATE_SECRET",
            "JEV_INTERMEDIATE_TOOL_PROSE_SECRET", "JEV_TOOL_ARGUMENT_SECRET",
            "JEV_TOOL_EVENT_SECRET", "JEV_TOOL_RESULT_SECRET", str(path), "transcript_path",
        ):
            self.assertNotIn(secret, blob)
        self.assertEqual(doc, self.document(path)[1])
        self.assertEqual(before, (path.read_bytes(), path.stat().st_mtime_ns))

    def test_only_latest_completed_nonempty_valid_final_can_supply_an_outcome(self):
        invalid = [
            jev_end("FAILED_MODEL_OUTPUT_SECRET", "error"),
            jev_end("ABORTED_MODEL_OUTPUT_SECRET", "aborted"),
            jev_end("TRUNCATED_MODEL_OUTPUT_SECRET", "length"),
            jev_end("TOOL_MODEL_OUTPUT_SECRET", "toolUse"),
            jev_end("MISSING_STOP_SECRET", None),
            jev_end("EXPLICIT_ERROR_SECRET", errorMessage="provider rejected output"),
            jev_end("ANALYSIS_TEXT_SECRET", channel="analysis"),
            jev_end("COMMENTARY_TEXT_SECRET", phase="commentary"),
            jev_end(""),
            jev_end(" \n\t"),
            jev_end(content="INVALID_STRING_CONTENT_SECRET"),
            jev_end(content={"type": "text", "text": "INVALID_DICT_CONTENT_SECRET"}),
            jev_end(content=[None, "INVALID_BLOCK_SECRET", {"type": "text", "text": None}]),
            jev_end(content=[{"type": "thinking", "thinking": "THINKING_ONLY_SECRET"}]),
            jev_end(content=[{"type": "toolCall", "name": "read", "arguments": {"path": "TOOL_SECRET"}}]),
            jev_end('{"status":"done","summary":42}'),
            jev_end('{"status":"done","summary":"INVALID_REPORT_SECRET","verification":42}'),
            jev_end('{"model":"MODEL_PAYLOAD_SECRET","text":"NOT_A_REPORT_SECRET"}'),
            jev_end('{"status":"done","summary":"MALFORMED_REPORT_SECRET"'),
            jev_end("```python\nFENCED_ONLY_SECRET = 42\n```"),
            {"type": "auto_retry_end", "success": False, "finalError": "RETRY_ERROR_SECRET"},
        ]
        for i, last in enumerate(invalid):
            with self.subTest(last=last):
                path = write_jsonl(self.worker_path(f"invalid-{i}.jsonl"),
                                   jev_records("EARLIER_OUTCOME_MUST_NOT_SURVIVE") + [last])
                write_jev_state(path)
                session = SYNC.parse_session("jev", path)
                self.assertEqual(session["message_count"], 0)
                self.assertEqual(SYNC.make_documents("jev", path, session, WS), [])
        path = write_jsonl(self.worker_path("recovered.jsonl"), [
            jev_end("FAILED_ATTEMPT_SECRET", "error"),
            {"type": "auto_retry_end", "success": False, "finalError": "RETRY_SECRET"},
            jev_end("Recovered final output; still unverified."),
        ])
        self.assertIn("Recovered final output", self.document(path)[1]["content"])
        for records in ([], [{"type": "session", "id": JEV_SESSION}], jev_records()[:-1]):
            path = write_jsonl(self.worker_path("empty.jsonl"), records)
            self.assertEqual(SYNC.make_documents("jev", path, SYNC.parse_session("jev", path), WS), [])

    def test_structured_reports_keep_only_summary_and_label_blocked_output(self):
        report = {
            "status": "blocked", "summary": "Unable to finish; public API remains unchanged.",
            "changedFiles": ["/private/CHANGED_FILE_SECRET.py"],
            "verification": ["stdout: TOOL_OUTPUT_IN_REPORT_SECRET"],
            "testCommand": "PASSWORD=TEST_COMMAND_SECRET pytest",
            "attachments": ["ATTACHMENT_REPORT_SECRET"],
            "api_key": "REPORT_CREDENTIAL_SECRET",
        }
        for text in (
            json.dumps(report), json.dumps(report, indent=2),
            "Additional prose with PROSE_OUTSIDE_REPORT_SECRET.\n" + json.dumps(report),
            "```json\n" + json.dumps(report, indent=2) + "\n```",
        ):
            with self.subTest(text=text):
                path = write_jsonl(self.worker_path(), jev_records(text))
                _, doc = self.document(path)
                self.assertIn("Worker-reported status: blocked (unverified)", doc["content"])
                self.assertIn(report["summary"], doc["content"])
                for secret in (
                    "CHANGED_FILE_SECRET", "TOOL_OUTPUT_IN_REPORT_SECRET", "TEST_COMMAND_SECRET",
                    "ATTACHMENT_REPORT_SECRET", "REPORT_CREDENTIAL_SECRET", "PROSE_OUTSIDE_REPORT_SECRET",
                ):
                    self.assertNotIn(secret, json.dumps(doc))

    def test_prose_drops_source_paths_attachments_and_credentials(self):
        text = (
            "Fixed the login flow; tests not run.\n"
            "```python\nFENCED_SOURCE_SECRET = 42\n```\n"
            "const SOURCE_LINE_SECRET = 42;\n"
            "value = ASSIGNMENT_SOURCE_SECRET\n"
            "print('CALL_SOURCE_SECRET')\n"
            "Changed `INLINE_SOURCE_SECRET()`.\n"
            "<tool_output>EMBEDDED_TOOL_OUTPUT_SECRET</tool_output>\n"
            "<attachment>ATTACHMENT_SECRET</attachment>\n"
            "<thinking>EMBEDDED_REASONING_SECRET</thinking>\n"
            "<source>EMBEDDED_SOURCE_SECRET</source>\n"
            "See /private/ABSOLUTE_PATH_SECRET.py and src/RELATIVE_PATH_SECRET.ts.\n"
            "Also C:\\private\\WINDOWS_PATH_SECRET.py and ~/HOME_PATH_SECRET.json.\n"
            "https://user:URL_PASSWORD_SECRET@example.test/private?key=QUERY_SECRET\n"
            "api_key=API_CREDENTIAL_SECRET\n"
            "Authorization Bearer AUTH_CREDENTIAL_SECRET\n"
            "sk-proj-" + "z" * 40 + "\n"
            "-----BEGIN PRIVATE KEY-----\nPEM_SECRET\n-----END PRIVATE KEY-----\n"
            "Preserved the API contract."
        )
        path = write_jsonl(self.worker_path(), jev_records(text))
        _, doc = self.document(path)
        self.assertIn("Fixed the login flow", doc["content"])
        self.assertIn("Preserved the API contract", doc["content"])
        for secret in (
            "FENCED_SOURCE_SECRET", "SOURCE_LINE_SECRET", "ASSIGNMENT_SOURCE_SECRET",
            "CALL_SOURCE_SECRET", "INLINE_SOURCE_SECRET", "EMBEDDED_TOOL_OUTPUT_SECRET",
            "EMBEDDED_REASONING_SECRET", "EMBEDDED_SOURCE_SECRET",
            "ATTACHMENT_SECRET", "ABSOLUTE_PATH_SECRET", "RELATIVE_PATH_SECRET",
            "WINDOWS_PATH_SECRET", "HOME_PATH_SECRET", "URL_PASSWORD_SECRET", "QUERY_SECRET",
            "API_CREDENTIAL_SECRET", "AUTH_CREDENTIAL_SECRET", "z" * 40, "PEM_SECRET",
        ):
            self.assertNotIn(secret, json.dumps(doc))

    def test_nearby_validated_state_supplies_run_intent_not_task_or_worker_prompt(self):
        path = write_jsonl(self.worker_path(), jev_records())
        state_path = write_jev_state(path, "Sửa đăng nhập, giữ nguyên API.\n"
                                     "api_key=INTENT_CREDENTIAL_SECRET\n"
                                     "See /private/INTENT_PATH_SECRET.py.")
        before = (state_path.read_bytes(), state_path.stat().st_mtime_ns)
        session, doc = self.document(path)
        self.assertEqual(session["message_count"], 2)
        self.assertEqual(session["parent_session"], JEV_RUN)
        self.assertEqual(doc["metadata"]["parent_session"], JEV_RUN)
        self.assertEqual(doc["metadata"]["user_context"], "recovered")
        self.assertIn("recovered from validated adjacent Jev state (run intent)", doc["content"])
        self.assertIn("Sửa đăng nhập, giữ nguyên API", doc["content"])
        for secret in ("JEV_TASK_PROMPT_SECRET", "JEV_TASK_ERROR_SECRET", "JEV_PARENT_FAILURE_SECRET",
                       "JEV_WORKER_PROMPT_SECRET", "INTENT_CREDENTIAL_SECRET", "INTENT_PATH_SECRET"):
            self.assertNotIn(secret, json.dumps(doc))
        self.assertEqual(before, (state_path.read_bytes(), state_path.stat().st_mtime_ns))

    def test_invalid_unbounded_or_linked_state_cannot_supply_user_context(self):
        path = write_jsonl(self.worker_path(), jev_records())
        for changes in (
            {"id": "another-run"}, {"repo": "/other/repo"}, {"repo": "relative"},
            {"version": 2}, {"version": True}, {"intent": None}, {"intent": ""},
            {"intent": "```text\nPAYLOAD_ONLY_INTENT_SECRET\n```"},
            {"intent": "api_key=CREDENTIAL_ONLY_INTENT_SECRET"},
        ):
            with self.subTest(changes=changes):
                write_jev_state(path, **changes)
                _, doc = self.document(path)
                self.assertEqual(doc["metadata"]["user_context"], "unavailable")
                self.assertIn("Actual user context: unavailable", doc["content"])
        state_path = path.parent.parent / "state.json"
        for data in ("{broken JSON", "[]", "x" * (SYNC.MAX_JEV_STATE_BYTES + 1)):
            state_path.write_text(data, encoding="utf-8")
            self.assertEqual(self.document(path)[1]["metadata"]["user_context"], "unavailable")
        outside = self.tmp / "outside-state.json"
        state_path.replace(outside)
        outside.write_text(json.dumps({"version": 1, "id": JEV_RUN, "repo": str(self.tmp / "repo"),
                                      "intent": "LINKED_INTENT_SECRET"}), encoding="utf-8")
        state_path.symlink_to(outside)
        _, doc = self.document(path)
        self.assertNotIn("LINKED_INTENT_SECRET", json.dumps(doc))
        self.assertEqual(doc["metadata"]["user_context"], "unavailable")
        state_path.unlink()
        artifacts_link = self.tmp / "linked-artifacts"
        artifacts_link.symlink_to(path.parent, target_is_directory=True)
        self.assertEqual(self.document(artifacts_link / path.name)[1]["metadata"]["user_context"], "unavailable")

    def test_ids_are_stable_distinct_and_never_untrusted_header_paths_or_credentials(self):
        first = write_jsonl(self.worker_path("one.jsonl"), jev_records())
        second = write_jsonl(self.worker_path("two.jsonl"), jev_records())
        one, two = self.document(first)[1], self.document(second)[1]
        self.assertNotEqual(one["source_path"], two["source_path"])
        records = jev_records()
        records[0]["id"] = "sk-proj-" + "k" * 40
        third = write_jsonl(self.worker_path("bad-id.jsonl"), records)
        _, doc = self.document(third)
        self.assertNotIn("k" * 40, json.dumps(doc))
        self.assertEqual(doc, self.document(third)[1])


class MakeDocumentsTests(TempDirCase):
    def test_single_part_document_contract(self):
        path = write_jsonl(
            self.tmp / "s.jsonl",
            omp_records("doc-sid", [("user", "DOC_USER"), ("assistant", "DOC_ASSISTANT")], parent="par-1", title="Doc title"),
        )
        session = SYNC.parse_session("omp", path)
        docs = SYNC.make_documents("omp", path, session, WS)
        self.assertEqual(len(docs), 1)
        doc = docs[0]
        self.assertEqual(doc["source_path"], source_path("omp", "doc-sid", path))
        self.assertEqual(doc["collection"], "sessions")
        self.assertEqual(doc["tags"], ["session", "session_sync", "omp", "session_context"])
        self.assertIn("DOC_USER", doc["content"])
        self.assertIn("DOC_ASSISTANT", doc["content"])
        self.assertEqual(doc["metadata"]["session_id"], "doc-sid")
        self.assertEqual(doc["metadata"]["parent_session"], "par-1")

    def test_non_omp_sources_keep_the_plain_session_part_path(self):
        path = write_jsonl(self.tmp / "c.jsonl", claude_records("claude-path-1"))
        docs = SYNC.make_documents("claude", path, SYNC.parse_session("claude", path), WS)
        self.assertEqual(docs[0]["source_path"], "session://claude/claude-path-1/part/000001")

    def test_ids_are_stable_across_calls_and_distinguish_subagents(self):
        main = write_jsonl(self.tmp / "main.jsonl", omp_records("main-id", [("user", "MAIN_TEXT")]))
        sub = write_jsonl(self.tmp / "sub" / "child.jsonl", omp_records("sub-id", [("user", "SUB_TEXT")], parent="main-id"))
        a1 = SYNC.make_documents("omp", main, SYNC.parse_session("omp", main), WS)
        a2 = SYNC.make_documents("omp", main, SYNC.parse_session("omp", main), WS)
        self.assertEqual(a1, a2)
        b = SYNC.make_documents("omp", sub, SYNC.parse_session("omp", sub), WS)
        self.assertEqual(b[0]["source_path"], source_path("omp", "sub-id", sub))
        self.assertEqual(b[0]["metadata"]["parent_session"], "main-id")
        self.assertNotEqual(a1[0]["source_path"], b[0]["source_path"])

    def test_historical_pi_sessions_split_without_losing_text(self):
        accent, emoji = 300_000, 100_000
        path = write_jsonl(
            self.tmp / "big.jsonl",
            omp_records(
                "big-id",
                [("user", "\u00e9" * accent), ("assistant", "\U0001F600" * emoji), ("user", "BIG_LAST_MESSAGE")],
                title="Plain title",
            ),
        )
        session = SYNC.parse_session("pi", path)
        docs = SYNC.make_documents("pi", path, session, WS)
        self.assertGreaterEqual(len(docs), 4)
        paths = [d["source_path"] for d in docs]
        self.assertEqual(paths, [source_path("pi", "big-id", path, i) for i in range(1, len(docs) + 1)])
        for i, doc in enumerate(docs, start=1):
            self.assertLessEqual(len(doc["content"].encode("utf-8")), PART_LIMIT)
            self.assertTrue(doc["content"])
            self.assertEqual((doc["metadata"]["part"], doc["metadata"]["parts"]), (i, len(docs)))
            self.assertEqual(doc["metadata"]["session_id"], "big-id")
            self.assertIn("big-id", doc["content"])
        joined = "".join(d["content"] for d in docs)
        self.assertEqual(joined.count("\u00e9"), accent)
        self.assertEqual(joined.count("\U0001F600"), emoji)
        self.assertEqual(joined.count("BIG_LAST_MESSAGE"), 1)

    def test_shrinking_session_yields_a_prefix_of_the_same_part_paths(self):
        path = write_jsonl(self.tmp / "g.jsonl", omp_records("grow-id", [("user", "x" * 500_000)]))
        many = [d["source_path"] for d in SYNC.make_documents("pi", path, SYNC.parse_session("pi", path), WS)]
        write_jsonl(path, omp_records("grow-id", [("user", "small")]))
        few = [d["source_path"] for d in SYNC.make_documents("pi", path, SYNC.parse_session("pi", path), WS)]
        self.assertGreater(len(many), 1)
        self.assertEqual(few, many[:1])


# --------------------------------------------------------------------------
# Isolated NanoBrain-like HTTP service
# --------------------------------------------------------------------------


class FakeNanoBrain:
    """Loopback model of the NanoBrain endpoints the importer may use."""

    def __init__(self, workspaces=(WS, OTHER_WS)):
        self.workspaces = set(workspaces)
        self.docs: dict[tuple[str, str], dict] = {}
        self.requests: list[tuple[str, str]] = []
        self.fault = None  # callable(method, path, body) -> int | None
        self.redirect = None  # callable(method, path, body) -> (status, Location) | None
        self.lock = threading.Lock()
        outer = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def _reply(self, status, payload=None):
                raw = json.dumps(payload if payload is not None else {}).encode()
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

            def _body(self):
                length = int(self.headers.get("Content-Length") or 0)
                if not length:
                    return {}
                return json.loads(self.rfile.read(length).decode("utf-8"))

            def _handle(self, method):
                url = urlparse(self.path)
                body = self._body() if method == "POST" else {}
                with outer.lock:
                    outer.requests.append((method, url.path))
                    redirect = outer.redirect(method, url.path, body) if outer.redirect else None
                    if redirect:
                        status, location = redirect
                        self.send_response(status)
                        self.send_header("Location", location)
                        self.send_header("Content-Length", "0")
                        self.end_headers()
                        return
                    if outer.fault:
                        status = outer.fault(method, url.path, body)
                        if status:
                            return self._reply(status, {"error": "injected fault"})
                    return self._route(method, url, body)

            def _route(self, method, url, body):
                query = parse_qs(url.query)
                if method == "GET" and url.path == "/api/v1/workspaces":
                    return self._reply(200, {"workspaces": [{"hash": h, "name": h[:6]} for h in sorted(outer.workspaces)]})
                if method == "POST" and url.path == "/api/v1/write":
                    ws = body.get("workspace")
                    content = body.get("content")
                    if ws not in outer.workspaces or not body.get("source_path"):
                        return self._reply(400, {"error": "workspace/source_path required"})
                    if not isinstance(content, str) or not content:
                        return self._reply(400, {"error": "content required"})
                    if len(content.encode("utf-8")) > SERVER_LIMIT:
                        return self._reply(413, {"error": "content too large"})
                    key = (ws, body["source_path"])
                    doc = outer.docs.get(key)
                    doc_id = doc["id"] if doc else str(uuid.uuid4())
                    outer.docs[key] = {**body, "id": doc_id, "hash": hashlib.sha256(content.encode()).hexdigest()}
                    return self._reply(201, {"id": doc_id, "hash": outer.docs[key]["hash"], "chunk_count": len(content) // 1000 + 1})
                if method == "POST" and url.path == "/api/v1/get":
                    doc = outer.docs.get((body.get("workspace"), body.get("path")))
                    if doc is None and body.get("id"):
                        doc = next((d for (w, _), d in outer.docs.items() if w == body.get("workspace") and d["id"] == body["id"]), None)
                    return self._reply(200, doc) if doc else self._reply(404, {"error": "not found"})
                if method == "DELETE" and url.path.startswith("/api/v1/documents/"):
                    doc_id = url.path.rsplit("/", 1)[1]
                    ws = (query.get("workspace") or [""])[0]
                    for key, doc in list(outer.docs.items()):
                        if key[0] == ws and doc["id"] == doc_id:
                            del outer.docs[key]
                            return self._reply(200, {"deleted": doc_id})
                    return self._reply(404, {"error": "not found"})
                return self._reply(404, {"error": "unknown route"})

            def do_GET(self):
                self._handle("GET")

            def do_POST(self):
                self._handle("POST")

            def do_DELETE(self):
                self._handle("DELETE")

        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)

    @property
    def url(self) -> str:
        return f"http://127.0.0.1:{self.httpd.server_address[1]}"

    def start(self):
        self.thread.start()
        return self

    def stop(self):
        self.httpd.shutdown()
        self.httpd.server_close()
        self.thread.join(timeout=5)

    def count(self, method, path) -> int:
        return sum(1 for m, p in self.requests if (m, p) == (method, path))

    def writes(self) -> int:
        return self.count("POST", "/api/v1/write")

    def mutations(self) -> int:
        return sum(1 for method, path in self.requests if method == "DELETE" or (method, path) == ("POST", "/api/v1/write"))

    def paths(self, ws=WS, prefix="") -> list[str]:
        return sorted(p for (w, p) in self.docs if w == ws and p.startswith(prefix))

    def seed(self, path, content="seeded foreign document", ws=WS):
        doc_id = str(uuid.uuid4())
        self.docs[(ws, path)] = {"id": doc_id, "workspace": ws, "source_path": path, "content": content}
        return doc_id


# --------------------------------------------------------------------------
# CLI integration tests
# --------------------------------------------------------------------------


class CliCase(TempDirCase):
    def setUp(self):
        super().setUp()
        self.server = FakeNanoBrain().start()
        self.addCleanup(self.server.stop)
        self.home = self.tmp / "home"
        self.home.mkdir()
        self.state_path = self.tmp / "state" / "session-sync-state.json"
        self.config_path = self.tmp / "config.json"
        self.omp_root = self.tmp / "omp"
        self.omp_root.mkdir()

    def run_cli(self, *args, sources=None, workspace=WS, base_url=None, expect=None, allow_non_json=False):
        cfg = {
            "base_url": base_url or self.server.url,
            "workspace": workspace,
            "state_path": str(self.state_path),
            "sources": sources if sources is not None else [{"type": "omp", "path": str(self.omp_root)}],
        }
        self.config_path.write_text(json.dumps(cfg), encoding="utf-8")
        env = {**os.environ, "HOME": str(self.home)}
        proc = subprocess.run(
            [sys.executable, str(SCRIPT), "--config", str(self.config_path), *args],
            capture_output=True,
            text=True,
            timeout=120,
            env=env,
            cwd=str(self.tmp),
        )
        try:
            stats = json.loads(proc.stdout)
        except json.JSONDecodeError:
            if not allow_non_json:
                self.fail(f"stdout is not JSON: rc={proc.returncode}\nSTDOUT={proc.stdout!r}\nSTDERR={proc.stderr}")
            stats = None
        if expect is not None:
            self.assertEqual(proc.returncode, expect, proc.stderr + proc.stdout)
        return proc, stats

    def add_omp(self, name, sid, msgs, **kw):
        return write_jsonl(self.omp_root / name, omp_records(sid, msgs, **kw))

    def session_paths(self, source, sid, ws=WS):
        return self.server.paths(ws, f"session://{source}/{sid}/")

    def stored_doc(self, source, sid, path, part=1, ws=WS):
        return self.server.docs[(ws, source_path(source, sid, path, part))]

    def stored_content(self, source, sid, path, part=1, ws=WS):
        return self.stored_doc(source, sid, path, part, ws)["content"]

    def assert_store_matches(self, source, path, ws=WS):
        """The stored documents must be exactly the documents modelled for the current transcript."""
        session = SYNC.parse_session(source, path)
        expected = SYNC.make_documents(source, path, session, ws)
        self.assertTrue(expected, "fixture produced no documents")
        for doc in expected:
            stored = self.server.docs.get((ws, doc["source_path"]))
            self.assertIsNotNone(stored, f"missing {doc['source_path']}")
            self.assertEqual(stored["content"], doc["content"])
            tags = ["session", "session_sync", source] + (["session_context"] if source in ("omp", "claude", "codex", "jev") else [])
            self.assertEqual(stored["tags"], tags)
            self.assertEqual(stored["collection"], "sessions")
            self.assertEqual(stored["metadata"]["session_id"], session["session_id"])
        prefix = expected[0]["source_path"].rsplit("/part/", 1)[0] + "/part/"
        self.assertEqual(self.server.paths(ws, prefix), sorted(d["source_path"] for d in expected))
        return expected


class ProfileDiscoveryTests(TempDirCase):
    def test_new_omp_profile_root_is_discovered_without_scanning_sibling_logs(self):
        profiles = self.tmp / "profiles"
        cfg = {
            "base_url": "http://127.0.0.1:3101", "workspace": WS, "state_path": str(self.tmp / "state.json"),
            "sources": [{"type": "omp", "path": str(profiles / "*" / "agent" / "sessions"), "glob": True}],
        }
        config_path = self.tmp / "config.json"
        config_path.write_text(json.dumps(cfg), encoding="utf-8")
        source = SYNC.load_config(config_path)["sources"][0]
        self.assertEqual(SYNC.discover(source), [])
        profile = profiles / "work" / "agent"
        expected = write_jsonl(profile / "sessions" / "project" / "session.jsonl",
                               compact_records("omp", "profile-session", [("user", "PROFILE_TASK")]))
        write_jsonl(profile / "logs" / "session.jsonl",
                    compact_records("omp", "outside-sessions", [("user", "PROFILE_LOG")]))
        self.assertEqual(SYNC.discover(source), [expected])

    def test_jev_globs_discover_only_explicit_artifact_roots(self):
        workspace = self.tmp / "workspace"
        local = write_jsonl(workspace / ".jev" / "runs" / JEV_RUN / "artifacts" / "task-one.jsonl",
                            jev_records())
        child = write_jsonl(workspace / "child" / ".jev" / "runs" / JEV_RUN / "artifacts" / "task-two.jsonl",
                            jev_records())
        write_jsonl(workspace / "child" / ".jev" / "runs" / JEV_RUN / "events.jsonl",
                    [{"kind": "agent_run", "summary": "LEDGER_PAYLOAD_SECRET"}])
        write_jsonl(workspace / "unrelated" / "logs" / "session.jsonl", jev_records("OUTSIDE_ROOT_SECRET"))
        write_jsonl(workspace / "child" / "nested" / ".jev" / "runs" / JEV_RUN / "artifacts" / "task.jsonl",
                    jev_records("NESTED_REPO_SECRET"))
        cfg = {
            "base_url": "http://127.0.0.1:3101", "workspace": WS, "state_path": str(self.tmp / "state.json"),
            "sources": [
                {"type": "jev", "path": str(workspace / ".jev" / "runs" / "*" / "artifacts"), "glob": True},
                {"type": "jev", "path": str(workspace / "*" / ".jev" / "runs" / "*" / "artifacts"), "glob": True},
            ],
        }
        config_path = self.tmp / "config.json"
        config_path.write_text(json.dumps(cfg), encoding="utf-8")
        sources = SYNC.load_config(config_path)["sources"]
        self.assertEqual(SYNC.discover(sources[0]), [local])
        self.assertEqual(SYNC.discover(sources[1]), [child])

    def test_dangling_transcript_link_is_reported_not_indexed(self):
        root = self.tmp / "claude"
        root.mkdir()
        (root / "broken.jsonl").symlink_to(root / "missing.jsonl")
        cfg = {"base_url": "http://127.0.0.1:3101", "workspace": WS,
               "state_path": str(self.tmp / "state.json"),
               "sources": [{"type": "claude", "path": str(root), "exclude": []}]}
        report = SYNC.run_sync(cfg, dry_run=True)
        self.assertEqual(report["totals"]["unavailable"], 1)
        self.assertEqual(report["totals"]["written"], 0)


class LocalTransportTests(CliCase):
    def test_only_literal_loopback_and_localhost_origins_are_accepted(self):
        valid = (
            "http://localhost", "https://LOCALHOST:8443", "http://127.0.0.1:3210",
            "http://127.12.34.56", "http://[::1]:3210", "https://[0:0:0:0:0:0:0:1]",
        )
        for base_url in valid:
            with self.subTest(base_url=base_url):
                cfg = {
                    "base_url": base_url, "workspace": WS, "state_path": str(self.state_path),
                    "sources": [{"type": "omp", "path": str(self.omp_root)}],
                }
                self.config_path.write_text(json.dumps(cfg), encoding="utf-8")
                self.assertEqual(SYNC.load_config(self.config_path)["base_url"], base_url)
                self.assertEqual(SYNC.Client(base_url, WS).base_url, base_url)

    def test_invalid_origins_are_rejected_before_network_or_checkpoint(self):
        invalid = (
            "https://example.test", "http://192.168.1.1", "http://0.0.0.0", "http://[::]",
            "http://localhost.example.test", "http://localhost.", "http://127.0.0.1.example.test",
            "http://2130706433", "http://0x7f000001", "ftp://localhost",
            "http://user:PRIVATE_PASSWORD@localhost", "http://user@127.0.0.1",
            "http://127.0.0.1/", "http://127.0.0.1/api", "http://localhost?token=PRIVATE_QUERY",
            "http://localhost?", "http://localhost#PRIVATE_FRAGMENT", "http://localhost#",
            "http://localhost:bad", "http://localhost:", "http://localhost:0",
            "http://localhost:65536", " http://localhost", "http://localhost\n",
            "http://localhost\\@example.test", "http://[::1",
        )
        with mock.patch.object(SYNC.urllib.request.OpenerDirector, "open") as opened:
            for base_url in invalid:
                with self.subTest(base_url=base_url):
                    cfg = {
                        "base_url": base_url, "workspace": WS, "state_path": str(self.state_path),
                        "sources": [{"type": "omp", "path": str(self.omp_root), "exclude": []}],
                    }
                    self.config_path.write_text(json.dumps(cfg), encoding="utf-8")
                    with self.assertRaises(SYNC.SyncError) as error:
                        SYNC.load_config(self.config_path)
                    self.assertNotIn("PRIVATE_", str(error.exception))
                    with self.assertRaises(SYNC.SyncError):
                        SYNC.Client(base_url, WS)
                    report = SYNC.run_sync(cfg)
                    self.assertEqual(report["totals"]["errors"], 1)
            opened.assert_not_called()
        self.assertFalse(self.state_path.exists())
        self.assertFalse(self.state_path.parent.exists())

    def test_write_redirects_never_send_content_to_another_url_or_origin(self):
        path = self.add_omp("local.jsonl", "local-only", [("user", "PRIVATE_LOCAL_TASK")])
        second = FakeNanoBrain().start()
        self.addCleanup(second.stop)
        for status in (301, 302, 303, 307, 308):
            for destination in ("/different-write-url", second.url + "/api/v1/write"):
                with self.subTest(status=status, destination=destination):
                    self.server.redirect = lambda m, p, b: (
                        (status, destination) if (m, p) == ("POST", "/api/v1/write") else None
                    )
                    start = len(self.server.requests)
                    _, report = self.run_cli(expect=1)
                    self.assertEqual(report["totals"]["errors"], 1)
                    self.assertEqual(self.server.requests[start:], [
                        ("GET", "/api/v1/workspaces"), ("POST", "/api/v1/write"),
                    ])
                    self.assertEqual(second.requests, [])
                    self.assertEqual(self.server.docs, {})
                    if self.state_path.exists():
                        self.assertEqual(json.loads(self.state_path.read_text())["files"], {})
        self.server.redirect = None
        self.run_cli(expect=0)
        self.assert_store_matches("omp", path)

    def test_workspace_redirect_is_not_followed_even_to_another_local_origin(self):
        second = FakeNanoBrain().start()
        self.addCleanup(second.stop)
        self.server.redirect = lambda m, p, b: (302, second.url + "/api/v1/workspaces")
        _, report = self.run_cli(expect=1)
        self.assertEqual(report["totals"]["errors"], 1)
        self.assertEqual(self.server.requests, [("GET", "/api/v1/workspaces")])
        self.assertEqual(second.requests, [])
        self.assertFalse(self.state_path.exists())

    def test_loopback_requests_ignore_environment_proxy_settings(self):
        proxy = FakeNanoBrain().start()
        self.addCleanup(proxy.stop)
        with mock.patch.dict(os.environ, {
            "http_proxy": proxy.url, "HTTP_PROXY": proxy.url,
            "https_proxy": proxy.url, "HTTPS_PROXY": proxy.url,
            "no_proxy": "", "NO_PROXY": "",
        }):
            SYNC.Client(self.server.url, WS, timeout=2).verify_workspace()
        self.assertEqual(self.server.requests, [("GET", "/api/v1/workspaces")])
        self.assertEqual(proxy.requests, [])


class ImportLifecycleTests(CliCase):
    def test_initial_import_includes_nested_subagent_and_is_idempotent(self):
        main = self.add_omp("proj/main.jsonl", "main-1", [("user", "LIFE_MAIN_USER"), ("assistant", "LIFE_MAIN_REPLY")], title="Main chat")
        sub = self.add_omp("proj/main/sub/agent.jsonl", "sub-1", [("user", "LIFE_SUB_USER")], parent="main-1")
        before = {p: (p.read_bytes(), p.stat().st_mtime_ns) for p in (main, sub)}

        _, stats = self.run_cli(expect=0)
        self.assertEqual(stats["totals"]["errors"], 0)
        self.assertEqual(stats["errors"], [])
        main_docs = self.assert_store_matches("omp", main)
        sub_docs = self.assert_store_matches("omp", sub)
        self.assertEqual(sub_docs[0]["metadata"]["parent_session"], "main-1")
        self.assertEqual(len(self.server.docs), len(main_docs) + len(sub_docs))
        snapshot = {k: dict(v) for k, v in self.server.docs.items()}
        writes = self.server.writes()

        _, stats = self.run_cli(expect=0)
        self.assertEqual(stats["totals"]["written"], 0)
        self.assertEqual(stats["totals"]["deleted"], 0)
        self.assertEqual(self.server.writes(), writes)
        self.assertEqual(self.server.docs, snapshot)
        for p, state in before.items():
            self.assertEqual((p.read_bytes(), p.stat().st_mtime_ns), state, "importer mutated a source transcript")
        self.assertEqual(stat_mode(self.state_path), 0o600)

    def test_changed_transcript_replaces_same_document_without_duplicates_or_rewriting_others(self):
        changed = self.add_omp("a.jsonl", "chg-1", [("user", "CHG_OLD_USER")])
        other = self.add_omp("b.jsonl", "other-1", [("user", "OTHER_USER")])
        self.run_cli(expect=0)
        first_id = self.stored_doc("omp", "chg-1", changed)["id"]
        count = len(self.server.docs)
        other_writes = self.server.writes()

        write_jsonl(changed, omp_records("chg-1", [("user", "CHG_OLD_USER"), ("assistant", "CHG_NEW_REPLY")]))
        _, stats = self.run_cli(expect=0)
        self.assertEqual(len(self.server.docs), count)
        self.assertEqual(self.stored_doc("omp", "chg-1", changed)["id"], first_id)
        self.assertIn("CHG_NEW_REPLY", self.stored_content("omp", "chg-1", changed))
        self.assert_store_matches("omp", changed)
        self.assert_store_matches("omp", other)
        self.assertEqual(self.server.writes() - other_writes, 1, "only the changed transcript may be rewritten")

    def test_new_files_are_discovered_on_later_passes(self):
        first = self.add_omp("one.jsonl", "new-1", [("user", "NEW_ONE")])
        self.run_cli(expect=0)
        self.assertEqual(len(self.session_paths("omp", "new-1")), 1)
        writes = self.server.writes()

        second = self.add_omp("deep/er/two.jsonl", "new-2", [("user", "NEW_TWO")])
        self.run_cli(expect=0)
        self.assert_store_matches("omp", first)
        self.assert_store_matches("omp", second)
        self.assertEqual(self.server.writes() - writes, 1)

    def test_deleting_state_reimports_into_the_same_documents(self):
        path = self.add_omp("s.jsonl", "state-1", [("user", "STATE_TEXT")])
        self.run_cli(expect=0)
        ids = {k: v["id"] for k, v in self.server.docs.items()}
        self.state_path.unlink()
        self.run_cli(expect=0)
        self.assertEqual({k: v["id"] for k, v in self.server.docs.items()}, ids)
        self.assert_store_matches("omp", path)

    def test_changing_target_workspace_reimports_everything(self):
        path = self.add_omp("s.jsonl", "tgt-1", [("user", "TARGET_TEXT")])
        self.run_cli(expect=0)
        self.assertEqual(self.server.paths(OTHER_WS), [])
        self.run_cli(workspace=OTHER_WS, expect=0)
        self.assert_store_matches("omp", path, ws=OTHER_WS)
        self.assert_store_matches("omp", path, ws=WS)

    def test_changing_target_url_reimports_everything(self):
        path = self.add_omp("s.jsonl", "url-1", [("user", "URL_TEXT")])
        self.run_cli(expect=0)
        second = FakeNanoBrain().start()
        self.addCleanup(second.stop)
        self.run_cli(base_url=second.url, expect=0)
        self.assertEqual(
            second.paths(WS),
            sorted(d["source_path"] for d in SYNC.make_documents("omp", path, SYNC.parse_session("omp", path), WS)),
        )

    def test_dry_run_reports_without_http_or_checkpoint(self):
        path = self.add_omp("s.jsonl", "dry-1", [("user", "DRY_TEXT")])
        _, stats = self.run_cli("--dry-run", expect=0)
        self.assertTrue(stats["dry_run"])
        self.assertEqual(self.server.requests, [])
        self.assertEqual(self.server.docs, {})
        self.assertFalse(self.state_path.exists())
        self.run_cli(expect=0)
        self.assert_store_matches("omp", path)

    def test_limit_bounds_changed_files_per_pass_and_later_passes_finish(self):
        paths = [self.add_omp(f"f{i}.jsonl", f"lim-{i}", [("user", f"LIMIT_TEXT_{i}")]) for i in range(3)]

        def imported():
            return {p for (w, p) in self.server.docs if p.startswith("session://omp/lim-")}

        self.run_cli("--limit", "1", expect=0)
        self.assertEqual(len(imported()), 1)
        self.run_cli("--limit", "1", expect=0)
        self.assertEqual(len(imported()), 2)
        self.run_cli("--limit", "1", expect=0)
        self.assertEqual(len(imported()), 3)
        for p in paths:
            self.assert_store_matches("omp", p)
        writes = self.server.writes()
        self.run_cli("--limit", "1", expect=0)
        self.assertEqual(self.server.writes(), writes)

    def test_excludes_missing_roots_and_unrelated_files(self):
        keep = self.add_omp("keep/a.jsonl", "keep-1", [("user", "KEEP_TEXT")])
        self.add_omp("skipme/b.jsonl", "skip-1", [("user", "SKIP_TEXT")])
        (self.omp_root / "keep" / "tool-output.log").write_text("LOG_SECRET", encoding="utf-8")
        (self.omp_root / "keep" / "blob.bin").write_bytes(b"\x00BIN_SECRET")
        sources = [
            {"type": "omp", "path": str(self.omp_root), "exclude": ["skipme/*"]},
            {"type": "claude", "path": str(self.tmp / "does-not-exist")},
        ]
        _, stats = self.run_cli(sources=sources, expect=0)
        self.assertEqual(stats["totals"]["errors"], 0)
        self.assert_store_matches("omp", keep)
        self.assertEqual(self.session_paths("omp", "skip-1"), [])
        self.assertFalse(any("LOG_SECRET" in d["content"] or "BIN_SECRET" in d["content"] for d in self.server.docs.values()))

    def test_unregistered_workspace_is_an_error_and_writes_nothing(self):
        self.add_omp("s.jsonl", "nows-1", [("user", "NOWS_TEXT")])
        proc, stats = self.run_cli(workspace="c" * 64, allow_non_json=True)
        self.assertNotEqual(proc.returncode, 0)
        self.assertEqual(self.server.docs, {})
        self.assertEqual(self.server.mutations(), 0)

    def test_session_without_messages_creates_no_documents(self):
        self.add_omp("empty.jsonl", "empty-1", [("toolResult", "EMPTY_TOOL_SECRET")])
        self.add_omp("full.jsonl", "full-1", [("user", "FULL_TEXT")])
        _, stats = self.run_cli(expect=0)
        self.assertEqual(self.session_paths("omp", "empty-1"), [])
        self.assertEqual(len(self.session_paths("omp", "full-1")), 1)
        self.assertEqual(stats["totals"]["empty"], 1)

    def test_active_file_partial_tail_is_picked_up_once_completed(self):
        path = write_jsonl(
            self.omp_root / "live.jsonl",
            omp_records("live-1", [("user", "LIVE_FIRST")]),
            tail='{"type":"message","message":{"role":"assistant","content":"LIVE_PARTIAL',
        )
        _, stats = self.run_cli(expect=0)
        self.assertEqual(stats["totals"]["malformed_lines"], 0)
        content = self.stored_content("omp", "live-1", path)
        self.assertIn("LIVE_FIRST", content)
        self.assertNotIn("LIVE_PARTIAL", content)

        with path.open("ab") as fh:
            fh.write(b'_DONE"}}\n')
        self.run_cli(expect=0)
        self.assertIn("LIVE_PARTIAL_DONE", self.stored_content("omp", "live-1", path))

    def test_completed_malformed_line_is_counted_and_good_lines_are_kept(self):
        write_jsonl(
            self.omp_root / "bad.jsonl",
            omp_records("bad-1", [("user", "BAD_BEFORE")]),
            tail="{not json at all\n" + json.dumps({"type": "message", "message": {"role": "assistant", "content": "BAD_AFTER"}}) + "\n",
        )
        _, stats = self.run_cli(expect=0)
        self.assertEqual(stats["totals"]["malformed_lines"], 1)
        content = self.stored_content("omp", "bad-1", self.omp_root / "bad.jsonl")
        self.assertIn("BAD_BEFORE", content)
        self.assertIn("BAD_AFTER", content)


class TranscriptIdentityTests(CliCase):
    def test_copied_header_ids_stay_distinct_conversations(self):
        full = self.add_omp("tree1/full.jsonl", "dup-1", [("user", "DUP_FULL_USER"), ("assistant", "DUP_FULL_REPLY")])
        short = self.add_omp("tree2/copy.jsonl", "dup-1", [("user", "DUP_SHORT_USER")])
        self.run_cli(expect=0)
        full_docs = self.assert_store_matches("omp", full)
        short_docs = self.assert_store_matches("omp", short)
        self.assertFalse({d["source_path"] for d in full_docs} & {d["source_path"] for d in short_docs})
        self.assertEqual(len(self.server.docs), len(full_docs) + len(short_docs))
        self.assertIn("DUP_FULL_REPLY", self.server.docs[(WS, full_docs[0]["source_path"])]["content"])
        self.assertNotIn("DUP_FULL_USER", self.server.docs[(WS, short_docs[0]["source_path"])]["content"])
        full_meta = self.server.docs[(WS, full_docs[0]["source_path"])]["metadata"]
        short_meta = self.server.docs[(WS, short_docs[0]["source_path"])]["metadata"]
        self.assertEqual((full_meta["session_id"], short_meta["session_id"]), ("dup-1", "dup-1"))
        self.assertNotEqual(full_meta["transcript_id"], short_meta["transcript_id"])

        full_snapshot = {d["source_path"]: dict(self.server.docs[(WS, d["source_path"])]) for d in full_docs}
        writes = self.server.writes()
        write_jsonl(short, omp_records("dup-1", [("user", "DUP_SHORT_USER"), ("assistant", "DUP_SHORT_MORE")]))
        self.run_cli(expect=0)
        self.assert_store_matches("omp", short)
        self.assertEqual(self.server.writes() - writes, 1)
        for sp, doc in full_snapshot.items():
            self.assertEqual(self.server.docs[(WS, sp)], doc, "updating one copy modified the other")

    def test_state_from_before_transcript_identity_reimports_and_retires_only_owned_old_path(self):
        path = self.add_omp("s.jsonl", "mig-1", [("user", "MIG_TEXT")])
        self.run_cli(expect=0)
        new_docs = self.assert_store_matches("omp", path)
        stat_before = (path.stat().st_size, path.stat().st_mtime_ns)

        # Rebuild the pre-migration world: the old-scheme document is owned by state, the new one never existed.
        for doc in new_docs:
            del self.server.docs[(WS, doc["source_path"])]
        old_path = "session://omp/mig-1/part/000001"
        old_content = "old scheme document"
        old_id = self.server.seed(old_path, old_content)
        foreign_id = self.server.seed("session://omp/mig-1/part/000002")
        state = json.loads(self.state_path.read_text(encoding="utf-8"))
        (entry,) = state["files"].values()
        entry.pop("identity_version", None)
        entry["documents"] = {old_path: {"id": old_id, "hash": hashlib.sha256(old_content.encode()).hexdigest()}}
        self.state_path.write_text(json.dumps(state), encoding="utf-8")

        self.run_cli(expect=0)
        self.assertEqual((path.stat().st_size, path.stat().st_mtime_ns), stat_before)
        self.assert_store_matches("omp", path)
        self.assertNotIn((WS, old_path), self.server.docs)
        self.assertEqual(self.server.docs[(WS, "session://omp/mig-1/part/000002")]["id"], foreign_id)

        writes, mutations = self.server.writes(), self.server.mutations()
        self.run_cli(expect=0)
        self.assertEqual((self.server.writes(), self.server.mutations()), (writes, mutations))


class AllFormatsTests(CliCase):
    def test_every_source_type_imports_with_its_own_tags_and_clean_content(self):
        roots = {name: self.tmp / name for name in ("pi", "claude", "codex", "legacy")}
        pi = write_jsonl(roots["pi"] / "p.jsonl", omp_records("pi-1", omp_mixed_messages()))
        omp = self.add_omp("o.jsonl", "omp-1", omp_mixed_messages())
        claude = write_jsonl(roots["claude"] / "proj" / "c.jsonl", claude_records("claude-1"))
        codex = write_jsonl(
            roots["codex"] / "2026" / "03" / "rollout-1.jsonl",
            codex_records("codex-1", [("user", "ALL_CODEX_USER"), ("assistant", "ALL_CODEX_REPLY")]),
        )
        legacy = roots["legacy"] / "sub" / "2026-03-17-x.md"
        legacy.parent.mkdir(parents=True)
        legacy.write_text(legacy_markdown("ses_all_legacy"), encoding="utf-8")
        sources = [
            {"type": "omp", "path": str(self.omp_root)},
            {"type": "pi", "path": str(roots["pi"])},
            {"type": "claude", "path": str(roots["claude"])},
            {"type": "codex", "path": str(roots["codex"])},
            {"type": "legacy", "path": str(roots["legacy"])},
        ]
        _, stats = self.run_cli(sources=sources, expect=0)
        self.assertEqual(stats["totals"]["errors"], 0)
        self.assertEqual({s["type"] for s in stats["sources"]}, {"omp", "pi", "claude", "codex", "legacy"})
        for source, path in (("omp", omp), ("pi", pi), ("claude", claude), ("codex", codex), ("legacy", legacy)):
            self.assert_store_matches(source, path)
        blob = "\n".join(d["content"] for d in self.server.docs.values())
        for secret in OMP_EXCLUDED + ("CLAUDE_TOOLUSE_SECRET", "CLAUDE_IMPORTED_SECRET", "LEGACYBASE64SECRET", "LEGACYRAWBASE64SECRET"):
            self.assertNotIn(secret, blob)
        for text in ("OMP_USER_ONE", "CLAUDE_ASSISTANT_ONE", "ALL_CODEX_REPLY", "LEGACY_ASSISTANT_TEXT"):
            self.assertIn(text, blob)

    @unittest.skipUnless(_zstd_binary(), "zstd binary unavailable")
    def test_compressed_codex_rollouts_are_imported_and_left_in_place(self):
        root = self.tmp / "codex"
        plain = write_jsonl(root / "rollout-z.jsonl", codex_records("codex-z", [("user", "ZST_USER"), ("assistant", "ZST_REPLY")]))
        compressed = root / "rollout-z.jsonl.zst"
        subprocess.run([_zstd_binary(), "-q", "-f", str(plain), "-o", str(compressed)], check=True)
        plain.unlink()
        before = (compressed.read_bytes(), compressed.stat().st_mtime_ns)
        sources = [{"type": "codex", "path": str(root)}]
        self.run_cli(sources=sources, expect=0)
        docs = self.assert_store_matches("codex", compressed)
        self.assertIn("ZST_REPLY", docs[0]["content"])
        self.assertEqual((compressed.read_bytes(), compressed.stat().st_mtime_ns), before)
        writes = self.server.writes()
        self.run_cli(sources=sources, expect=0)
        self.assertEqual(self.server.writes(), writes)


class JevLifecycleTests(CliCase):
    def worker(self):
        return write_jsonl(self.tmp / "repo" / ".jev" / "runs" / JEV_RUN / "artifacts" / "task-login-1.jsonl",
                           jev_records("Initial completed worker output."))

    def sources(self, path):
        return [{"type": "jev", "path": str(path.parent)}]

    def append(self, path, event):
        with path.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(event) + "\n")

    def test_jev_is_idempotent_and_later_final_upserts_same_document(self):
        path = self.worker()
        sources = self.sources(path)
        _, report = self.run_cli(sources=sources, expect=0)
        self.assertEqual(report["totals"]["written"], 1)
        doc = self.stored_doc("jev", JEV_SESSION, path)
        doc_id, sp = doc["id"], doc["source_path"]
        writes, mutations = self.server.writes(), self.server.mutations()
        _, report = self.run_cli(sources=sources, expect=0)
        self.assertEqual(report["totals"]["skipped"], 1)
        self.assertEqual((self.server.writes(), self.server.mutations()), (writes, mutations))
        self.append(path, {"type": "message_start", "message": jev_end("STREAM_SECRET")["message"]})
        self.append(path, jev_end("New final worker output; not independently verified."))
        self.append(path, jev_end("New final worker output; not independently verified."))
        self.run_cli(sources=sources, expect=0)
        stored = self.assert_store_matches("jev", path)[0]
        self.assertEqual(stored["source_path"], sp)
        self.assertEqual(self.stored_doc("jev", JEV_SESSION, path)["id"], doc_id)
        self.assertNotIn("Initial completed worker output", stored["content"])
        self.assertNotIn("STREAM_SECRET", stored["content"])
        self.assertEqual(self.server.writes(), writes + 1)
        self.run_cli(sources=sources, expect=0)
        self.assertEqual(self.server.writes(), writes + 1)

    def test_adjacent_state_changes_recover_then_remove_context_without_transcript_changes(self):
        path = self.worker()
        sources = self.sources(path)
        self.run_cli(sources=sources, expect=0)
        initial = self.stored_doc("jev", JEV_SESSION, path)
        doc_id, sp = initial["id"], initial["source_path"]
        transcript_before = (path.read_bytes(), path.stat().st_mtime_ns)
        state_path = write_jev_state(path, "Original parent user intent.")
        _, report = self.run_cli(sources=sources, expect=0)
        self.assertEqual(report["totals"]["changed"], 1)
        self.assertEqual(report["totals"]["written"], 1)
        doc = self.stored_doc("jev", JEV_SESSION, path)
        self.assertEqual((doc["id"], doc["source_path"]), (doc_id, sp))
        self.assertIn("Original parent user intent", doc["content"])
        write_jev_state(path, "Updated parent user intent.")
        self.run_cli(sources=sources, expect=0)
        doc = self.stored_doc("jev", JEV_SESSION, path)
        self.assertIn("Updated parent user intent", doc["content"])
        self.assertNotIn("Original parent user intent", doc["content"])
        state_path.unlink()
        self.run_cli(sources=sources, expect=0)
        doc = self.stored_doc("jev", JEV_SESSION, path)
        self.assertIn("Actual user context: unavailable", doc["content"])
        self.assertNotIn("Updated parent user intent", doc["content"])
        self.assertIsNone(doc["metadata"]["parent_session"])
        writes = self.server.writes()
        self.run_cli(sources=sources, expect=0)
        self.assertEqual(self.server.writes(), writes)
        self.assertEqual(transcript_before, (path.read_bytes(), path.stat().st_mtime_ns))

    def test_later_failed_final_retires_old_outcome_and_nonworker_jsonl_stays_empty(self):
        path = self.worker()
        sources = self.sources(path)
        write_jsonl(path.parent / "controller.jsonl", [
            {"kind": "agent_run", "summary": "CONTROLLER_SECRET"},
            {"type": "message", "message": {"role": "assistant", "content": "NOT_WORKER_EVENTS_SECRET"}},
        ])
        self.run_cli(sources=sources, expect=0)
        self.assertEqual(len(self.server.docs), 1)
        self.append(path, jev_end("FAILED_FINAL_SECRET", "error"))
        _, report = self.run_cli(sources=sources, expect=0)
        self.assertEqual(report["totals"]["deleted"], 1)
        self.assertEqual(report["totals"]["written"], 0)
        self.assertEqual(len(self.server.docs), 0)
        writes, mutations = self.server.writes(), self.server.mutations()
        self.run_cli(sources=sources, expect=0)
        self.assertEqual((self.server.writes(), self.server.mutations()), (writes, mutations))


class CompactLifecycleTests(CliCase):
    def test_appending_each_live_format_upserts_same_identity_and_latest_context(self):
        sources = []
        paths = {}
        for source in ("omp", "claude", "codex"):
            root = self.tmp / source
            paths[source] = write_jsonl(root / "append.jsonl", compact_records(source, f"append-{source}", [
                ("user", "INITIAL_REQUEST"), ("assistant", "INITIAL_OUTCOME"),
            ]))
            sources.append({"type": source, "path": str(root)})
        self.run_cli(sources=sources, expect=0)
        ids = {source: self.stored_doc(source, f"append-{source}", path)["id"] for source, path in paths.items()}
        for source, path in paths.items():
            records = compact_records(source, f"append-{source}", [
                ("user", "YÊU_CẦU_MỚI giữ nguyên dữ liệu"), ("assistant", "KẾT_QUẢ_MỚI chưa chạy suite"),
            ])
            if source in ("omp", "codex"):
                records = records[1:]  # Append messages, not another session header.
            with path.open("ab") as fh:
                fh.write("".join(json.dumps(r, ensure_ascii=False) + "\n" for r in records).encode("utf-8"))
        writes = self.server.writes()
        _, report = self.run_cli(sources=sources, expect=0)
        self.assertEqual(report["totals"]["changed"], 3)
        self.assertEqual(self.server.writes() - writes, 3)
        self.assertEqual(len(self.server.docs), 3)
        for source, path in paths.items():
            doc = self.stored_doc(source, f"append-{source}", path)
            self.assertEqual(doc["id"], ids[source])
            self.assertIn("YÊU_CẦU_MỚI", doc["content"])
            self.assertIn("KẾT_QUẢ_MỚI", doc["content"])
            self.assert_store_matches(source, path)
        self.run_cli(sources=sources, expect=0)
        self.assertEqual(self.server.writes() - writes, 3)

    def seed_pre_projection(self, path, sid, parts=3):
        state = json.loads(self.state_path.read_text(encoding="utf-8"))
        key, entry = next((k, e) for k, e in state["files"].items() if e["session_id"] == sid)
        entry.pop("projection_version", None)
        for part in range(1, parts + 1):
            sp = source_path("omp", sid, path, part)
            content = f"PREVIOUS_FULL_PAYLOAD_{part}"
            doc_id = self.server.seed(sp, content)
            entry["documents"][sp] = {"id": doc_id, "hash": hashlib.sha256(content.encode()).hexdigest()}
        self.state_path.write_text(json.dumps(state), encoding="utf-8")
        return key

    def test_selective_projection_backfill_retries_before_retiring_only_owned_parts(self):
        path = self.add_omp("old.jsonl", "projection-old", [("user", "BACKFILL_TASK"), ("assistant", "BACKFILL_OUTCOME")])
        other = self.add_omp("fresh.jsonl", "projection-fresh", [("user", "KEEP_COMPACT")])
        self.run_cli(expect=0)
        key = self.seed_pre_projection(path, "projection-old")
        old_parts = self.session_paths("omp", "projection-old")
        foreign_sp = source_path("omp", "projection-old", path, 99)
        foreign_id = self.server.seed(foreign_sp)
        source_snapshot = (path.read_bytes(), path.stat().st_mtime_ns)
        other_snapshot = dict(self.stored_doc("omp", "projection-fresh", other))
        self.server.fault = lambda m, p, b: 413 if (m, p) == ("POST", "/api/v1/write") else None
        start = len(self.server.requests)
        _, report = self.run_cli(expect=1)
        self.assertEqual(report["totals"]["changed"], 1)
        self.assertEqual(report["totals"]["skipped"], 1)
        self.assertFalse(any(m == "DELETE" for m, _ in self.server.requests[start:]))
        self.assertEqual(self.stored_content("omp", "projection-old", path), "PREVIOUS_FULL_PAYLOAD_1")
        failed = json.loads(self.state_path.read_text(encoding="utf-8"))["files"][key]
        self.assertEqual(failed["size"], -1)
        self.assertNotEqual(failed["projection_version"], SYNC.PROJECTION_VERSION)
        self.server.fault = None
        start = len(self.server.requests)
        _, report = self.run_cli(expect=0)
        mutations = [(m, p) for m, p in self.server.requests[start:] if m in ("POST", "DELETE")]
        self.assertEqual(mutations[0], ("POST", "/api/v1/write"))
        self.assertEqual(report["totals"]["written"], 1)
        self.assertEqual(report["totals"]["deleted"], len(old_parts) - 1)
        self.assertIn("BACKFILL_OUTCOME", self.stored_content("omp", "projection-old", path))
        self.assertEqual(self.session_paths("omp", "projection-old"), [old_parts[0], foreign_sp])
        self.assertEqual(self.server.docs[(WS, foreign_sp)]["id"], foreign_id)
        self.assertEqual(self.stored_doc("omp", "projection-fresh", other), other_snapshot)
        self.assertEqual((path.read_bytes(), path.stat().st_mtime_ns), source_snapshot)
        success = json.loads(self.state_path.read_text(encoding="utf-8"))["files"][key]
        self.assertEqual(success["projection_version"], SYNC.PROJECTION_VERSION)
        self.assertEqual(success["size"], path.stat().st_size)
        writes = self.server.writes()
        self.run_cli(expect=0)
        self.assertEqual(self.server.writes(), writes)

    def test_rejected_old_payload_is_replaced_before_its_surplus_parts_are_removed(self):
        path = self.add_omp("excluded.jsonl", "excluded", [
            ("user", "# AGENTS.md instructions for /private\nSYNTHETIC_SECRET"),
            ("assistant", "```text\nFILE_SECRET\n```"),
        ])
        self.run_cli(expect=0)
        self.assertEqual(self.session_paths("omp", "excluded"), [])
        self.seed_pre_projection(path, "excluded")
        self.server.fault = lambda m, p, b: 503 if (m, p) == ("POST", "/api/v1/write") else None
        self.run_cli(expect=1)
        self.assertEqual(len(self.session_paths("omp", "excluded")), 3)
        self.assertEqual(self.stored_content("omp", "excluded", path), "PREVIOUS_FULL_PAYLOAD_1")
        self.server.fault = None
        self.run_cli(expect=0)
        self.assertEqual(self.session_paths("omp", "excluded"), [source_path("omp", "excluded", path)])
        content = self.stored_content("omp", "excluded", path)
        self.assertIn("No indexable task or outcome remained after filtering", content)
        for secret in ("SYNTHETIC_SECRET", "FILE_SECRET", "PREVIOUS_FULL_PAYLOAD"):
            self.assertNotIn(secret, content)


class FailureAndShrinkTests(CliCase):
    def big_messages(self, tag, n=3, size=250_000):
        return [("user" if i % 2 == 0 else "assistant", f"{tag}{i} " + "a" * size) for i in range(n)]

    def seed_old_parts(self, path, sid):
        """Model an existing pre-projection transcript using only disposable state."""
        state = json.loads(self.state_path.read_text(encoding="utf-8"))
        entry = next(e for e in state["files"].values() if e["session_id"] == sid)
        entry.pop("projection_version", None)
        for number in range(1, 5):
            sp = source_path("omp", sid, path, number)
            raw = f"OLD_RAW_TRANSCRIPT_PART_{number}"
            doc_id = self.server.seed(sp, raw)
            entry["documents"][sp] = {"id": doc_id, "hash": hashlib.sha256(raw.encode()).hexdigest()}
        self.state_path.write_text(json.dumps(state), encoding="utf-8")

    def test_failed_writes_do_not_checkpoint_and_the_next_pass_retries(self):
        path = self.add_omp("s.jsonl", "fail-1", [("user", "FAIL_TEXT")])
        self.server.fault = lambda m, p, b: 500 if (m, p) == ("POST", "/api/v1/write") else None
        proc, stats = self.run_cli()
        self.assertNotEqual(proc.returncode, 0)
        self.assertGreater(stats["totals"]["errors"], 0)
        self.assertTrue(stats["errors"])
        self.assertEqual(self.server.docs, {})

        self.server.fault = None
        self.run_cli(expect=0)
        self.assert_store_matches("omp", path)
        writes = self.server.writes()
        self.run_cli(expect=0)
        self.assertEqual(self.server.writes(), writes)

    def test_failure_midway_through_parts_retries_until_every_part_is_stored(self):
        path = write_jsonl(self.tmp / "pi" / "big.jsonl", omp_records("mid-1", self.big_messages("MID")))
        sources = [{"type": "pi", "path": str(path.parent)}]
        calls = {"n": 0}

        def fault(method, p, body):
            if (method, p) == ("POST", "/api/v1/write"):
                calls["n"] += 1
                if calls["n"] == 2:
                    return 503
            return None

        self.server.fault = fault
        proc, _ = self.run_cli(sources=sources)
        self.assertNotEqual(proc.returncode, 0)
        expected = SYNC.make_documents("pi", path, SYNC.parse_session("pi", path), WS)
        self.assertGreater(len(expected), 2)
        self.assertLess(len(self.session_paths("pi", "mid-1")), len(expected))

        self.run_cli(sources=sources, expect=0)
        self.assert_store_matches("pi", path)

    def test_one_failing_transcript_does_not_block_or_checkpoint_others(self):
        good = self.add_omp("good.jsonl", "iso-good", [("user", "ISO_GOOD")])
        bad = self.add_omp("bad.jsonl", "iso-bad", [("user", "ISO_BAD")])
        self.server.fault = lambda m, p, b: 500 if m == "POST" and p == "/api/v1/write" and b.get("source_path", "").startswith("session://omp/iso-bad/") else None
        proc, stats = self.run_cli()
        self.assertNotEqual(proc.returncode, 0)
        self.assertEqual(len(stats["errors"]), 1)
        self.assert_store_matches("omp", good)
        self.assertEqual(self.session_paths("omp", "iso-bad"), [])

        self.server.fault = None
        writes = self.server.writes()
        self.run_cli(expect=0)
        self.assert_store_matches("omp", bad)
        self.assertEqual(self.server.writes() - writes, 1, "the already-checkpointed transcript must not be rewritten")

    def test_shrinking_transcript_deletes_only_owned_surplus_parts(self):
        path = self.add_omp("shrink.jsonl", "shr-1", self.big_messages("SHR"))
        keep = self.add_omp("neighbor.jsonl", "shr-neighbor", self.big_messages("NEI", n=2))
        self.run_cli(expect=0)
        self.seed_old_parts(path, "shr-1")
        old_parts = self.session_paths("omp", "shr-1")
        neighbor_parts = self.session_paths("omp", "shr-neighbor")
        self.assertGreaterEqual(len(old_parts), 3)
        part1_id = self.server.docs[(WS, old_parts[0])]["id"]

        foreign = [
            "session://omp/shr-1/part/000099",
            "session://pi/shr-1/part/000002",
            "memory://notes/shr-1.md",
        ]
        foreign_ids = {p: self.server.seed(p) for p in foreign}
        other_ws_part = self.server.seed(old_parts[1], ws=OTHER_WS)

        write_jsonl(path, omp_records("shr-1", [("user", "SHR_SMALL_NOW")]))
        _, stats = self.run_cli(expect=0)
        self.assertEqual(stats["totals"]["deleted"], len(old_parts) - 1)
        for stale in old_parts[1:]:
            self.assertNotIn((WS, stale), self.server.docs, f"owned surplus part {stale} survived")
        self.assertEqual(self.server.docs[(WS, old_parts[0])]["id"], part1_id)
        self.assertIn("SHR_SMALL_NOW", self.server.docs[(WS, old_parts[0])]["content"])
        self.assertNotIn("SHR0", self.server.docs[(WS, old_parts[0])]["content"])
        self.assertEqual(self.session_paths("omp", "shr-neighbor"), neighbor_parts)
        self.assert_store_matches("omp", keep)
        for p, doc_id in foreign_ids.items():
            self.assertEqual(self.server.docs[(WS, p)]["id"], doc_id, f"foreign document {p} was touched")
        self.assertEqual(self.server.docs[(OTHER_WS, old_parts[1])]["id"], other_ws_part)

    def test_failed_stale_delete_stays_retryable(self):
        path = self.add_omp("shrink.jsonl", "del-1", self.big_messages("DEL"))
        self.run_cli(expect=0)
        self.seed_old_parts(path, "del-1")
        old_parts = self.session_paths("omp", "del-1")
        self.assertGreaterEqual(len(old_parts), 3)

        write_jsonl(path, omp_records("del-1", [("user", "DEL_SMALL_NOW")]))
        self.server.fault = lambda m, p, b: 500 if m == "DELETE" else None
        proc, stats = self.run_cli()
        self.assertNotEqual(proc.returncode, 0)
        self.assertGreater(stats["totals"]["errors"], 0)
        self.assertEqual(self.session_paths("omp", "del-1"), old_parts)

        self.server.fault = None
        self.run_cli(expect=0)
        self.assertEqual(self.session_paths("omp", "del-1"), old_parts[:1])
        self.assert_store_matches("omp", path)
        mutations = self.server.mutations()
        self.run_cli(expect=0)
        self.assertEqual(self.server.mutations(), mutations)

    def test_removed_transcript_leaves_indexed_content_alone(self):
        path = self.add_omp("gone.jsonl", "gone-1", [("user", "GONE_TEXT")])
        self.run_cli(expect=0)
        parts = self.session_paths("omp", "gone-1")
        path.unlink()
        self.run_cli(expect=0)
        self.assertEqual(self.session_paths("omp", "gone-1"), parts)
        self.assertFalse([r for r in self.server.requests if r[0] == "DELETE"])


def stat_mode(path: pathlib.Path) -> int:
    return path.stat().st_mode & 0o777


if __name__ == "__main__":
    unittest.main()
