"""Offline validation and provisional scoring. Accept aggregate counts only."""
import argparse
from collections import defaultdict
from hashlib import sha256
import json
import math
from pathlib import Path
import statistics

HERE = Path(__file__).resolve().parent
SPEC = json.loads((HERE/"protocol.json").read_text())
V9 = "a01d6901ace54cdda7a54cd919b7b14318f0b0c346009107b2f1f1ecd87ebb69"
ORIGINS = ("main", "v9")
LIFE = ["append-to-recall", "status", "recall", "interrupted", "recover-uninstall",
        "recover-plan", "recover-install", "recover-verify", "outage", "restored",
        "timeout", "timeout-retry"] + [
            f"from-{origin}-{action}" for origin in ORIGINS for action in
            ("historical-verify", "plan", "upgrade", "verify", "rollback-plan", "rollback", "restored-verify")]
HISTORY = {"bench-cb97470a.json": "f38d824bded6345a671a0fae86e39def3181d8bf52e6745d193385d1d9760369",
           "bench-3da4.json": "61a83fdb46bb52dd210f38231822b719c870d7319a0af50aa65c33d091458250"}


def digest(path):
    return sha256(path.read_bytes()).hexdigest()


def stats(xs):
    assert xs and all(math.isfinite(x) and x >= 0 for x in xs)
    return [len(xs), statistics.median(xs), sorted(xs)[math.ceil(.95*len(xs))-1]]


def historical():
    for name, want in HISTORY.items():
        path = HERE.parents[1]/"upgrade"/name
        assert digest(path) == want
        data = json.loads(path.read_bytes())
        assert data["identity"]["v9"] == V9 and data["identity"]["control"] == SPEC["control_sha256"]
        print(name, data["identity"]["release"])
        for case in ("help", "plan", "fresh", "repeat", "policy", "verify"):
            parts = []
            for arm in SPEC["arms"]:
                row = data["metrics"][arm][case]
                n, med, high = stats(row["ms"])
                assert n == row["n"] == 31 and [med, high] == [row["p50"], row["p95"]]
                parts.append(f"{arm} n={n} {med:.2f}/{high:.2f}")
            print(case, *parts)


def validate(d, archived=False):
    assert d["completed"] is True and d["service"]["stopped"] is True
    if archived:
        # Only for the exact historical smoke artifact, never for scoring.
        assert d["dedicated"] is False
        for key in SPEC.keys()-{"pins","dependencies"}:
            assert SPEC[key] == d["protocol"][key]
    else:
        assert d["protocol"] == SPEC
    assert d["installer_sha256"] == dict(v9=V9, control=SPEC["control_sha256"], release=d["release_sha256"])
    assert len(set(d["installer_sha256"].values())) == 3
    assert set(d["implementation"]) == {"blood/ops_ux/comparison/compare_ops.py",
           "blood/ops_ux/comparison/protocol.json", "blood/ops_ux/communication.py",
           "blood/ops_ux/queue_check.py", "blood/PLAN.md"}
    for rel, want in {**d["implementation"], **SPEC["pins"]}.items():
        path = Path(rel)
        assert path.parts[0] in ("blood", "tests") and ".." not in path.parts
        if not archived:
            assert digest(HERE.parents[2]/path) == want, rel
    t = SPEC["iterations"]
    normal = t["normal"] if d["dedicated"] else t["smoke"]
    picks = t["pick"] if d["dedicated"] else normal
    expected = {(case, arm): picks if case in ("pick", "installed-pick") else normal
                for case in SPEC["paired"]+SPEC["setup"] for arm in SPEC["arms"]}
    expected.update({(case, "release"): normal for case in LIFE})
    grouped = defaultdict(dict)
    for row in d["samples"]:
        key = row["case"], row["arm"]
        assert row["iteration"] not in grouped[key]
        assert row["exit"] == {"interrupted":5, "outage":3, "timeout":3}.get(row["case"], 0)
        assert row["wall_ms"] > 0
        grouped[key][row["iteration"]] = row
    assert grouped.keys() == expected.keys()
    results = {}
    for key, n in expected.items():
        assert set(grouped[key]) == set(range(n)), key
        rows = list(grouped[key].values())
        results[key] = stats([r["wall_ms"] for r in rows])
        if key[0] != "append-to-recall":
            stats([r["cpu_ms"] for r in rows])
    assert len(d["disk"]) == normal*5
    for r in d["disk"]:
        if "origin" in r:
            assert r["documents"] == r["vectors"] == 1 and r["index_bytes"] and r["backup_bytes"]
    return results, grouped


def stars(key, value):
    assert math.isfinite(value) and 0 <= value and (key == "latency" or value <= 1)
    for i, cut in enumerate(SPEC["scoring"][key]):
        if (value <= cut if key == "latency" else value >= cut):
            return 5-i
    return 1


def assess(dedicated, worst, proof):
    # Only a reviewed independent aggregate can certify that full coverage was reached.
    values = dict.fromkeys(SPEC["scoring"])
    forbidden = proof.get("violation", None)
    assert forbidden is None or type(forbidden) is bool
    if forbidden:
        values["isolation"] = 1
    if dedicated:
        if proof.get("latency_paths_complete") is True:
            values["latency"] = stars("latency", worst)
        groups = dict(workflow=("frozen","commands","routes","migration","rollback","communication","management"),
                      recovery=("interruption","outage","timeout","replay","duplicate"),
                      isolation=("reads","writes","payloads"))
        for key, required in groups.items():
            if key not in proof or (key == "isolation" and forbidden is not False):
                continue
            totals = proof[key]
            if not set(totals).issubset(required):
                raise ValueError("unexpected evidence categories")
            if set(totals) != set(required):
                continue
            for name, (passed, count) in totals.items():
                assert type(passed) is type(count) is int and 0 <= passed <= count and count > 0
                if name in ("commands","routes"):
                    assert count == {"commands":24,"routes":7}[name]
            passed, cases = map(sum, zip(*totals.values()))
            values[key] = stars(key, passed/cases)
        if "retrieval" in proof:
            r = proof["retrieval"]
            assert set(r) == {"sum_f1_at_5","queries","top1_correct"}
            assert type(r["queries"]) is type(r["top1_correct"]) is int
            assert 0 <= r["top1_correct"] <= r["queries"] and r["queries"] > 0
            values["retrieval"] = stars("retrieval", r["sum_f1_at_5"]/r["queries"])
    return values, statistics.mean(values.values()) if all(values.values()) else None


def report(path, evidence):
    data = json.loads(path.read_bytes())
    archived = digest(path) == "eef94d4ed4f483f5b9707b4bb1a8207e69a6cc6bd4dee7be16b96d75ebaa5999"
    result, grouped = validate(data, archived)
    print("SHA-256", data["release_sha256"], "n", len(data["samples"]), "dedicated", data["dedicated"])
    print("ms  n  p50/p95  CPU p50  Δ p50/p95 so với v9 và Blood đối chứng")
    ratios = []
    for (case, arm), (n, med, high) in result.items():
        cpu = [x["cpu_ms"] for x in grouped[case,arm].values() if "cpu_ms" in x]
        line = [case, arm, n, f"{med:.2f}/{high:.2f}", f"{statistics.median(cpu):.2f}" if cpu else "—"]
        if arm == "release" and (case, "v9") in result:
            for base in ("v9","control"):
                _, a, b = result[case,base]
                line.append(f"{med/a-1:+.1%}/{high/b-1:+.1%}")
                if case in SPEC["paired"] and base == "v9":
                    ratios.extend([med/a, high/b])
        print(*line)
    for arm in SPEC["arms"]:
        for label, cases in [("fresh", ["plan","fresh","verify"])] + ([
            (f"{o}-{op}", [f"from-{o}-{p}" for p in paths]) for o in ORIGINS
            for op, paths in [("upgrade",["historical-verify","plan","upgrade","verify"]),
                              ("restore",["rollback-plan","rollback","restored-verify"])]
        ] if arm == "release" else []):
            print("Tổng", arm, label, stats([sum(grouped[k,arm][i]["wall_ms"] for k in cases)
                                            for i in grouped[cases[0],arm]]))
    proof = {}
    if evidence:
        proof = json.loads(evidence.read_bytes())
        assert proof["release_sha256"] == data["release_sha256"] and proof["run_sha256"] == digest(path)
        assert set(proof) <= {"release_sha256","run_sha256","violation","latency_paths_complete",
                             "workflow","recovery","isolation","retrieval"}
    scores, mean = assess(data["dedicated"], max(ratios), proof)
    print("Phòng thử nghiệm", scores, "Trung bình", mean, "Chưa xác nhận phát hành")
    if data["dedicated"]:
        print("Tỷ số lớn nhất trong các cặp đo", max(ratios))
    if proof:
        for row in ("workflow", "isolation", "recovery"):
            if row in proof and scores[row] and not (row=="isolation" and proof.get("violation")):
                count, total = map(sum, zip(*proof[row].values()))
                print(row, count, "/", total)
        if scores["retrieval"]:
            r = proof["retrieval"]
            print("F1@5", r["sum_f1_at_5"], "/", r["queries"], "Top 1", r["top1_correct"], "/", r["queries"])
        if proof.get("violation"):
            print("Chặn nghiệm thu do vi phạm cách ly")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("run", type=Path, nargs="?")
    parser.add_argument("--historical", action="store_true")
    parser.add_argument("--evidence", type=Path)
    args = parser.parse_args()
    if not __debug__ or not (args.run or args.historical) or (args.evidence and not args.run):
        parser.error("enable assertions, provide a run or --historical")
    if args.historical:
        historical()
    if args.run:
        report(args.run, args.evidence)
