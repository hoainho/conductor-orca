"""AB/BA pick process trials, golden comparison and paired resampling."""
import json
import hashlib
from pathlib import Path
import os
import random
import sys
import tempfile

sys.path.insert(0, str(Path(__file__).resolve().parent))
from compare import ROOT, fixture, distribution


def main(candidate, count=201, native=False, public=False):
    os.umask(0o077)
    expected = json.loads((fixture.HERE / "expected.json").read_text())["pick"]
    step = next(s for s in fixture.cases()["read"] if s[0] == "pick")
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
                    sys.exit(f"pick mismatch at pair {i}, target {j}")
                if i >= 6:
                    samples[j].append(round(ms, 4))
    rng = random.Random(502)
    a,b = map(distribution, samples)
    result = dict(launch="public" if public else "native" if native else "compatibility", pairs=count, warmups=6, v9=a, candidate=b,
                  library_sha256=hashlib.sha256((candidate / "conductor_orca/_native.abi3.so").read_bytes()).hexdigest())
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
    print(json.dumps(main(Path(sys.argv[1]).resolve(), native="--native" in sys.argv[2:], public="--public" in sys.argv[2:]), indent=2))
