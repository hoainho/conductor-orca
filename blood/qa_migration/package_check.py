"""Independent source, release-record and offline rebuild checks for a556304b."""
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile

sys.path.insert(0, str(Path(__file__).resolve().parent))
from private_service import digest, environment, sandbox
from frozen import HEAD as PREVIOUS, NATIVE, SHIM, GUIDE
from run import git, check, mode, sha, PINS

HEAD = "a556304bc2dd0de1a53e579e656d91571826079d"
TREE = "9284fa1b4552453331e03dbf8d539661d86f24e5"
COMPILER = "f9d08c66232ecf20ac9b57653e9556fd1f21e956e72cae2ba7cf829e303e7e86"
TRACKED = "f936d3979abd9c25038360ab705f8f2cb8b6326b7b657b38d762920b88bc2ab6"
SUMS = "2fe1ed503b9d60110fc32c88ea75a9840d6fcea643720b15d02d8a28da2723e4"
RECORD = "c0dac7fb2b73d3e43859a26c5ca86013db98b701ffcbca2234dc19e111630881"


def identity(base, path, *, clean=False, shallow=False):
    def g(*args):
        return git(base, "-C", path, *args)
    check(g("rev-parse", "--show-toplevel") == str(path), "expected independent checkout")
    check(g("rev-parse", "HEAD", "HEAD^{tree}").splitlines() == [HEAD, TREE], "wrong Git identity")
    check(g("cat-file", "commit", "HEAD").splitlines()[1] == "parent " + PREVIOUS, "wrong parent")
    g("fsck", "--full", "--no-reflogs")
    g("diff", "--cached", "--quiet", "HEAD")
    inventory = g("ls-tree", "-r", "HEAD") + "\n"
    check(sha(inventory.encode()) == TRACKED, "tracked file drift")
    if clean:
        check(not g("status", "--porcelain", "--untracked-files=all"), "unclean build source")
        for row in inventory.splitlines():
            props, name = row.split("\t")
            flags, kind, blob = props.split()
            file = path / name
            check(kind == "blob" and not file.is_symlink() and file.is_file(), "non-file in source")
            import hashlib
            data = file.read_bytes()
            check(hashlib.sha1(f"blob {len(data)}\0".encode() + data).hexdigest() == blob
                  and bool(mode(file) & 0o111) == (flags == "100755"), "tracked file changed")
    if shallow:
        check(g("rev-list", "--count", "HEAD") == "1", "expected single commit")
        for pin in PINS.values():
            r = subprocess.run(["/usr/bin/git", "-C", path, "cat-file", "-e", pin], cwd=base,
                               env=environment(base), capture_output=True)
            check(r.returncode != 0, "historical fixture unexpectedly available")
    return len(inventory.splitlines())


def clean_clone(base, source, name, shallow=False):
    dest = base / name
    git(base, "clone", "-q", "--no-local", "--no-tags", "--revision=" + HEAD,
        *(["--depth=1"] if shallow else []), source, dest)
    identity(base, dest, clean=True, shallow=shallow)
    return dest


def payload(path):
    files = {}
    for item in path.rglob("*"):
        rel = item.relative_to(path)
        check(not item.is_symlink() and (item.is_file() or item.is_dir()), "unexpected package path")
        if rel.parts[0] != ".git" and item.is_file():
            files[str(rel)] = (mode(item), digest(item))
    return files


def verified_copy(base, source, sums):
    check(digest(sums) == SUMS, "wrong handoff manifest")
    expected = {name: value for value, name in (line.split("  ", 1) for line in sums.read_text().splitlines())}
    files = payload(source)
    check(len(expected) == 293 and {name: v[1] for name, v in files.items()} == expected, "payload mismatch")
    tracked = identity(base, source)
    links = {}
    def copy_file(src, dst):
        st = os.stat(src)
        key = st.st_dev, st.st_ino
        if key in links:
            os.link(links[key], dst)
        else:
            shutil.copy2(src, dst)
            links[key] = dst
        return dst
    kit = base / "new kit"
    shutil.copytree(source, kit, copy_function=copy_file)
    check(payload(kit) == files and all(not (kit/k).samefile(source/k) for k in files), "bad private copy")
    identity(base, kit)
    check(digest(kit/"blood-release.json") == RECORD, "bad release record")
    record = json.loads((kit/"blood-release.json").read_bytes())
    check([record[k] for k in ("schema_version", "commit", "tree", "compiler_archive_sha256",
          "executable_sha256", "shim_sha256", "guide_sha256")] ==
          [1, HEAD, TREE, COMPILER, NATIVE, SHIM, GUIDE], "release fields")
    native = list((kit/"native-bin").iterdir()) + [kit/name for name in
              ("conductor_orca/launch","libexec/conductor-memory","hooks/claude-code/conductor-guard")]
    check(len(native) == 27 and all(digest(p) == NATIVE and os.access(p, os.X_OK) for p in native),
          "native payload drift")
    check(digest(kit/"bin/conductor-install") == SHIM and digest(kit/"docs/blood-upgrade.md") == GUIDE,
          "shim or guide drift")
    check(digest(kit/"blood/upgrade/instance.sh") == digest(Path(__file__).resolve().parents[1]/
          "upgrade/instance.sh"), "service launcher drift")
    return kit, dict(base_commit=HEAD, git_tree=TREE, parent=PREVIOUS, manifest_sha256=SUMS, files=len(files),
        tracked_files=tracked, installer_sha256=NATIVE, provider_sha256=NATIVE, shim_sha256=SHIM,
        guide_sha256=GUIDE, compiler_archive_sha256=COMPILER, release_record_sha256=RECORD,
        content_modes_sha256=sha(json.dumps(files, sort_keys=True).encode()), private_copy_verified=True)


def copy_handoff(base, source):
    """Keep the compiler pin separate from a possible frozen distribution tar."""
    archive = Path(os.environ["QA_MIGRATION_ARCHIVE"]).resolve(strict=True)
    check(digest(archive) == COMPILER, "wrong compiler archive")
    sums = Path(os.environ["QA_MIGRATION_MANIFEST"]).resolve(strict=True)
    kit, info = verified_copy(base, source, sums)
    if (source.parent / "SHA256SUMS").exists():
        verify_bundle(source, info, os.environ["QA_MIGRATION_BUNDLE_SUMS_SHA256"])
    return kit, info


def verify_bundle(source, info, trusted_sums):
    """Also check a future frozen toolkit/ + toolkit.tar handoff, when supplied."""
    import tarfile
    sums = source.parent / "SHA256SUMS"
    archive = source.parent / "toolkit.tar"
    check(digest(sums) == trusted_sums, "bundle checksum pin")
    pairs = [row.split("  ",1) for row in sums.read_text().splitlines()]
    expected = {name: value for value,name in pairs}
    files = payload(source)
    check(source.name == "toolkit" and expected.pop("toolkit.tar",None) == digest(archive),
          "bundle archive mismatch")
    check(len(pairs) == len(files)+1 and expected == {"toolkit/" + k:v[1] for k,v in files.items()},
          "bundle file set")
    seen = set()
    with tarfile.open(archive) as tar:
        for member in tar:
            name = member.name
            if member.isdir() or name.startswith("toolkit/.git/"):
                continue
            check(name not in seen and name in expected and (member.isfile() or member.islnk()),
                  "unexpected distribution member")
            seen.add(name)
            with tar.extractfile(member) as data:
                check(sha(data.read()) == expected[name], "bundle payload mismatch")
            check((member.mode & 0o111) == (files[name[len("toolkit/"):]][0] & 0o111), "bundle executable mode")
    check(seen == set(expected), "missing distribution member")
    info.update(bundle_entries=len(pairs), bundle_manifest_sha256=trusted_sums,
                bundle_archive_sha256=digest(archive))


def build(base, source, package, archive, sums):
    check(digest(archive) == COMPILER, "wrong compiler")
    tool = base / "compiler.tar.gz"
    shutil.copyfile(archive, tool)
    check(digest(tool) == COMPILER, "bad private compiler")
    trusted = clean_clone(base, source, "trusted", shallow=True)
    kit, release = verified_copy(base, package, sums)
    result = dict(release=release, source_depth=1, historical_objects_present=False, builds={})
    def invoke(label, *args):
        r = subprocess.run(sandbox(base) + [sys.executable, "-IBS", *args], cwd=trusted, env=environment(base),
                           capture_output=True, stdin=subprocess.DEVNULL, timeout=480, text=True)
        print(label, r.returncode, file=sys.stderr, flush=True)
        if r.returncode:
            print((r.stderr or r.stdout)[-1800:].replace(str(base), "$TMP"), file=sys.stderr)
            raise RuntimeError("failed " + label)
        result["builds"][label] = dict(rc=r.returncode, warnings=r.stderr.lower().count("warning:"))
        return r.stdout.strip()
    new = Path(invoke("integrate", "blood/integrate.py", tool))
    check(new.is_relative_to(trusted / ".scratch") and new.name == "toolkit", "bad output")
    def compare():
        expected, actual = payload(kit), payload(new)
        check({n:(m&0o111,h) for n,(m,h) in expected.items()} ==
              {n:(m&0o111,h) for n,(m,h) in actual.items()}, "private build diverges from handoff")
        check(digest(new / "blood-release.json") == RECORD, "rebuilt record mismatch")
    compare()
    for label, candidate in (("offline_rebuilt",new), ("offline_supplied_copy",kit)):
        output = invoke(label, "blood/upgrade/offline.py", candidate, tool)
        check("matches the clean source rebuild" in output and "24 launchers" in output, "missing smoke")
        result["builds"][label]["verified"] = output.splitlines()
    help_text = subprocess.check_output(sandbox(base) + [new/"bin/conductor-install","--help-management"],
                                        cwd=trusted, env=environment(base), text=True)
    check("--upgrade-from" in help_text and "--rollback-to" in help_text, "no management help")
    compare()
    identity(base, trusted, clean=True, shallow=True)
    return dict(result, payload_and_executable_bits_match=True, release_record_preserved=True, management_help=True)


if __name__ == "__main__":
    os.umask(0o077)
    with tempfile.TemporaryDirectory(dir="/private/tmp", prefix="qamig-") as temp:
        base = Path(temp)
        for name in ("home","tmp"):
            (base/name).mkdir()
        print(json.dumps(build(base, *[Path(s).resolve() for s in sys.argv[1:]]), sort_keys=True, indent=2))
