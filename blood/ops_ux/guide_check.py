"""Rehearse the linked management guide against a fresh private instance."""
import argparse
from hashlib import sha256
import json
from pathlib import Path
import re
import shutil
import sys
import tempfile
import time
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parent))
from communication import Fixture, MAIN, V9
from queue_check import isolated_port


def guide(f, source):
    for rel in ("AGENTS.md", "README.md", "docs/install.md", "docs/blood-upgrade.md"):
        (f.tk / rel).parent.mkdir(exist_ok=True)
        shutil.copy2(source / rel, f.tk / rel)
    target = f.tk / "docs/blood-upgrade.md"
    for rel in ("AGENTS.md", "README.md", "docs/install.md"):
        page = f.tk / rel
        intro = page.read_text().splitlines()[0]
        link = re.search(r"\]\(([^)]+)\)", intro)
        assert link and (page.parent / link[1]).resolve() == target
        assert "--help-management" in intro and "historical" in intro
    text = target.read_text()
    print("linked guide sha256", sha256(target.read_bytes()).hexdigest())
    for term in (MAIN, V9, "Already pulled in place?", "historical verify", "separate",
                 "CONDUCTOR_MEMORY_PORT", "serve-embeddings", "nano-brain serve",
                 "--status", "--recall", "--upgrade-from", "--rollback-to", "uninstall"):
        assert term in text, term
    cli = f.tk / "bin/conductor-install"
    standard = [f.run([cli, *args, "--help"]) for args in ([], ["plan"], ["install"])]
    special = f.run([cli, "--help-management"])
    assert "docs/install.md" in standard[0]
    for flag in ("--status", "--recall", "--upgrade-from", "--rollback-to"):
        assert flag in special
    assert "serve-only" not in special and "separate old and new checkouts" in special
    print("standard help advertises management:",
          any("--help-management" in s or "--upgrade-from" in s for s in standard))


def interrupted(f):
    f.project("fresh with rules")
    flags = [*f.inputs, "--with-omp-rules"]
    f.call("plan", "missing_prerequisite", *flags, code=3)
    for i in (1, 3):
        bad = flags.copy()
        bad[i] = f.base / "missing input"
        f.call("plan", "missing_prerequisite", *bad, env=f.port, code=3)
    assert not f.mark.exists()
    memory = f.call("plan", "planned", *flags, env=f.port)["memory"]
    assert memory["server_check"] == "unverified" and memory["server_embedded"] is None
    profile = f.profile
    f.profile += f'(deny file-write-create (literal "{f.mark}/bin"))'
    try:
        error = f.call("install", "interrupted", *flags, env=f.port, code=5)
        assert "uninstall" in error["recovery"] and "verify" in error["recovery"]
    finally:
        f.profile = profile
    assert json.loads((f.mark / "manifest.json").read_bytes())["status"] == "pending"
    f.call("verify", "fail", code=1)
    f.call("install", "refused", *flags, env=f.port, code=2)
    f.call("uninstall", "uninstalled")
    f.call("plan", "planned", *flags, env=f.port)
    f.call("install", "installed", *flags, env=f.port)
    f.call("verify", "pass")
    f.status(0, 0, 0)
    f.run([f.mark / "bin/ledger-append", f.fx / "ledger-record.json"])
    # Observe the documented automatic refresh without an explicit reindex.
    deadline = time.monotonic() + 15
    while not any(p.name != "service" and not p.name.startswith(".")
                  for p in (f.mark / ".blood-index").iterdir()):
        if time.monotonic() >= deadline:
            raise AssertionError("no local checkpoint after ledger append")
        time.sleep(.1)
    time.sleep(1)
    f.status(1, 1, 1)
    hit = f.call("plan", "ready", "--recall", "project recovery")["memory"]["nearest"]
    assert hit and hit["trusted"] is False
    f.call("verify", "pass")
    f.call("uninstall", "uninstalled")
    assert (f.state / "orca-ledger.jsonl").is_file() and (f.mark / ".blood-index/service").is_file()
    print("fresh pending recovery, rules, automatic refresh, untrusted recall and retention passed")


def restored(f, revision):
    f.same_path(revision)
    # Continue the guide after restoring the exact original checkout and
    # verifying it. The separate package has already produced the new plan.
    old = f.base / ("same path " + revision[:7])
    f.call("install", "installed", "--upgrade-from", old, env=f.port)
    f.call("verify", "pass")
    f.status(0, 0, 0, backup=True)
    f.call("plan", "planned", "--rollback-to", old)
    f.call("install", "rolled_back", "--rollback-to", old)
    f.call("verify", "pass", tk=old)
    f.call("uninstall", "uninstalled", tk=old)
    print("restoration through separate upgrade and historical rollback", revision)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("toolkit", type=Path)
    parser.add_argument("instance", type=Path)
    args = parser.parse_args()
    if not __debug__:
        parser.error("assertions must be enabled")
    port = isolated_port(args.instance, args.toolkit, False)
    args.native, args.baseline = None, False
    with tempfile.TemporaryDirectory(dir="/private/tmp", prefix="ops-guide-") as tmp:
        fixture = Fixture(Path(tmp), SimpleNamespace(server_port=port, calls=[]), args)
        guide(fixture, args.toolkit)
        interrupted(fixture)
        for revision in (MAIN, V9):
            restored(fixture, revision)
        print("PASS", fixture.count, "scripted calls")


if __name__ == "__main__":
    main()
