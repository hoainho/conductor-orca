"""Verify the complete frozen integration before using any local executables."""
import json
import os
from pathlib import Path
import shutil
import sys
import tempfile

sys.path.insert(0, str(Path(__file__).resolve().parent))
from private_service import digest, verify_dependencies

HEAD = "61b118af88c4d0ac9758e32be0d4a5139fa918cd"
TREE = "74c9207d64f3584a6000b929793b2e7ee98ef1c6"
PARENT = "11074fd3ab32d6c6aeacefaa41b65c354d1397b1"
BASE = "844e5a0427026e605097df9c1ef7f3b1f6049fee"
MANIFEST = "80ca4189760f95e41bc3e94d734c6ce1215f57b96c5367cb6e69219deb787e72"
ARCHIVE = "495361935e23334ebb7685777033dc9eae452a3c032651008f7455cf2caf0f67"
NATIVE = "4363bb3d65a048e19447b3639995e0470268048f1db6da83159803ae664fbfe9"
SHIM = "1911d11532515d3bb97a2482d9698692791a0ae43bb29f586c07e7d4b3c5ecc9"
GUIDE = "3a02dfc0c8bf19575c4bf439ae1b364732db97ee63f2192b925ed7f1fab8b268"


INTEGRATED = "4ccf502dd8efea161ee434bd1cf34797230ec6c5"
NEW_NATIVE = "9c68556ed78620fedac798b9a37480b1ca4296e4077a7e17de80d22b5c7decbb"
NEW_GUIDE = "088f96ba010cf2d0935df27a82cc15f7e1cdb3e0ae2242076f270530898d0404"
NEW_TREE = "08fb45fc3d0f540fd851b2b74aec29594a14ea90"
NEW_RECORD = "0bb9eafad3705c1ab5a782b693c5c465f3609663650b2f9e708a860267bde3f2"
NEW_SUMS = "c2f383a1868e1e5f460631ece7b9d617255f5d85330fddaeef25d182f8222f18"
NEW_ARCHIVE = "45610d02d1ab50f2a02eb34fa09f5cca85f3b54a930f2f5b0b7bc73a2400362a"


def copy_verified(base, source):
    from run import check, git, mode, sha
    from package_check import HEAD as PACKAGED_HEAD, copy_handoff
    if git(base, "-C", source, "rev-parse", "HEAD") == PACKAGED_HEAD:
        return copy_handoff(base, source)
    if git(base, "-C", source, "rev-parse", "HEAD") == INTEGRATED:
        from package_check import verify_bundle, COMPILER
        kit, info = _frozen(base, source, INTEGRATED, NEW_TREE, "ec50c3f3b941ff154944c4035de038700083afec",
                            NEW_SUMS, NEW_ARCHIVE, NEW_NATIVE, NEW_GUIDE, 305)
        verify_bundle(source, info, NEW_SUMS)
        record = kit / "blood-release.json"
        check(digest(record) == NEW_RECORD, "wrong release record")
        obj = json.loads(record.read_bytes())
        check([obj[k] for k in ("commit", "tree", "compiler_archive_sha256", "executable_sha256",
                                "shim_sha256", "guide_sha256")] ==
              [INTEGRATED, NEW_TREE, COMPILER, NEW_NATIVE, SHIM, NEW_GUIDE], "release fields")
        info.update(release_record_sha256=NEW_RECORD, commits_above_main=12)
        return kit, info
    return _frozen(base, source, HEAD, TREE, PARENT, MANIFEST, ARCHIVE, NATIVE, GUIDE, 292)


def _frozen(base, source, HEAD, TREE, PARENT, MANIFEST, ARCHIVE, NATIVE, GUIDE, count):
    from run import check, git, mode, sha
    root = source.parent
    sums = root / "SHA256SUMS"
    check(source.name == "toolkit" and digest(sums) == MANIFEST, "unexpected frozen manifest")
    pairs = [s.split("  ", 1) for s in sums.read_text().splitlines()]
    expected = {name: value for value, name in pairs}
    check(len(pairs) == len(expected) == count and expected.pop("toolkit.tar") == ARCHIVE
          and digest(root / "toolkit.tar") == ARCHIVE, "archive mismatch")
    files = {}
    for p in source.rglob("*"):
        check(not p.is_symlink() and (p.is_file() or p.is_dir()), "unsupported entry")
        if p.is_file():
            files[str(p.relative_to(source))] = (mode(p), digest(p))
    payload = {k: v for k, v in files.items() if not k.startswith(".git/")}
    check({"toolkit/" + k: v[1] for k, v in payload.items()} == expected, "manifest or file set")
    for rel, value in {"native-bin/conductor-install": NATIVE, "libexec/conductor-memory": NATIVE,
                       "bin/conductor-install": SHIM, "docs/blood-upgrade.md": GUIDE}.items():
        check(payload[rel][1] == value, "bad pin " + rel)
    check(digest(Path(__file__).resolve().parents[1] / "upgrade/instance.sh") ==
          payload["blood/upgrade/instance.sh"][1], "service launcher drift")
    def provenance(path):
        def g(*args):
            return git(base, "-C", path, *args)
        check(g("rev-parse", "--show-toplevel") == str(path), "not a standalone installation")
        check(g("log", "-1", "--format=%H %T %P") == f"{HEAD} {TREE} {PARENT}", "wrong git ancestry")
        if HEAD == INTEGRATED:
            g("merge-base", "--is-ancestor", BASE, HEAD)
            check(g("rev-list", "--count", BASE + "..HEAD") == "12", "wrong main history")
        else:
            check(g("log", "-1", "--format=%P", PARENT) == BASE, "wrong main parent")
        g("fsck", "--full", "--no-reflogs")
        g("diff", "--cached", "--quiet", "HEAD")
        return dict(modified=len(g("diff", "--name-only", "HEAD").splitlines()),
                    untracked=len(g("ls-files", "--others", "--exclude-standard").splitlines()))
    changes = provenance(source)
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
    check(provenance(kit) == changes, "private git mismatch")
    for rel, facts in files.items():
        p = kit / rel
        check((mode(p), digest(p)) == facts and not p.samefile(source / rel), "bad private copy")
    check((kit / "native-bin/conductor-install").samefile(kit / "libexec/conductor-memory"),
          "private hard links missing")
    return kit, dict(base_commit=HEAD, git_tree=TREE, parent=PARENT, main=BASE, overlay=changes,
                     manifest_sha256=MANIFEST, manifest_entries=len(pairs), archive_sha256=ARCHIVE,
                     files=len(payload), private_copy_verified=True, git_fsck="pass",
                     content_modes_sha256=sha(json.dumps(payload, sort_keys=True).encode()),
                     installer_sha256=NATIVE, provider_sha256=NATIVE, shim_sha256=SHIM, guide_sha256=GUIDE)


if __name__ == "__main__":
    os.umask(0o077)
    with tempfile.TemporaryDirectory(dir="/private/tmp", prefix="qamig-") as tmp:
        base = Path(tmp)
        for subdir in ("home", "tmp"):
            (base / subdir).mkdir()
        kit, release = copy_verified(base, Path(sys.argv[1]).resolve())
        deps = Path(sys.argv[2])
        print(json.dumps(dict(release=release, dependencies=verify_dependencies(deps / "pg", deps / "nano-brain")),
                         indent=2, sort_keys=True))
