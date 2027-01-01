"""Offline release regressions. All mutations are in disposable private copies."""
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from integrate import ROOT, assemble, compare, digest, git, source_identity

MAIN = "844e5a0427026e605097df9c1ef7f3b1f6049fee"


def refused(kit, rebuilt):
    try:
        compare(kit, rebuilt)
    except SystemExit as exc:
        assert "Package differs" in str(exc), exc
    else:
        raise AssertionError("accepted a mixed package")


def provenance(tmp, kit, archive, prior):
    # Prove that neither a work directory nor a raw executable is a compiler input.
    before = set((ROOT / ".scratch").glob("candidate-*"))
    for path in (prior, prior / "bin/report-check", kit):
        result = subprocess.run([sys.executable, "-IBS", ROOT / "blood/integrate.py", path],
                                capture_output=True, text=True, timeout=20)
        assert result.returncode and not result.stdout
        assert ("Compiler archive mismatch" if path.is_file() else "prebuilt directories") in result.stderr
    assert set((ROOT / ".scratch").glob("candidate-*")) == before

    rebuilt = assemble(archive, tmp)
    compare(kit, rebuilt)
    # Use the disposable rebuild as the mutation target. All commands share its inode.
    binary = rebuilt / "native-bin/report-check"
    record = rebuilt / "blood-release.json"
    original = binary.read_bytes()
    receipt = record.read_bytes()
    obsolete = (prior / "bin/report-check").read_bytes()
    assert obsolete != original
    for bad in (obsolete, original + b"altered"):
        binary.write_bytes(bad)
        forged = json.loads(receipt)
        forged["executable_sha256"] = digest(binary)
        record.write_text(json.dumps(forged, indent=2, sort_keys=True) + "\n")
        refused(rebuilt, kit)
    binary.write_bytes(original)
    record.write_bytes(receipt)
    compare(rebuilt, kit)
    for rel in ("libexec/conductor-memory", "bin/conductor-install", "docs/blood-upgrade.md"):
        path = rebuilt / rel
        path.unlink()
        path.write_bytes(obsolete)
        refused(rebuilt, kit)
        shutil.copy2(kit / rel, path)
        compare(rebuilt, kit)


def references(tmp, kit):
    pinned = tmp / "pinned reference"
    git(ROOT, "-c", "advice.detachedHead=false", "clone", "--no-local", "--no-tags",
        "--revision=" + MAIN, "-q", ROOT, pinned)
    assert source_identity(pinned)[0] == MAIN
    env = dict(HOME=str(tmp), TMPDIR=str(tmp), GIT_CONFIG_GLOBAL="/dev/null", GIT_CONFIG_NOSYSTEM="1",
               GIT_ALLOW_PROTOCOL="file", PATH=f"{Path(sys.executable).parent}:/usr/bin:/bin:/usr/sbin:/sbin")
    for old, expected in ((pinned, 3), (ROOT, 2)):
        target = tmp / f"project {expected}"
        git(tmp, "init", "-q", target)
        fx = old / "tests/fixtures"
        inputs = ("--policy-dir", fx / "policy", "--omp-config", fx / "omp.yml", "--with-omp-rules")

        def call(toolkit, op, *args, code=0):
            cmd = [toolkit / "bin/conductor-install", op, "--target", target, *args]
            result = subprocess.run(cmd, cwd=tmp, env=env, capture_output=True, text=True, timeout=30)
            assert result.returncode == code, (cmd, result.returncode, result.stdout, result.stderr)
            return json.loads(result.stdout)

        plan = call(old, "plan", *inputs)
        assert plan["verdict"] == "planned" and not (target / ".conductor-orca").exists()
        if old == ROOT:
            assert "pinned Python checkout" in plan["blood_upgrade"]
        assert call(old, "install", *inputs)["verdict"] == "installed"
        assert call(old, "verify")["verdict"] == "pass"
        manifest = target / ".conductor-orca/manifest.json"
        assert json.loads(manifest.read_bytes())["toolkit"]["commit"] == source_identity(old)[0]

        def snapshot():
            return {p: (p.lstat().st_mode, os.readlink(p) if p.is_symlink() else digest(p) if p.is_file() else None)
                    for p in target.rglob("*")}

        before = snapshot()
        for op in ("plan", "install"):
            reply = call(kit, op, "--upgrade-from", old, code=expected)
            assert ("CONDUCTOR_MEMORY_PORT" if old == pinned else "Unsupported recorded revision") in reply["error"]
            assert snapshot() == before
        assert call(old, "verify")["verdict"] == "pass"
        assert call(old, "uninstall")["verdict"] == "uninstalled"


if __name__ == "__main__":
    if not __debug__ or len(sys.argv) != 4:
        sys.exit("Usage: python3 -IB blood/upgrade/packaging.py PACKAGE COMPILER_ARCHIVE PRIOR_BUILD")
    with tempfile.TemporaryDirectory(prefix="cb-packaging-") as directory:
        package, compiler, previous = (Path(x).resolve() for x in sys.argv[1:])
        root = Path(directory)
        provenance(root, package, compiler, previous)
        print("Clean rebuild matched. Stale, altered, mixed and forged inputs refused.", flush=True)
        references(root, package)
        print("Pinned main reached the NanoBrain gate. Unsupported reference refused. Both remained intact.")
