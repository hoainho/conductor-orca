"""In-process diagnostic costs, including Python/native conversion."""
import hashlib
import json
from pathlib import Path
import sys
from time import perf_counter_ns
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
from compare import ROOT, distribution
from differential import load


def main(candidate, count=31):
    sys.path.insert(0, str(ROOT))
    reference = load("reference", ROOT)
    native = load("candidate", candidate)
    document = json.dumps([dict(text='"\\[[[]]]', items=[1, 2, 3])] * 5000)
    status = b"".join(b" M file-%d\0R  file-%d\0old-%d\0" % (i, i, i) for i in range(1024))
    times = [float(100 * i + 1200 * (i // 19)) for i in range(8192)]
    attributes = {"fixture-%d" % i: i for i in range(256)}
    rows = [((str(i // 64), "fixture", None), {k: i for k in reference.observer.COUNTS["omp"].values()}, None)
            for i in range(8192)]
    paths = [f"src/p{i % 64:02d}/lib/f{i}.py" for i in range(512)]
    patterns = [f"src/p{i:02d}/**/*.py" for i in range(64)]
    work = {
        "scope-512x64": (lambda: [p for p in paths if not reference.scope.matches(p, patterns)],
                         lambda: native.scope.evaluate(patterns, paths)[1]),
        "session-8192": (lambda: sum(b-a for a,b in zip(times,times[1:]) if b-a > 900),
                         lambda: native._blood.gaps(times, 900)),
    }
    for name, operation in {
        "observer-8192": lambda m: m.observer.usage_summary("omp", [None], None),
        "status-3072": lambda m: m.disk_gc.status_paths(status),
        "otel-256": lambda m: m.otel._attributes(attributes, 9),
        "depth-5000": lambda m: m.glue.json_depth_ok(document),
    }.items():
        work[name] = (lambda op=operation: op(reference), lambda op=operation: op(native))
    result = {}
    with (patch.object(reference.observer, "_usage_rows", return_value=rows),
          patch.object(native.observer, "_usage_rows", return_value=rows)):
        for name, functions in work.items():
            samples = [[], []]
            for i in range(count+2):
                outputs = []
                for j in [i%2, 1-i%2]:
                    start = perf_counter_ns()
                    value = functions[j]()
                    elapsed = perf_counter_ns() - start
                    outputs.append(value)
                    if i >= 2:
                        samples[j].append(round(elapsed/1e6, 6))
                assert outputs[0] == outputs[1], name
            a,b = [distribution(s) for s in samples]
            result[name] = dict(v9=a, candidate=b, p50_delta_percent=round(100*(b["p50"]/a["p50"]-1),2))
            print(name, a["p50"], b["p50"], result[name]["p50_delta_percent"], file=sys.stderr)
    library = candidate / "conductor_orca/_native.abi3.so"
    return dict(samples=count, warmups=2, library_sha256=hashlib.sha256(library.read_bytes()).hexdigest(), cases=result)


if __name__ == "__main__":
    print(json.dumps(main(Path(sys.argv[1]).resolve()), indent=2))
