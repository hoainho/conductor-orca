import contextlib
import io
import json
import os
import pathlib
import resource
import shutil
import subprocess
import sys
import uuid

from conductor_orca import ledger as toolkit
from tests import test_nanobrain_session_sync as fixtures


def launch(checkpoint_id, dispatch, **fields):
    return dict(company="personal", dispatch_event="dispatch", checkpoint_id=checkpoint_id,
                item=393, role="implement", outcome="pending", task="task-fixture", dispatch=dispatch,
                model_actual="unknown", model_launched="fixture-model", ts=fixtures.ts(0), **fields)


def result(dispatch, **fields):
    return {"company": "personal", "dispatch": dispatch, "dispatch_event": "result", "event_type": "verdict",
            "outcome": "send_back", "ts": fixtures.ts(2), "completed_at": fixtures.ts(1),
            "result_evidence": "test:fixture", **fields}


def valid_result(dispatch, **fields):
    return result(dispatch, **{"run_status": "succeeded", "dispatch_status": "completed", **fields})


class ConductorCase(fixtures.CliCase):
    def setUp(self):
        super().setUp()
        self.root = self.home / ".conductor"
        self.checkpoints = self.root / "checkpoints"
        self.checkpoints.mkdir(parents=True)
        self.ledger = self.root / "orca-ledger.jsonl"
        self.conductor = {"type": "conductor", "path": str(self.root)}
        self.id = str(uuid.uuid4())
        self.note = self.checkpoints / f"{self.id}.md"
        self.key = f"session://conductor/{self.id}"

    def sync(self, *args, expect=0):
        return self.run_cli(*args, sources=[self.conductor], expect=expect)

    def doc(self, key=None):
        return self.server.docs[fixtures.WS, key or self.key]

    def test_handoff_uses_last_launch_and_only_its_own_latest_outcome(self):
        other = str(uuid.uuid4())
        rows = [launch(self.id, "dispatch-original"), valid_result("dispatch-original", outcome="accepted"),
                {**launch(self.id, "dispatch-new", lineage="work-fixture", retry_of="dispatch-original",
                          flags=["launch-flag"]), "dispatch_event": "handoff", "outcome": "accepted"},
                valid_result("dispatch-new", company="pixelforge", outcome="accepted"),
                {"company": "personal", "dispatch": "dispatch-new", "outcome": "accepted",
                 "event_type": "run", "harness": "omp", "exit": 0, "ts": fixtures.ts(1)},
                {**launch(other, "dispatch-historical"), "company": "pixelforge"},
                {"company": "pixelforge", "dispatch": "dispatch-historical", "outcome": "failed",
                 "ts": fixtures.ts(1)}]
        fixtures.write_jsonl(self.ledger, rows)
        self.note.write_text("Tóm tắt của ca thử bàn giao.\n", encoding="utf-8")
        self.sync()
        self.assertEqual(len(self.server.docs), 2)
        doc = self.doc()
        self.assertEqual(doc["content"].splitlines()[0], "Việc 393 · implement · chưa rõ · task-fixture")
        self.assertEqual(set(doc["tags"]), {"session_context", "conductor_run", "item:393", "company:personal",
                                           "outcome:unknown", "role:implement"})
        self.assertIn("fixture-model", doc["content"])
        self.assertIn("work-fixture", doc["content"])
        self.assertIn("dispatch-new", doc["content"])
        self.assertIn("dispatch-original", doc["content"])
        self.assertIn("launch-flag", doc["content"])
        self.assertIn("Tóm tắt của ca thử bàn giao.", doc["content"])
        self.assertIn("outcome:failed", self.doc(f"session://conductor/{other}")["tags"])

        fixtures.write_jsonl(self.ledger, rows + [valid_result("dispatch-new", outcome="failed"),
                              valid_result("dispatch-new", flags=["result-flag"]),
                              valid_result("dispatch-original", outcome="failed"),
                              valid_result("dispatch-new", outcome="pending")])
        _, report = self.sync()
        self.assertEqual(report["sources"][0]["malformed_lines"], 1)
        current = self.doc()
        self.assertEqual(self.server.writes(), 3)
        self.assertEqual(current["id"], doc["id"])
        self.assertEqual(current["content"].splitlines()[0], "Việc 393 · implement · send_back · task-fixture")
        self.assertIn("outcome:send_back", current["tags"])
        self.assertIn("result-flag", current["content"])
        for value in (fixtures.ts(0), fixtures.ts(1), "test:fixture"):
            self.assertIn(value, current["content"])

    def test_projection_removes_payload_and_preserves_middle_sha_and_pr(self):
        sha = "9f2be51c" * 5
        pr = "https://github.com/example/repo/pull/123"
        rows = [{**launch(self.id, "dispatch-projection"), "task": "task-fixture token=TASK_FIXTURE_SECRET"}]
        fixtures.write_jsonl(self.ledger, rows)
        self.note.write_text(
            "Mở đầu.\n```sh\nFENCED_FIXTURE_PAYLOAD\n```\n"
            "<tool_result>TOOL_FIXTURE_PAYLOAD</tool_result>\n"
            "password=NOTE_FIXTURE_SECRET\n"
            "https://fixture:USERINFO_FIXTURE_SECRET@example.test/path\n"
            + "công việc dài hơn. " * 200 + f"\ncommit {sha}\n[{pr}]({pr}?query=QUERY_FIXTURE_SECRET)\n"
            + "một dòng tóm tắt dài. " * 200 + "\nKết thúc.", encoding="utf-8")
        self.sync()
        body = self.doc()["content"]
        self.assertLessEqual(len(body.encode()), 2500)
        self.assertIn("Lời worker", body)
        for value in (sha, pr, "Mở đầu.", "Kết thúc."):
            self.assertIn(value, body)
        for value in ("FIXTURE_SECRET", "FIXTURE_PAYLOAD"):
            self.assertNotIn(value, body)

    def test_unsafe_checkpoints_and_malformed_rows_do_not_block_valid_launches(self):
        outside = self.root / "outside.md"
        outside.write_text("OUTSIDE_FIXTURE", encoding="utf-8")
        self.note.symlink_to(outside)
        shared, disallowed, missing_company = (str(uuid.uuid4()) for _ in range(3))
        for checkpoint_id in (shared, disallowed, missing_company):
            (self.checkpoints / f"{checkpoint_id}.md").write_text("PRIVATE_COMPANY_FIXTURE", encoding="utf-8")
        rows = [launch(self.id, "dispatch-symlink"), launch(shared, "dispatch-shared-allowed"),
                {**launch(shared.upper(), "dispatch-shared-denied"), "company": "playpark"},
                {**launch(disallowed, "dispatch-denied"), "company": "smartosc"},
                {k: v for k, v in launch(missing_company, "dispatch-no-company").items() if k != "company"},
                launch("../outside", "dispatch-traversal"), "not a row"]
        fixtures.write_jsonl(self.ledger, rows, tail="{BROKEN\n{BROKEN")
        _, report = self.sync()
        stats = report["sources"][0]
        self.assertEqual(stats["malformed_lines"], 3)
        self.assertEqual(stats["skipped_by_reason"]["company_not_allowed"], 2)
        self.assertEqual(stats["skipped_by_reason"]["company_missing"], 1)
        self.assertEqual(stats["skipped_by_reason"]["invalid_checkpoint_id"], 1)
        self.assertEqual(stats["skipped_by_reason"]["checkpoint_company_conflict"], 1)
        self.assertEqual(stats["skipped_by_reason"]["checkpoint_unsafe"], 1)
        self.assertEqual(self.server.paths(), [self.key])
        self.assertNotIn("Lời worker", self.doc()["content"])
        self.assertNotIn("OUTSIDE_FIXTURE", self.doc()["content"])

    def test_checkpoint_directory_symlink_has_header_only(self):
        self.checkpoints.rmdir()
        outside = self.tmp / "outside"
        outside.mkdir()
        (outside / self.note.name).write_text("OUTSIDE_FIXTURE", encoding="utf-8")
        self.checkpoints.symlink_to(outside, target_is_directory=True)
        fixtures.write_jsonl(self.ledger, [launch(self.id, "dispatch-symlink")])
        self.sync()
        self.assertNotIn("OUTSIDE_FIXTURE", self.doc()["content"])
        self.assertNotIn("Lời worker", self.doc()["content"])

    def test_checkpoint_updates_same_key_without_rewriting_unchanged_or_deleting_on_gap(self):
        row = launch(self.id, "dispatch-edit")
        fixtures.write_jsonl(self.ledger, [row])
        self.sync()
        original = self.doc()
        self.note.write_text("note A", encoding="utf-8")
        self.sync()
        check = self.note.stat()
        self.note.write_text("note B", encoding="utf-8")
        os.utime(self.note, ns=(check.st_atime_ns, check.st_mtime_ns))
        self.sync()
        self.assertIn("note B", self.doc()["content"])
        self.assertEqual(self.doc()["id"], original["id"])
        self.sync()
        self.assertEqual(self.server.writes(), 3)
        # A change to the source row must be noticed even when its visible fields match.
        fixtures.write_jsonl(self.ledger, [{**row, "attempt": 1}])
        self.sync()
        self.assertEqual(self.server.writes(), 4)
        self.ledger.unlink()
        self.sync()
        self.assertEqual(self.server.mutations(), 4)
        self.assertEqual(self.server.paths(), [self.key])

    def test_dry_run_only_reports_stats_and_old_receipts_still_skip(self):
        fixtures.write_jsonl(self.ledger, [launch(self.id, "dispatch-preview")])
        self.note.write_text("Visible fixture. password=NOTE_FIXTURE_SECRET", encoding="utf-8")
        fixtures.write_jsonl(self.omp_root / "old.jsonl", fixtures.omp_records("old", [("user", "Old fixture.")]))
        self.run_cli(expect=0)
        previous = self.state_path.read_bytes()
        sources = [self.conductor, {"type": "omp", "path": str(self.omp_root)}]
        proc, report = self.run_cli("--dry-run", "--only", "conductor", sources=sources, expect=0)
        self.assertEqual(len(report["sources"]), 1)
        stats = report["sources"][0]
        self.assertEqual(stats["documents"], 1)
        self.assertEqual(stats["secret_filtered_documents"], 1)
        self.assertEqual(stats["total_bytes"], stats["median_bytes"])
        self.assertGreater(stats["total_bytes"], 0)
        for value in ("Visible fixture", "NOTE_FIXTURE_SECRET", self.id, "dispatch-preview", "task-fixture"):
            self.assertNotIn(value, proc.stdout + proc.stderr)
        self.assertEqual(self.state_path.read_bytes(), previous)
        self.assertEqual(len(self.server.requests), 2)
        _, live = self.run_cli(sources=sources, expect=0)
        self.assertEqual(live["sources"][1]["skipped"], 1)
        self.assertEqual(self.server.writes(), 2)

    def test_only_labeled_hex_is_preserved_as_evidence(self):
        sha, digest, in_url = "9f2be51c" * 5, "0f1e2d3c" * 8, "edcba67890" * 4
        bare, unrelated, sensitive = "a1b2c3d4e5" * 4, "fedcba9876" * 4, "b4c3d2e1" * 8
        pad = "Công việc dài hơn. " * 200
        lines = [f"commit `{sha}`", f"sha256: {digest}", f"https://github.com/example/repo/commit/{in_url}",
                 bare, f"HEAD\n{unrelated}", f"HEAD {sensitive} (MY_API_TOKEN)", f"credential: {bare}",
                 f"private key: {sensitive}", f"mật khẩu là {bare}"]
        fixtures.write_jsonl(self.ledger, [launch(self.id, "dispatch-evidence")])
        self.note.write_text("\n".join(["Mở đầu.", pad, *lines, pad, "Kết thúc."]), encoding="utf-8")
        self.sync()
        content = self.doc()["content"]
        for value in (f"commit {sha}", f"sha256 {digest}", f"commit {in_url}", "Mở đầu.", "Kết thúc."):
            self.assertIn(value, content)
        for value in (bare, unrelated, sensitive):
            self.assertNotIn(value, content)

    def test_conductor_redacts_credentials_before_projection_limits(self):
        secret = "FakeValue042"
        lines = [f"X_API_TOKEN={secret}", f"DB_PASSWORD={secret}", f"X_SECRET_KEY: {secret}",
                 f"secret_override: 'two words {secret}'", f"private key: {secret}", f"mật khẩu là {secret}",
                 f"Bearer {secret}", f"Authorization: Basic another {secret}",
                 f"https://u:pw?x{secret}@example.test/path", f"ssh://u:pw#x{secret}@example.test/path",
                 f"git+ssh://{secret}@example.test/path", f"postgres://u:{secret}@example.test/db",
                 f"xoxb-{secret}", f"glpat-{secret}", f"AIza{secret}", f"hf_{secret}", f"lin_api_{secret}",
                 f"sk_live_{secret}", f"SG.{secret}.value", "npm_" + secret * 3,
                 f"prefix-eyJ{secret}.FixturePart.FixtureSignature"]
        row = {**launch(self.id, "dispatch-credentials"), "task": "x" * 185 + f" X_API_TOKEN={secret}"}
        fixtures.write_jsonl(self.ledger, [row])
        self.note.write_text("\n".join([*lines, "npm_config_userconfig"]), encoding="utf-8")
        proc, report = self.sync()
        self.assertEqual(report["sources"][0]["secret_filtered_documents"], 1)
        self.assertNotIn(secret, json.dumps(self.doc()) + proc.stdout + proc.stderr + self.state_path.read_text())
        self.assertNotIn("Basic", self.doc()["content"])
        self.assertIn("npm_config_userconfig", self.doc()["content"])

    def test_conductor_omits_prefixed_fences_and_media_paths(self):
        fixtures.write_jsonl(self.ledger, [launch(self.id, "dispatch-media")])
        self.note.write_text(
            "- ```sh\n  LIST_FIXTURE_PAYLOAD\n  ```\n"
            "> ~~~python\n> QUOTED_FIXTURE_PAYLOAD\n> ~~~\n"
            "xem /tmp/FIXTURE_IMAGE.png.\n[video](../media/FIXTURE_VIDEO.mp4)\n"
            "- Attached: C:\\tmp\\FIXTURE_AUDIO.wav\n"
            "[ảnh](<media/FIXTURE IMAGE.avif>)\n\"media/FIXTURE VIDEO.mkv\"\n"
            "log=/tmp/FIXTURE_TRANSCRIPT.jsonl\nKết thúc.\n", encoding="utf-8",
        )
        self.sync()
        content = self.doc()["content"]
        self.assertNotIn("FIXTURE_", content)
        self.assertEqual(content.count("[tệp đính kèm]"), 5)
        self.assertIn("Kết thúc.", content)

    def toolkit_outcomes(self):
        with self.ledger.open("rb") as handle, contextlib.redirect_stderr(io.StringIO()):
            return {(row["company"], row["dispatch"]): row["outcome"]
                    for _, row in toolkit.dispatch_records(handle) if row.get("dispatch") and toolkit.final_outcome(row)}

    def test_conductor_outcomes_match_toolkit_reviewer_matrix(self):
        def old(dispatch, outcome="accepted", **fields):
            return {"company": "personal", "dispatch": dispatch, "outcome": outcome, "ts": fixtures.ts(3), **fields}

        r = valid_result
        options = [
            ("accepted then send_back", lambda a, b: [r(b, outcome="accepted"), r(b)]),
            ("replacement", lambda a, b: [r(b), r(b, outcome="accepted", replaces_line=2)]),
            ("handoff after send_back", lambda a, b: [r(a)]),
            ("handoff after accepted", lambda a, b: [r(a, outcome="accepted")]),
            ("two handoffs", lambda a, b: [r(a, outcome="failed"), r(b, outcome="accepted")]),
            ("old result arrives late", lambda a, b: [r(b), r(a, outcome="accepted")]),
            ("explicit exit run", lambda a, b: [old(b, harness="omp", exit=0, event_type="run")]),
            ("default exit run", lambda a, b: [old(b, harness="omp", exit=0)]),
            ("exit after result", lambda a, b: [r(b), old(b, harness="omp", exit=0)]),
            ("quota run", lambda a, b: [old(b, "failed", run_status="quota")]),
            ("quota after result", lambda a, b: [r(b, outcome="accepted"), old(b, "failed", run_status="quota")]),
            ("historical result", lambda a, b: [old(b, "send_back")]),
            ("result before launch", lambda a, b: [r(b)]),
            ("launch says accepted", lambda a, b: []),
            ("update after result", lambda a, b: [old(b), old(b, "send_back", event_type="update")]),
            ("update only", lambda a, b: [old(b, event_type="update")]),
            ("bad result after send_back", lambda a, b: [r(b), result(b, outcome="accepted")]),
            ("bad result only", lambda a, b: [result(b, outcome="accepted")]),
            ("missing timestamp", lambda a, b: [r(b), {k: v for k, v in old(b).items() if k != "ts"}]),
            ("pending", lambda a, b: [r(b), r(b, outcome="pending")]),
            ("partial tail", lambda a, b: [r(b)]),
            ("wrong case", lambda a, b: [r(b, outcome="Accepted")]),
            ("other company", lambda a, b: [r(b, outcome="accepted", company="pixelforge")]),
        ]
        rows, cases = [], []
        for i, (name, make_results) in enumerate(options):
            checkpoint_id = str(uuid.uuid4())
            a, b = f"ctx_{i}_a", f"ctx_{i}_b"
            opening = launch(checkpoint_id, b)
            terminal = make_results(a, b)
            if name.startswith("handoff") or name in ("two handoffs", "old result arrives late"):
                rows.append(launch(checkpoint_id, a))
                if name == "two handoffs":
                    rows.append({**opening, "dispatch": b + "_mid", "dispatch_event": "handoff", "retry_of": a})
                opening.update(dispatch_event="handoff", retry_of=a)
            if name == "launch says accepted":
                opening["outcome"] = "accepted"
            rows.extend([*terminal, opening] if name == "result before launch" else [opening, *terminal])
            cases.append((name, checkpoint_id, b))
        fixtures.write_jsonl(self.ledger, rows, tail='{"dispatch_event":"result","outc')
        expected = self.toolkit_outcomes()
        self.sync()
        for name, checkpoint_id, dispatch in cases:
            with self.subTest(name=name):
                outcome = expected.get(("personal", dispatch), "unknown")
                self.assertIn(f"outcome:{outcome}", self.doc(f"session://conductor/{checkpoint_id}")["tags"])

    def test_absolute_cli_matches_toolkit_for_ledger_append_update(self):
        repo = fixtures.SCRIPT.parents[1]
        policy = self.tmp / "policy"
        shutil.copytree(repo / "tests/fixtures/policy", policy)
        env = {**os.environ, "HOME": str(self.home), "POLICY_DIR": str(policy),
               "OMP_CONFIG": str(repo / "tests/fixtures/omp.yml"), "ORCA_LEDGER": str(self.ledger)}
        for args in (("init", "-q"), ("add", "-A"),
                     ("-c", "user.name=Fixture", "-c", "user.email=fixture@example.test", "commit", "-qm", "fixture")):
            subprocess.run(["git", "-C", str(policy), *args], check=True, capture_output=True, env=env)
        dispatch = "ctx_cli"
        fixtures.write_jsonl(self.ledger, [launch(self.id, dispatch)])
        common = dict(company="personal", dispatch=dispatch, item=393, role="implement",
                      provider="p", model_requested="m", model_actual="m", attempt=1, ts=fixtures.ts(3))
        for fields, status in [(dict(outcome="accepted"), 0),
                               (dict(outcome="send_back", event_type="update"), 0),
                               (dict(outcome="accepted", event_type="verdict", dispatch_event="result"), 2)]:
            proc = subprocess.run([sys.executable, str(repo / "bin/ledger-append")], env=env, capture_output=True,
                                  text=True, input=json.dumps({**common, **fields, "run_id": str(uuid.uuid4())}))
            self.assertEqual(proc.returncode, status, proc.stderr)
        self.sync()
        self.assertEqual(self.toolkit_outcomes()[("personal", dispatch)], "send_back")
        self.assertIn("outcome:send_back", self.doc()["tags"])

    def test_conductor_never_reads_oversized_checkpoints(self):
        fixtures.write_jsonl(self.ledger, [launch(self.id, "dispatch-large-note")])
        cap = 256 * 1024
        self.note.write_bytes(b"BODY_FIXTURE\n".ljust(cap, b"x"))
        self.sync()
        content = self.doc()["content"]
        self.assertIn("BODY_FIXTURE", content)
        header = content.split("\n\n", 1)[0]
        with self.note.open("ab") as note:
            note.write(b"\nBODY_FIXTURE")
        self.note.chmod(0)  # Opening the file would fail.
        for expected_writes in (1, 0):
            _, report = self.sync()
            stats = report["sources"][0]
            self.assertEqual(stats["written"], expected_writes)
            self.assertEqual(stats["checkpoint_truncated"], 1)
        self.assertEqual(self.doc()["content"], header + "\n\nGhi chú quá lớn, đọc tệp checkpoint trên máy")

    def test_conductor_redaction_time_is_bounded_at_checkpoint_cap(self):
        fixtures.write_jsonl(self.ledger, [launch(self.id, "dispatch-slow-note")])
        for unit in ("token_", "key-", "aToken", "![", "![]("):
            with self.subTest(unit=unit):
                self.note.write_text((unit * (256 * 1024))[:256 * 1024], encoding="utf-8")
                config = {"base_url": self.server.url, "workspace": fixtures.WS,
                          "state_path": str(self.state_path), "sources": [self.conductor]}
                self.config_path.write_text(json.dumps(config), encoding="utf-8")
                before = resource.getrusage(resource.RUSAGE_CHILDREN).ru_utime
                try:
                    proc = subprocess.run([sys.executable, str(fixtures.SCRIPT), "--config", str(self.config_path)],
                                          capture_output=True, timeout=30)
                except subprocess.TimeoutExpired:
                    self.fail("redaction did not finish")
                self.assertEqual(proc.returncode, 0, proc.stderr)
                # CPU time, so a loaded machine cannot fail the test.
                self.assertLess(resource.getrusage(resource.RUSAGE_CHILDREN).ru_utime - before, 5)

    def test_missing_toolkit_only_fails_conductor_source(self):
        script = self.tmp / "alone" / "session_sync.py"
        script.parent.mkdir()
        shutil.copy(fixtures.SCRIPT, script)
        fixtures.write_jsonl(self.ledger, [launch(self.id, "dispatch-alone")])
        fixtures.write_jsonl(self.omp_root / "s.jsonl", fixtures.omp_records("alone", [("user", "Omp fixture.")]))
        config = {"base_url": self.server.url, "workspace": fixtures.WS, "state_path": str(self.state_path),
                  "sources": [self.conductor, {"type": "omp", "path": str(self.omp_root)}]}
        self.config_path.write_text(json.dumps(config), encoding="utf-8")
        proc = subprocess.run([sys.executable, "-I", str(script), "--config", str(self.config_path)],
                              capture_output=True, text=True, timeout=60)
        self.assertEqual(proc.returncode, 1, proc.stderr)
        errors = json.loads(proc.stdout)["errors"]
        self.assertEqual([error["source"] for error in errors], ["conductor"])
        self.assertIn("conductor_orca", errors[0]["error"])
        self.assertEqual(len(self.server.docs), 1)

    def project(self, line):
        return fixtures.SYNC._conductor_text(line, [])

    def test_conductor_redacts_label_and_url_variants(self):
        secret = "FakeValue042"
        for line in (f"curl -xhttp://u:{secret}@proxy.test:80", f"-https://u:{secret}@h.test/x",
                     f"xem...https://u:{secret}@h.test/x", f"Authorization: Bearer\n{secret}",
                     f"> Authorization: Bearer\n> {secret}\ncommit " + "a" * 40,
                     f"**Token:** {secret}", f"**API_TOKEN**: `{secret}`", f"`token`: {secret}",
                     f"| API_TOKEN | {secret} |", f"| `password` | `{secret}` |", f"|x|token|{secret}|",
                     f"apiToken: {secret}", f'{{"dbPassword":"{secret}"}}', f"APIToken={secret}",
                     f"passwd: {secret}", f"DB_PASSWD={secret}", f"cli --token {secret}", f"cli --api-key '{secret} b'",
                     f'{{\\"api_token\\":\\"two {secret}\\"}}', f'{{\\"password\\":\\"a\\\\\\"b {secret}\\"}}',
                     f'{{"password":"a, \\" {secret}"}}'):
            with self.subTest(line=line):
                self.assertNotIn(secret, self.project(line))

    def test_conductor_password_words_veto_hashes(self):
        for word in ("passwd", "passphrase", "apiToken"):
            for value in ("a1b2c3d4e5" * 4, "0f1e2d3c" * 8):
                with self.subTest(word=word):
                    self.assertNotIn(value, self.project(f"{word} sha: {value}"))
        line = f"12 ca pass, HEAD {'a1b2c3d4e5' * 4}"
        self.assertEqual(self.project(line), line)

    def test_conductor_redacts_short_numbers_after_password_labels(self):
        for label in ("password: ", "DB_PASSWORD=", "**Password:** ", "passwd: ", "passphrase: ", "mật khẩu: ", "mật khẩu là ",
                      "khóa: ", "khóa là ", "credential: ", "Authorization: ", "password:\n", "password_key: ",
                      "| password | ", "--password ", "Bearer "):
            with self.subTest(label=label):
                self.assertNotIn("123456", self.project(label + "123456"))

    def test_conductor_keeps_short_status_values(self):
        for line in ("token: 12000", "Quét secret: 0 lỗi", "test_secret_key: ok", "secret: không", "password: none",
                     "test_token=pass, 12 ca", "**Token:** 12000.", "| secret | 0 |", "tokens: 5000", "key: 3", "API_TOKEN=\"42\"", "--token 5", "token:\n12000", '{"token": 999999}',
                     "$API_TOKEN | grep x", "| token | | trống |"):
            with self.subTest(line=line):
                self.assertEqual(self.project(line), line)
        for value in ("1234567", "12000abc", "okFakeValue", "passFakeValue", "nonesuch"):
            with self.subTest(value=value):
                self.assertNotIn(value, self.project(f"token: {value}"))

    def test_conductor_ledger_terminators_do_not_change_identity(self):
        dispatch = "dispatch-terminators"
        for row in (launch(self.id, dispatch), valid_result(dispatch)):
            with self.subTest(event=row["dispatch_event"]):
                data = self.ledger.read_bytes() if self.ledger.exists() else b""
                raw = data + json.dumps(row).encode()
                self.ledger.write_bytes(raw)
                self.sync()
                for ending in (b"\n", b"\r\n"):
                    self.ledger.write_bytes(raw + ending)
                    _, report = self.sync()
                    self.assertEqual(report["sources"][0]["written"], 0)
