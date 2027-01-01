"""Paired end-to-end trials with the same interpreter, calls, and goldens."""
import argparse
import hashlib
import json
import math
import os
from pathlib import Path
import platform
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tests/compatibility"))
import run as fixture


def distribution(samples):
    values = sorted(samples)
    return {"raw_ms": samples, "min": values[0], "max": values[-1],
            **{f"p{p}": values[math.ceil(len(values)*p/100)-1] for p in (50, 90, 95)}}


def main(candidate, count, native=False, public=False):
    os.umask(0o077)
    expected = json.loads((fixture.HERE / "expected.json").read_text())
    steps = [s for s in fixture.cases()["read"] if s[0] in fixture.BENCH]
    targets = [("v9", ROOT), ("candidate", candidate)]
    samples = {s[0]: {key: [] for key, _ in targets} for s in steps}
    with tempfile.TemporaryDirectory(prefix="paired runs ") as d:
        home = Path(d).resolve()
        env = fixture.setup(home)
        initial = fixture.snapshot(home)
        for i in range(count+2):
            offset = i % len(steps)
            for step in steps[offset:] + steps[:offset]:
                name = step[0]
                for key, folder in (targets if i % 2 == 0 else targets[::-1]):
                    # Public pairs include each command’s own shebang and launcher.
                    # This runner is single-threaded. Do not rewrite the reference runner.
                    binary = candidate / "native-bin" if native and key == "candidate" else None
                    if public:
                        binary = folder / "bin"
                    fixture.ROOT = folder
                    try:
                        observation, ms = fixture.invoke(home, env, binary, initial, *step)
                    finally:
                        fixture.ROOT = ROOT
                    if observation != expected[name]:
                        raise SystemExit(f"observation mismatch: {key} {name}")
                    if i >= 2:
                        samples[name][key].append(round(ms, 4))
    measured = {}
    for name, sample in samples.items():
        result = {k: distribution(v) for k, v in sample.items()}
        result["p50_delta_percent"] = round(100*(result["candidate"]["p50"]/result["v9"]["p50"]-1), 2)
        measured[name] = result
        print(name, result["v9"]["p50"], result["candidate"]["p50"], result["p50_delta_percent"], file=sys.stderr)
    library = candidate / "conductor_orca/_native.abi3.so"
    return dict(launch="public" if public else "native" if native else "compatibility", samples=count, warmups=2, machine=platform.machine(), system=platform.system(),
                release=platform.release(), python=platform.python_version(), cpus=os.cpu_count(),
                library_sha256=hashlib.sha256(library.read_bytes()).hexdigest() if library.exists() else None, cases=measured)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("candidate", type=Path)
    parser.add_argument("--samples", type=int, default=31)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--native", action="store_true")
    mode.add_argument("--public", action="store_true")
    opts = parser.parse_args()
    if opts.samples <= 0:
        parser.error("positive sample count required")
    print(json.dumps(main(opts.candidate.resolve(), opts.samples, opts.native, opts.public), indent=2))
