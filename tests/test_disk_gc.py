import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import unittest
import uuid
from datetime import datetime, timedelta, timezone

BIN = Path(__file__).resolve().parents[1] / "bin" / "disk-gc"
FAKE_ORCA = '''
import json, os, pathlib, subprocess, sys

argv = sys.argv[1:]
offset = 3 if argv[:3] == ["bot", "item", "show"] else 2
assert argv[offset:offset+2] == ["--environment", "local"] and "--json" in argv
assert "ORCA_TERMINAL_HANDLE" not in os.environ and "ORCA_AGENT_SESSION_ID" not in os.environ
assert os.environ["GIT_ALLOW_PROTOCOL"] == "none"
home = pathlib.Path.home()
state = json.loads((home / "fixture.json").read_text())
with (home / "orca.calls").open("a") as f:
    f.write(json.dumps(argv) + "\\n")
if argv[:2] == ["worktree", "ps"]:
    rows = state["worktrees"]
    if sum(json.loads(line)[:2] == argv[:2] for line in (home / "orca.calls").read_text().splitlines()) > 1:
        for row in rows:
            row.update(state.get("late_rows", {}).get(row["path"], {}))
        for path in state.get("late_files", []):
            pathlib.Path(path).touch()
    value = dict(worktrees=rows, totalCount=len(rows), truncated=state.get("truncated", False), hostScope={"hostIds":["local"]})
elif argv[:2] == ["automations", "list"]:
    rows = state.get("automations", [])
    if sum(json.loads(line)[:2] == argv[:2] for line in (home / "orca.calls").read_text().splitlines()) > 1:
        rows.extend(state.get("late_automations", []))
    value = dict(automations=rows, items=[{} for _ in rows])
elif argv[:2] == ["orchestration", "worker-show"]:
    dispatch = argv[argv.index("--dispatch") + 1]
    if dispatch not in state["dispatches"]:
        sys.exit(1)
    value = state["dispatches"][dispatch]
    matches = [args for line in (home / "orca.calls").read_text().splitlines()
               if (args := json.loads(line))[:2] == argv[:2] and dispatch in args]
    if len(matches) == 2 and (path := state.get("replace_at_apply")):
        path = pathlib.Path(path)
        assert path.is_relative_to(home / ".conductor" / "claude-dispatch")
        path.with_suffix(".new").write_bytes(b"\\0other")
        path.with_suffix(".new").replace(path)
elif argv[:3] == ["bot", "item", "show"]:
    number = int(argv[5])
    key = str(number)
    status = state["items"].get(key)
    if not status:
        sys.exit(1)
    if sum(json.loads(line)[:6] == argv[:6] for line in (home / "orca.calls").read_text().splitlines()) > 1:
        status = state.get("late_items", {}).get(key, status)
    value = {"item": {"number": number, "status": status}}
elif argv[:2] == ["worktree", "rm"]:
    assert "--delete-branch" not in argv and "--run-hooks" not in argv
    wt_id = argv[argv.index("--worktree") + 1].removeprefix("id:")
    row = next(r for r in state["worktrees"] if r["worktreeId"] == wt_id)
    path = pathlib.Path(row["path"])
    assert path.is_relative_to(home / "orca" / "workspaces")
    flags = ["--force"] if "--force" in argv else []
    subprocess.run(["git", "-C", home / "origin", "worktree", "remove", *flags, path], check=True)
    value = {"removed": True}
else:
    raise AssertionError(argv)
print(json.dumps({"ok": True, "result": value}))
'''
FAKE_DOCKER = '''
import json, pathlib, sys

args = sys.argv[1:]
state = json.loads((pathlib.Path.home() / "fixture.json").read_text())
if args[:2] == ["context", "inspect"]:
    print(json.dumps("unix:///fixture-only"))
elif args == ["ps", "-aq", "--no-trunc"]:
    if state.get("docker_error"):
        sys.exit(1)
    print("\\n".join(state.get("containers", {})))
elif args[:6] == ["inspect", "--type", "container", "--format", "{{json .Mounts}}", next(iter(state["containers"]))]:
    for container_id in args[5:]:
        print(json.dumps(state["containers"][container_id]))
else:
    raise AssertionError(args)
'''


class DiskGcTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.home = Path(folder.name).resolve()
        self.root = self.home / "orca" / "workspaces"
        self.root.mkdir(parents=True)
        self.origin = self.home / "origin"
        self.ledger = self.home / ".conductor" / "orca-ledger.jsonl"
        self.allowlist = self.put(".conductor/protected-worktrees.txt", "# fixture\n")
        self.state = {"worktrees": [], "dispatches": {}, "items": {"101": "done"}}
        self.old_ms = int((time.time() - 5 * 86400) * 1000)
        fake_orca = self.put("fake-bin/orca", f"#!{sys.executable}\n" + FAKE_ORCA)
        fake_docker = self.put("fake-bin/docker", f"#!{sys.executable}\n" + FAKE_DOCKER)
        fake_orca.chmod(0o700)
        fake_docker.chmod(0o700)
        self.env = {**os.environ, "HOME": str(self.home), "PATH": str(fake_orca.parent) + os.pathsep + os.environ["PATH"],
                    "ORCA": str(fake_orca), "ORCA_TERMINAL_HANDLE": "not-a-real-handle",
                    "ORCA_AGENT_SESSION_ID": "not-a-real-agent", "ORCA_LEDGER": str(self.ledger),
                    "POLICY_DIR": str(self.home / "policy"), "OMP_CONFIG": str(self.home / "no-omp-config.yml"),
                    "GIT_ALLOW_PROTOCOL": "none", "GIT_CONFIG_NOSYSTEM": "1", "GIT_CONFIG_GLOBAL": str(self.home / "gitconfig"),
                    "GIT_AUTHOR_NAME": "Fixture", "GIT_AUTHOR_EMAIL": "fixture@example.invalid",
                    "GIT_COMMITTER_NAME": "Fixture", "GIT_COMMITTER_EMAIL": "fixture@example.invalid"}
        self.env.pop("DOCKER_HOST", None)
        self.env.pop("DOCKER_CONTEXT", None)

    def put(self, path, value):
        path = self.home / path
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(value.encode() if isinstance(value, str) else value)
        return path

    def git(self, *args, cwd=None):
        return subprocess.run(["git", *args], cwd=self.origin if cwd is None else cwd,
                              env=self.env, capture_output=True, text=True, check=True).stdout.strip()

    def init_git(self):
        self.git("init", "-q", "-b", "main", self.origin, cwd=self.home)
        self.put("origin/code.txt", "real data\n")
        self.put("origin/.gitignore", "node_modules/\nprivate-local.txt\n")
        self.git("add", "code.txt", ".gitignore")
        self.git("commit", "-qm", "fixture base")
        self.git("update-ref", "refs/remotes/origin/main", "HEAD")

    def worktree(self, name, *, repo="repo", registered=True, **override):
        path = self.root / repo / name
        self.git("worktree", "add", "-qb", name.replace(" ", "-"), path)
        if registered:
            self.state["worktrees"].append(dict(path=str(path), hostId="local", workspaceKind="git", repoId=repo,
                worktreeId=f"{repo}::{path}", worktreeInstanceId=name, isPinned=False, isMainWorktree=False, status="inactive",
                isActive=False, terminalVerdict="none", liveTerminalCount=0, unverifiableTerminalCount=0,
                agents=[], lastActivityAt=self.old_ms, bot="fixture") | override)
        return path

    def run_gc(self, *args, status=0):
        self.put("fixture.json", json.dumps(self.state))
        self.put("orca.calls", "")
        result = subprocess.run([BIN, *args], cwd=self.home, env=self.env, capture_output=True, text=True, timeout=35)
        self.assertEqual(result.returncode, status, result.stdout + result.stderr)
        self.assertIn("bỏ qua", result.stderr)
        payload = json.loads(result.stdout)
        return payload, [json.loads(l) for l in (self.home / "orca.calls").read_text().splitlines()]

    def scratch(self, name, *dispatches, hook=True, item=101, launched=True):
        context = str(uuid.uuid5(uuid.NAMESPACE_OID, name))
        folder = self.home / ".conductor" / "claude-dispatch" / context
        for rel in ("run.json", "scope.json", "scratch/scope.json", "scratch/run.json"):
            self.put(folder / rel, b"\0metadata")
        self.put(folder / "scratch/media", b"\0media")
        with self.ledger.open("a") as handle:
            for i, dispatch in enumerate(dispatches):
                row = dict(checkpoint_id=context, dispatch=dispatch,
                           dispatch_event=("handoff" if i else "dispatch") if launched else "result",
                           item=item, bot="nho", company="fixture", ts="2026-10-01T00:00:00Z")
                if not i and hook:
                    row["hook_context_id"] = context
                handle.write(json.dumps(row) + "\n")
        return folder / "scratch"

    def report_scratch(self):
        data, _ = self.run_gc("scratch")
        return {Path(row["path"]): row for row in data["items"]}

    def approve(self, *rows):
        return self.put("approved.tsv", "".join(f"{row['path']}\t{row['sha256']}\n" for row in rows))

    def assert_apply_refused(self, reason, *kept, approval=None):
        args = ("--approve-file", approval) if approval is not None else ()
        result, _ = self.run_gc("scratch", "--apply", *args, status=1)
        self.assertTrue(any(reason in error for error in result["errors"]), result)
        self.assertEqual(result["summary"]["removed"], 0)
        self.assertEqual(result["summary"]["removed_files"], 0)
        self.assertEqual(result["summary"]["removed_bytes"], 0)
        for path in kept:
            self.assertTrue((path / "media").is_file(), path)

    def dispatch(self, dispatch, *, days=5, state="succeeded", status="completed", liveness="exited"):
        self.state["dispatches"][dispatch] = {
            "dispatch": {"id": dispatch, "hostScope": {"kind": "local"}, "status": status,
                         "completedAt": (datetime.now(timezone.utc) - timedelta(days=days)).isoformat()},
            "worker": {"dispatchId": dispatch, "state": state},
            "projection": {"liveness": {"verdict": liveness}},
        }

    def audit_rows(self):
        return [row for line in self.ledger.read_text().splitlines()
                if (row := json.loads(line)).get("maintenance_event") == "disk_gc"]

    def test_scratch_report_and_apply_only_reclaim_old_confirmed_scratch(self):
        old = self.scratch("old", "ctx_ended")
        also_eligible = self.scratch("not-approved", "ctx_not_approved")
        live = self.scratch("retry-live", "ctx_retry_predecessor", "ctx_running")
        recent = self.scratch("recent", "ctx_recent")
        lost = self.scratch("lost", "ctx_lost")
        unknown = self.scratch("unknown", "ctx_unknown")
        unproven = self.scratch("no-launch", "ctx_ended", hook=False, launched=False)
        for path, data in [(old / "proof-no-extension", "bằng chứng nhỏ\n"), (old / "large.txt", b"a" * 1_000_000),
                           (old / "nested" / "spoof.txt", b"\0\0binary"), (old / "small.txt", b"a" * 999_999)]:
            self.put(path, data)
        outside = self.put("outside/keep", b"\0outside scratch")
        (old / "external").symlink_to(outside.parent, target_is_directory=True)
        self.dispatch("ctx_ended")
        self.dispatch("ctx_not_approved")
        self.dispatch("ctx_retry_predecessor")
        self.dispatch("ctx_running", state="ready", status="dispatched", liveness="live")
        self.dispatch("ctx_recent", days=1.5)
        self.dispatch("ctx_unknown", liveness="unverifiable")
        report, _ = self.run_gc("scratch")
        rows = {r["path"]: r for r in report["items"]}
        self.assertEqual(rows[str(old)]["files"], 3)
        self.assertEqual(rows[str(recent)]["reason"], "recent")
        self.assertEqual(rows[str(unproven)]["reason"], "dispatch-mapping-unverified")
        self.assertEqual(rows[str(live)]["reason"], "dispatch-not-proven-exited")
        self.assertEqual(rows[str(unknown)]["reason"], "dispatch-not-proven-exited")
        self.assertEqual(rows[str(lost)]["files"], 1)
        self.assertTrue((old / "media").exists())
        self.assertEqual(self.audit_rows(), [])
        younger, _ = self.run_gc("scratch", "--days", "1")
        self.assertEqual(younger["summary"]["eligible"], 3)
        approval = self.approve(rows[str(old)])
        applied, _ = self.run_gc("scratch", "--apply", "--approve-file", approval)
        self.assertEqual((applied["summary"]["files"], applied["summary"]["removed"],
                          applied["summary"]["removed_files"]), (4, 1, 3))
        self.assertEqual(applied["summary"]["removed_bytes"], rows[str(old)]["size_bytes"])
        self.assertEqual({p.name for p in old.iterdir()}, {"run.json", "scope.json", "small.txt", "proof-no-extension", "nested", "external"})
        self.assertFalse((old / "nested" / "spoof.txt").exists())
        for path in (also_eligible, live, recent, lost, unknown, unproven):
            self.assertTrue((path / "media").is_file())
        self.assertTrue(outside.exists())
        self.assertEqual((old.parent / "scope.json").read_bytes(), b"\0metadata")
        self.assertEqual((old.parent / "run.json").read_bytes(), b"\0metadata")
        self.assertEqual([row["run_id"] for row in self.audit_rows()], [applied["ledger_run_id"]])

    def test_scratch_maps_an_omp_launch_without_a_claude_hook_id(self):
        scratch = self.scratch("omp", "ctx_omp", hook=False)
        self.dispatch("ctx_omp")
        row = self.report_scratch()[scratch]
        self.assertEqual((row["reason"], row["dispatches"]), ("eligible", ["ctx_omp"]))

    def test_scratch_joins_item_via_run_and_dispatch_and_totals_open_checks(self):
        scratch = self.scratch("linked-item", "ctx_link", item=None)
        self.dispatch("ctx_link")
        with self.ledger.open("a") as handle:
            run_id = str(uuid.uuid4())
            for row in (dict(dispatch="ctx_link", run_id=run_id),
                        dict(run_id=run_id, item="#102", ts="2026-10-05T07:00:00+07:00", bot="review-bot"),
                        dict(run_id=run_id, item=102, ts="2026-10-04T00:00:00Z", bot="older-bot")):
                handle.write(json.dumps(row) + "\n")
        for status in ("in_progress", "planned", "needs_you"):
            with self.subTest(status=status):
                self.state["items"]["102"] = status
                report, calls = self.run_gc("scratch")
                row, = report["items"]
                self.assertEqual((row["item"], row["item_status"], row["bot"], row["company"], row["last_activity_at"]),
                                 (102, status, "review-bot", "fixture", "2026-10-05T00:00:00+00:00"))
                self.assertEqual(row["reason"], "item-open")
                self.assertEqual(report["summary"]["skipped_by_reason"], {"item-open": 1})
                self.assertEqual(report["summary"]["skipped_bytes_by_reason"],
                                 {"item-open": (scratch / "media").stat().st_blocks * 512})
                self.assertEqual([c[:3] for c in calls], [["bot", "item", "show"]])
                self.assertTrue((scratch / "media").exists())

    def test_scratch_item_unverified_for_missing_conflicting_or_failed_lookup(self):
        missing = self.scratch("missing-item", "ctx_missing_item", item=None)
        failed = self.scratch("lookup-failed", "ctx_cli_failed", item=404)
        conflict = self.scratch("conflict", "ctx_conflict")
        with self.ledger.open("a") as handle:
            handle.write(json.dumps(dict(dispatch="ctx_conflict", item=102)) + "\n")
        report, calls = self.run_gc("scratch")
        rows = {Path(row["path"]): row for row in report["items"]}
        self.assertEqual([(rows[p]["reason"], rows[p]["item"], rows[p]["item_status"]) for p in (missing, failed, conflict)],
                         [("item-unverified", None, None), ("item-unverified", 404, None), ("item-unverified", None, None)])
        self.assertEqual(report["summary"]["skipped_by_reason"], {"item-unverified": 3})
        self.assertEqual(report["summary"]["skipped_bytes_by_reason"]["item-unverified"],
                         sum((p / "media").stat().st_blocks * 512 for p in (missing, failed, conflict)))
        self.assertEqual([c[5] for c in calls], ["404"])
        self.assert_apply_refused("item-unverified", missing, failed, conflict, approval=self.approve(rows[failed]))

    def test_scratch_apply_requires_nonempty_approval_file(self):
        path = self.scratch("requires-approval", "ctx_approval")
        self.dispatch("ctx_approval")
        self.assert_apply_refused("scratch-approval-required", path)
        self.assert_apply_refused("scratch-approval-empty", path, approval=self.put("empty.tsv", ""))

    def test_scratch_apply_rejects_malformed_and_duplicate_approval_rows(self):
        valid = self.scratch("malformed-list", "ctx_malformed")
        self.dispatch("ctx_malformed")
        row = self.report_scratch()[valid]
        line = f"{row['path']}\t{row['sha256']}\n"
        for data, reason in ((f"{valid}\n", "invalid-tsv"), (f"{valid}\t\n", "invalid-tsv"),
                             (f"{valid}\tinvalid\n", "invalid-tsv"), (line + line, "duplicate-path")):
            with self.subTest(reason=reason, data=data):
                self.assert_apply_refused(f"scratch-approval-{reason}", valid, approval=self.put("invalid.tsv", data))

    def test_scratch_apply_refuses_unreported_and_outside_paths_without_partial_removal(self):
        valid = self.scratch("valid-path", "ctx_path")
        self.dispatch("ctx_path")
        outside = self.put("outside/media", b"\0outside").parent
        unknown = valid.parent.parent / "unknown" / "scratch"
        row = self.report_scratch()[valid]
        for path, reason in ((unknown, "path-not-reported"), (outside, "outside-root"),
                             (valid.parent / ".." / valid.parent.name / "scratch", "outside-root")):
            with self.subTest(path=path):
                self.assert_apply_refused(f"scratch-approval-{reason}", valid, outside, approval=self.approve(
                    row, {"path": path, "sha256": row["sha256"]}))

    def test_scratch_apply_refuses_open_item_even_with_its_current_sha(self):
        valid = self.scratch("valid", "ctx_valid")
        active = self.scratch("active", "ctx_active", item=102)
        self.dispatch("ctx_valid")
        self.dispatch("ctx_active")
        self.state["items"]["102"] = "needs_you"
        rows = self.report_scratch()
        self.assert_apply_refused("scratch-approval-ineligible:", valid, active, approval=self.approve(rows[valid], rows[active]))

    def test_scratch_apply_rejects_mismatched_sha_and_a_changed_manifest(self):
        valid = self.scratch("keep-on-mismatch", "ctx_unchanged")
        stale = self.scratch("changed", "ctx_changed")
        self.dispatch("ctx_unchanged")
        self.dispatch("ctx_changed")
        rows = self.report_scratch()
        self.assertEqual(rows[stale]["sha256"], self.report_scratch()[stale]["sha256"])
        self.assert_apply_refused("scratch-approval-report-changed", valid, stale,
                                  approval=self.approve(rows[valid], rows[stale] | {"sha256": "0" * 64}))
        approval = self.approve(rows[valid], rows[stale])
        original = rows[stale]["sha256"]
        extra = self.put(stale / "added-after-approval", b"\0new")
        added = self.report_scratch()[stale]["sha256"]
        self.assertNotEqual(original, added)
        self.assert_apply_refused("scratch-approval-report-changed", valid, stale, approval=approval)
        self.put(extra, b"\0resized")
        resized = self.report_scratch()[stale]["sha256"]
        self.assertNotEqual(added, resized)
        extra.unlink()
        self.assertNotEqual(resized, self.report_scratch()[stale]["sha256"])

    def test_scratch_apply_rechecks_item_before_any_removal(self):
        first = self.scratch("first", "ctx_first")
        second = self.scratch("second", "ctx_second", item=102)
        self.dispatch("ctx_first")
        self.dispatch("ctx_second")
        self.state["items"]["102"] = "done"
        rows = self.report_scratch()
        self.state["late_items"] = {"102": "in_progress"}
        self.assert_apply_refused("item-open", first, second, approval=self.approve(rows[first], rows[second]))

    def test_scratch_apply_does_not_unlink_replaced_file_after_preflight(self):
        path = self.scratch("replaced", "ctx_replaced")
        self.dispatch("ctx_replaced")
        approval = self.approve(self.report_scratch()[path])
        self.state["replace_at_apply"] = str(path / "media")
        self.assert_apply_refused("scratch-file-changed", path, approval=approval)
        self.assertEqual((path / "media").read_bytes(), b"\0other")

    def test_scratch_unreadable_ledger_and_symlink_root_fail_closed(self):
        folder = self.scratch("scratch", "ctx_ended")
        self.dispatch("ctx_ended")
        with self.ledger.open("a") as handle:
            handle.write("not-json\n")
        data, calls = self.run_gc("scratch", status=1)
        self.assertIn("scratch-ledger-unverified", data["errors"])
        self.assertEqual(calls, [])
        self.assertTrue((folder / "media").exists())
        root = folder.parent.parent
        outside = root.with_name("external")
        root.rename(outside)
        root.symlink_to(outside, target_is_directory=True)
        _, calls = self.run_gc("scratch", status=1)
        self.assertEqual(calls, [])
        self.assertTrue((outside / folder.parent.name / "scratch" / "media").exists())

    def test_worktree_classes_and_apply_keep_branches(self):
        self.init_git()
        pushed = self.worktree("pushed")
        unpushed = self.worktree("unpushed")
        artifacts = self.worktree("artifacts")
        self.git("commit", "--allow-empty", "-qm", "not on remote", cwd=unpushed)
        self.put(artifacts / "node_modules" / "cache", b"\0cache")
        real = self.worktree("real")
        self.put(real / ".conductor-ship", "not an artifact\n")
        ignored = self.worktree("ignored-real")
        self.put(ignored / "private-local.txt", "ignored user data\n")
        renamed = self.worktree("renamed")
        self.put(renamed / ".omp" / "untracked", "temp")
        self.git("mv", "code.txt", ".omp/moved", cwd=renamed)
        orphan = self.worktree("orphan", registered=False)
        active = self.worktree("active", agents=[{"state": "working"}])
        recent = self.worktree("recent", lastActivityAt=int(time.time() * 1000))
        pinned = self.worktree("pinned", isPinned=True)
        main = self.worktree("is-main", isMainWorktree=True)
        report, calls = self.run_gc("worktrees")
        rows = {Path(r["path"]): r for r in report["items"]}
        for path, category in {pushed: "clean-pushed", unpushed: "clean-unpushed", artifacts: "tool-artifacts-only",
                               real: "real-changes", ignored: "real-changes", renamed: "real-changes", orphan: "not-in-Orca",
                               active: "active", recent: "recent", pinned: "pinned-or-main", main: "pinned-or-main"}.items():
            self.assertEqual(rows[path]["class"], category, rows[path])
            self.assertGreater(rows[path]["size_bytes"], 0)
        self.assertEqual(rows[pushed]["bot"], "fixture")
        self.assertFalse(self.ledger.exists())
        self.assertNotIn(["worktree", "rm"], [x[:2] for x in calls])
        applied, calls = self.run_gc("worktrees", "--apply")
        removals = [x for x in calls if x[:2] == ["worktree", "rm"]]
        self.assertEqual(len(removals), 3)
        self.assertEqual(applied["summary"]["removed"], 3)
        for path in (pushed, unpushed, artifacts):
            self.assertFalse(path.exists())
            self.assertTrue(self.git("show-ref", "--verify", "--hash", "refs/heads/" + path.name))
            call = next(c for c in removals if f"id:repo::{path}" in c)
            self.assertEqual("--force" in call, path == artifacts)
        for path in (real, ignored, renamed, orphan, active, recent, pinned, main):
            self.assertTrue((path / ".git").exists())
        self.assertEqual([row["disk_gc"]["removed"] for row in self.audit_rows()], [3])

    def test_incident_protection_sources_never_listed_as_removable(self):
        self.init_git()
        cases = {name: self.worktree(name) for name in ("prompt", "command", "policy", "profile", "ops", "skills",
                                                       "claude", "omp", "docker-live", "docker-stopped", "allow-listed")}
        router = self.worktree("conductor-v9", repo="conductor-orca")
        health = self.worktree("health", repo="conductor-orca")
        sibling = self.worktree("prompt-sibling")
        aliased = self.home / "runtime-link"
        aliased.symlink_to(cases["claude"], target_is_directory=True)
        self.state["automations"] = [
            {"id": "prompt-id", "prompt": "Run `" + str(cases["prompt"] / "bin" / "router") + "`"},
            {"id": "precheck-id", "prompt": "Report", "enabled": False,
             "precheck": {"command": '"$HOME"/orca/workspaces/repo/command/bin/check'}},
        ]
        policy = self.put(".orca/bots/nho/policy/playbook.md", str(cases["policy"]) + "\n")
        profile = self.put(".orca/bots/another/policy/profiles/game.json", cases["profile"].as_uri() + "/bin/game")
        external_home = self.home / "external-bot"
        self.state["worktrees"].append(dict(path=str(external_home), hostId="local", botHome=True, workspaceKind="folder-workspace"))
        ops = self.put(external_home / "ops" / "script", "cd " + str(cases["ops"]) + "\n")
        skills = self.put(".orca/bots/another/skills/a/SKILL.md", "Use " + str(cases["skills"]) + "/bin, please.\n")
        claude = self.put(".claude/settings.json", json.dumps({"hook": f"{aliased}/bin/task"}))
        omp = self.put(".omp/agent/config.yml", "task: ${HOME}/orca/workspaces/repo/omp/bin/ref\n")
        self.state["containers"] = {"a" * 64: [{"Source": str(cases["docker-live"]), "Type": "bind"}],
                                   "b" * 64: [{"Source": "/host_mnt" + str(cases["docker-stopped"] / "data"), "Type": "bind"}]}
        self.allowlist.write_text(str(cases["allow-listed"] / "child") + "\n")
        expected = dict(prompt="Orca automation prompt-id", command="Orca automation precheck-id", policy=str(policy),
                        profile=str(profile), ops=str(ops), skills=str(skills), claude=str(claude), omp=str(omp),
                        **{"docker-live": "Docker container aaaaaaaaaaaa mount", "docker-stopped": "Docker container bbbbbbbbbbbb mount",
                           "allow-listed": str(self.allowlist)})
        report, calls = self.run_gc("worktrees", "--apply")
        rows = {Path(row["path"]): row for row in report["items"]}
        for name, source in expected.items():
            with self.subTest(name=name):
                self.assertEqual(rows[cases[name]]["class"], "protected")
                self.assertIn(source, rows[cases[name]]["protected_by"])
                self.assertTrue((cases[name] / ".git").exists())
        self.assertEqual([rows[path]["class"] for path in (router, health)], ["protected", "protected"])
        self.assertFalse(sibling.exists())
        self.assertEqual(len([c for c in calls if c[:2] == ["worktree", "rm"]]), 1)

    def test_ancestor_references_do_not_protect_children_in_report_only(self):
        self.init_git()
        router = self.worktree("conductor-v9", repo="conductor-orca")
        health = self.worktree("health", repo="conductor-orca")
        retired = self.worktree("retired", repo="conductor-orca")
        spare = self.worktree("spare")
        spaced = self.worktree("retired sibling", repo="conductor-orca")
        seed = str(BIN.parents[1] / "config" / "protected-worktrees.txt")
        playbook = self.put(".orca/bots/nho/policy/playbook.md",
                            'ROOT="$HOME/orca/workspaces"\n'
                            'ROUTER="$HOME/orca/workspaces/conductor-orca/conductor-v9/bin/conductor"\n')
        self.put(".orca/bots/nho/ops/keyloop-recording.command", f'cd "{router.parent}"\n')
        for i in range(2_000):
            self.put(f".orca/bots/pixelforge/skills/skill-{i}/SKILL.md", 'Browse `~/orca/workspaces/*`.\n')
        self.state["containers"] = {
            "a" * 64: [{"Source": "/host_mnt" + str(router / "telemetry" / "collector.yml"), "Type": "bind"}],
        }
        self.state["automations"] = [
            {"id": "browse", "prompt": f"Browse {router.parent} and ~/orca/workspaces/conductor-orca/*."},
            {"id": "quota-alert", "prompt": f'Run "{router}/bin/quota-alert".'},
            {"id": "daily-digest", "prompt": f"Run {health}/bin/daily-digest."},
            {"id": "scorecard", "prompt": f"Run {health}/bin/scorecard."},
            {"id": "quoted-path", "prompt": f'Run "{spaced}/bin/check".'},
        ]
        report, calls = self.run_gc("worktrees")
        summary = report["summary"]
        self.assertEqual((summary["items"], summary["eligible"], summary["skipped_by_reason"]),
                         (5, 2, {"referenced": 3}))
        rows = {Path(row["path"]): row for row in report["items"]}
        for path in (retired, spare):
            self.assertEqual(rows[path]["class"], "clean-pushed")
        for path, sources in {
            router: {seed, str(playbook), "Docker container aaaaaaaaaaaa mount", "Orca automation quota-alert"},
            health: {seed, "Orca automation daily-digest", "Orca automation scorecard"},
            spaced: {"Orca automation quoted-path"},
        }.items():
            row = rows[path]
            self.assertEqual(row["class"], "protected")
            self.assertEqual(row["protected_by_count"], len(sources))
            self.assertEqual(len(row["protected_by"]), min(len(sources), 3))
            self.assertLessEqual(set(row["protected_by"]), sources)
        self.assertNotIn(["worktree", "rm"], [x[:2] for x in calls])
        self.assertFalse(self.ledger.exists())

    def test_text_stuck_to_a_path_end_does_not_hide_a_direct_reference(self):
        self.init_git()
        forms = {"bold": "**{}**", "dash": "{}\u2014now", "ellipsis": "{}\u2026", "curly": "\u201c{}\u201d",
                 "possessive": "{}\u2019s", "quoted-bold": '"{}**"'}
        cases = {name: self.worktree(name) for name in forms}
        base = self.worktree("base")
        sibling = self.worktree("base-other")
        lines = [form.format(cases[name]) for name, form in forms.items()] + [f"Run {sibling}."]
        policy = self.put(".orca/bots/nho/policy/playbook.md", "\n".join(lines) + "\n")
        report, calls = self.run_gc("worktrees", "--apply")
        rows = {Path(row["path"]): row for row in report["items"]}
        for name, path in cases.items():
            with self.subTest(form=name):
                self.assertEqual((rows[path]["class"], rows[path]["protected_by"]), ("protected", [str(policy)]))
                self.assertTrue((path / ".git").exists())
        self.assertEqual(rows[sibling]["class"], "protected")
        # A sibling sharing the name prefix is a different segment: it must not protect the shorter worktree.
        self.assertEqual((rows[base]["class"], rows[base]["reason"]), ("clean-pushed", "removed"))
        self.assertFalse(base.exists())
        self.assertEqual([c[c.index("--worktree") + 1] for c in calls if c[:2] == ["worktree", "rm"]],
                         [f"id:repo::{base}"])

    def test_idle_only_when_every_agent_is_done_and_no_terminal_is_live(self):
        self.init_git()
        done = {"state": "done", "mainAgent": {"state": "done"}, "children": []}
        live = dict(status="active", terminalVerdict="live", liveTerminalCount=1)
        idle = self.worktree("all-done", agents=[done, dict(done, children=[done])])
        blocked = {
            "done-live-terminal": self.worktree("done-live-terminal", agents=[done], **live),
            "done-live-count": self.worktree("done-live-count", agents=[done], liveTerminalCount=1),
            "working": self.worktree("working", agents=[done, {"state": "working"}]),
            "unknown": self.worktree("unknown", agents=[{"state": "waiting-for-input"}]),
            "no-state": self.worktree("no-state", agents=[{}]),
            "main-working": self.worktree("main-working", agents=[dict(done, mainAgent={"state": "working"})]),
            "child-working": self.worktree("child-working", agents=[dict(done, children=[{"state": "working"}])]),
            "not-a-list": self.worktree("not-a-list", agents=None),
        }
        report, calls = self.run_gc("worktrees", "--apply")
        rows = {Path(row["path"]): row for row in report["items"]}
        self.assertEqual((rows[idle]["class"], rows[idle]["reason"]), ("clean-pushed", "removed"))
        self.assertFalse(idle.exists())
        for name, path in blocked.items():
            with self.subTest(name=name):
                self.assertEqual(rows[path]["class"], "active")
                self.assertTrue((path / ".git").exists())
        self.assertEqual(len([c for c in calls if c[:2] == ["worktree", "rm"]]), 1)

    def test_variable_relative_references_block_removal(self):
        self.init_git()
        full = self.worktree("var-full")
        short = self.worktree("var-short")
        plain = self.worktree("plain")
        prefix = self.worktree("var-full-x")
        policy = self.put(".orca/bots/nho/policy/playbook.md",
                          'WS="$HOME/orca/workspaces"\nRun $WS/repo/var-full/bin/check\u2026\n'
                          'cd "${REPO}"/var-short\nAlso $WS/repo/var-full-x-y/bin.\n')
        report, calls = self.run_gc("worktrees")
        rows = {Path(row["path"]): row for row in report["items"]}
        for path in (full, short):
            with self.subTest(path=path.name):
                self.assertEqual((rows[path]["class"], rows[path]["reason"]), ("protected", "unresolved-reference"))
                self.assertEqual((rows[path]["unresolved_by"], rows[path]["unresolved_by_count"]), ([str(policy)], 1))
        for path in (plain, prefix):
            self.assertNotIn("unresolved_by", rows[path])
        self.assertEqual((report["summary"]["unresolved_references"], report["errors"]), (2, []))
        self.assertNotIn(["worktree", "rm"], [x[:2] for x in calls])

    def test_apply_never_removes_worktree_with_unresolved_reference_including_on_recheck(self):
        self.init_git()
        short = self.worktree("short")
        full = self.worktree("full")
        late = self.worktree("late")
        free = self.worktree("free")
        policy = self.put(".orca/bots/nho/policy/playbook.md", 'cd "$WS/short"\nRun $VAR/repo/full/bin/task.\n')
        self.state["late_automations"] = [{"id": "late", "prompt": "Run $VAR/repo/late/bin/task."}]
        report, calls = self.run_gc("worktrees", "--apply")
        rows = {Path(row["path"]): row for row in report["items"]}
        removals = [c[c.index("--worktree") + 1] for c in calls if c[:2] == ["worktree", "rm"]]
        self.assertEqual(removals, [f"id:repo::{free}"])
        self.assertFalse(free.exists())
        for path, source in ((short, str(policy)), (full, str(policy)), (late, "Orca automation late")):
            with self.subTest(path=path.name):
                self.assertTrue((path / ".git").exists())
                self.assertFalse(rows[path]["removed"])
                self.assertEqual((rows[path]["class"], rows[path]["reason"]), ("protected", "unresolved-reference"))
                self.assertEqual(rows[path]["unresolved_by"], [source])
        self.assertEqual(report["errors"], [])
        self.assertEqual([row["disk_gc"]["removed"] for row in self.audit_rows()], [1])

    def test_unresolvable_reference_is_logged_but_does_not_mask_eligibility(self):
        self.init_git()
        spare = self.worktree("spare")
        referenced = self.worktree("referenced")
        loop = self.home / "loop"
        loop.symlink_to(loop)
        automation = {"id": "with-loop", "prompt": f"Run {loop}/bin/check, then {referenced}/bin/check."}
        self.state["automations"] = [automation]
        report, _ = self.run_gc("worktrees", status=1)
        rows = {Path(row["path"]): row for row in report["items"]}
        self.assertEqual(rows[spare]["reason"], "eligible")
        self.assertEqual(rows[referenced]["protected_by"], ["Orca automation with-loop"])
        self.assertTrue(any("Orca automation with-loop" in error for error in report["errors"]))
        # Unresolved input blocks deletion both at inventory and if introduced during the apply recheck.
        for late in (False, True):
            with self.subTest(late=late):
                self.state["automations"], self.state["late_automations"] = (([], [automation]) if late else ([automation], []))
                applied, calls = self.run_gc("worktrees", "--apply", status=1)
                self.assertTrue(any("Orca automation with-loop" in error for error in applied["errors"]))
                self.assertNotIn(["worktree", "rm"], [x[:2] for x in calls])
                self.assertTrue(spare.is_dir())

    def test_unavailable_protection_source_blocks_apply(self):
        self.init_git()
        first = self.worktree("first", repo="protected-repo")
        other = self.worktree("other")
        self.state["automations"] = [{"id": "parent", "prompt": f'cd "{first.parent}"'}]
        self.state["docker_error"] = True
        report, calls = self.run_gc("worktrees", "--apply", status=1)
        by_path = {row["path"]: row for row in report["items"]}
        self.assertEqual(by_path[str(first)]["reason"], "protection-sources-unverified")
        self.assertEqual(by_path[str(other)]["reason"], "protection-sources-unverified")
        self.assertNotIn(["worktree", "rm"], [x[:2] for x in calls])
        self.assertEqual([row["outcome"] for row in self.audit_rows()], ["failed"])

    def test_worktree_rechecks_orca_git_and_new_references(self):
        self.init_git()
        busy = self.worktree("became-busy")
        dirty = self.worktree("became-dirty")
        referenced = self.worktree("became-referenced")
        self.state["late_rows"] = {str(busy): {"status": "working"}}
        self.state["late_files"] = [str(dirty / "user-data")]
        self.state["late_automations"] = [{"id": "late", "prompt": str(referenced / "bin" / "run")}]
        report, calls = self.run_gc("worktrees", "--apply")
        self.assertNotIn(["worktree", "rm"], [x[:2] for x in calls])
        self.assertEqual({row["class"] for row in report["items"]}, {"active", "real-changes", "protected"})
        self.assertTrue(all(path.is_dir() for path in (busy, dirty, referenced)))

    def test_truncated_orca_inventory_cannot_authorize_deletion(self):
        self.init_git()
        path = self.worktree("retained")
        self.state["truncated"] = True
        report, calls = self.run_gc("worktrees", "--apply", status=1)
        self.assertTrue(path.is_dir())
        self.assertEqual(report["summary"]["eligible"], 0)
        self.assertNotIn(["worktree", "rm"], [x[:2] for x in calls])
