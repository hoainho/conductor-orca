"""Dry-run the next frozen layout with this verified package, never the user tree."""
import json
import os
from pathlib import Path
import sys
import tarfile
import tempfile

sys.path.insert(0, str(Path(__file__).resolve().parent))
from package_check import payload, verify_bundle, RECORD
from private_service import digest
from run import check, stage


def exercise(base, source):
    for n in ("tmp","home"):
        (base/n).mkdir()
    candidate, release = stage(base, source)
    root = base/"synthetic"
    root.mkdir()
    kit = candidate.rename(root/"toolkit")
    sums, archive = root/"SHA256SUMS", root/"toolkit.tar"
    with tarfile.open(archive, "w") as tar:
        tar.add(kit, arcname="toolkit")
    files = payload(kit)
    rows = [f"{files[rel][1]}  toolkit/{rel}\n" for rel in sorted(files)]
    rows.append(f"{digest(archive)}  toolkit.tar\n")
    sums.write_text("".join(rows))
    pin = digest(sums)
    os.environ["QA_MIGRATION_BUNDLE_SUMS_SHA256"] = pin
    verified, info = stage(base, kit)
    check(info["bundle_entries"] == 294 and digest(verified/"blood-release.json") == RECORD, "frozen record")
    checks = {"synthetic_frozen_archive":"pass"}
    def reject(label, expected, trusted):
        try:
            verify_bundle(kit, {}, trusted)
        except AssertionError as exc:
            check(str(exc) == expected, "wrong reason " + str(exc))
            checks[label] = "pass"
        else:
            raise AssertionError("unexpected acceptance " + label)
    sums.write_text("".join(row for row in rows if "blood-release.json" not in row))
    reject("missing_release_record", "bundle checksum pin", pin)
    reject("missing_record_with_new_manifest_hash", "bundle file set", digest(sums))
    sums.write_text("".join(rows))
    with archive.open("ab") as f:
        f.write(b"changed fixture")
    reject("changed_archive","bundle archive mismatch",pin)
    return dict(release=release, cases=checks, synthetic_archive=True,
                manifest_entries=info["bundle_entries"], release_record_retained=True)


if __name__ == "__main__":
    os.umask(0o077)
    with tempfile.TemporaryDirectory(prefix="qamig-",dir="/private/tmp") as tmp:
        print(json.dumps(exercise(Path(tmp),Path(sys.argv[1]).resolve()),indent=2,sort_keys=True))
