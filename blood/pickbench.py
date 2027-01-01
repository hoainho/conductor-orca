"""AB/BA pick, alert and report process trials, golden comparison and paired resampling."""
import json
import hashlib
from pathlib import Path
import os
import random
import sys
import tempfile

sys.path.insert(0, str(Path(__file__).resolve().parent))
from compare import ROOT, fixture, distribution


def main(candidate, count=201, native=False, public=False, case="pick"):
    os.umask(0o077)
    expected = json.loads((fixture.HERE / "expected.json").read_text())[case]
    step = next(s for s in fixture.cases()["read"] if s[0] == case)
    samples = [[], []]
    with tempfile.TemporaryDirectory(prefix="pick pairs ") as d:
        home = Path(d).resolve()
        env = fixture.setup(home)
        initial = fixture.snapshot(home)
        for i in range(count+6):
            for j in [i%2, 1-i%2]:
                binary = candidate / "native-bin" if native and j else None
                fixture.ROOT = (ROOT, candidate)[j]
                if public:
                    binary = fixture.ROOT / "bin"
                try:
                    actual, ms = fixture.invoke(home, env, binary, initial, *step)
                finally:
                    fixture.ROOT = ROOT
                if actual != expected:
                    sys.exit(f"{case} mismatch at pair {i}, target {j}")
                if i >= 6:
                    samples[j].append(round(ms, 4))
    rng = random.Random(502)
    a,b = map(distribution, samples)
    result = dict(launch="public" if public else "native" if native else "compatibility", pairs=count, warmups=6, v9=a, candidate=b,
                  library_sha256=hashlib.sha256((candidate / "conductor_orca/_native.abi3.so").read_bytes()).hexdigest() if (candidate/"conductor_orca/_native.abi3.so").exists() else None)
    command={"pick":"pick","alert-stub":"quota-alert","report":"report-check"}[case]
    result["executable_sha256"]=hashlib.sha256((candidate / "native-bin" / command).read_bytes()).hexdigest()
    if case != "pick":
        result["case"] = case
    boot = {"p50": [], "p95": []}
    for _ in range(5000):
        indices = rng.choices(range(count), k=count)
        left, right = [distribution([values[n] for n in indices]) for values in samples]
        for p in boot:
            boot[p].append(right[p]-left[p])
    for p, draws in boot.items():
        draws.sort()
        result[p] = dict(delta_ms=round(b[p]-a[p],4),
                         percentile_95_interval_ms=[round(draws[i],4) for i in (124,4874)])
        print(p, a[p], b[p], result[p], file=sys.stderr)
    return result


if __name__ == "__main__":
    import argparse
    parser = argparse.ArgumentParser()
    parser.add_argument("candidate", type=Path)
    parser.add_argument("--case", choices=("pick","alert-stub","report"), default="pick")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--native", action="store_true")
    mode.add_argument("--public", action="store_true")
    opts = parser.parse_args()
    print(json.dumps(main(opts.candidate.resolve(), native=opts.native, public=opts.public, case=opts.case), indent=2))
