"""Exercise the separate health scorecard against v9 and candidate output, offline."""
import json
from pathlib import Path
import subprocess
import sys
import tarfile
import tempfile

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tests/compatibility"))
import run as fixture

HEALTH = "8a09b0b7dd936f0db18eaed49a3811cc3d7f5b2f"


def exercise(folder, health, home, native=False):
    home.mkdir()
    env = fixture.setup(home)
    ledger = home / "ledger.jsonl"
    env["JEV_LOG"] = str(home / "judge.log")
    sample = json.loads((home / "record.json").read_text())
    sample.update(task="t1", bot="fixture", lineage="job", run_status="succeeded",
                  dispatch_status="completed", completed_at="2026-11-23T12:01:00Z")

    def call(command, *args):
        argv = [command, *args] if command.parent.name == "native-bin" else [sys.executable, "-I", "-B", command, *args]
        r = subprocess.run(argv, cwd=home, env=env,
                           capture_output=True, stdin=subprocess.DEVNULL, timeout=10, check=True)
        assert not r.stderr, r.stderr
        return r.stdout

    def event(i, **kwargs):
        row = dict(sample, run_id=f"aaaaaaaa-bbbb-4ccc-8ddd-{i:012d}")
        row.update(kwargs)
        fixture.write(home / "event.json", row)
        return call(folder / ("native-bin" if native else "bin") / "ledger-append", "event.json")

    args = ["--no-gh", "--now", "2026-11-24T00:00:00Z", "--since", "7d"]
    tool = health / "bin/scorecard"
    observations = [(b"", b"", call(tool, *args), call(tool, *args, "--json"))]
    for i, data in enumerate([
        dict(dispatch_event="dispatch", event_type="update", outcome="pending"),
        dict(dispatch_event="result", event_type="verdict", result_evidence="test:green"),
        dict(dispatch_event="result", event_type="verdict", replaces_line=2,
             outcome="send_back", result_evidence="review:revision"),
    ], 1):
        receipt = event(i, **data)
        observations.append((receipt, ledger.read_bytes(), call(tool, *args), call(tool, *args, "--json")))
    # Boundary, earlier window, malformed rows and a judge join. No GH calls.
    judge = dict(profile=sample["company"], item=sample["item"], purpose="review",
                 ts="2026-11-23T11:00:00Z", answers={"q": {"choice": "pass"}})
    (home / "judge.log").write_text("broken\n" + json.dumps(judge) + "\n")
    with ledger.open("a") as stream:
        stream.write("broken\n[]\n")
        for ts in ("2026-11-16T23:59:59Z", "2026-11-17T00:00:00Z", "2026-11-24T00:00:00Z"):
            stream.write(json.dumps(dict(sample, ts=ts, item="boundary", outcome="failed")) + "\n")
    observations.append((b"", ledger.read_bytes(), call(tool, *args), call(tool, *args, "--json")))
    invalid = subprocess.run([sys.executable, "-I", "-B", tool, *args[:-1], "bad"],
                             cwd=home, env=env, capture_output=True, stdin=subprocess.DEVNULL, timeout=10)
    assert invalid.returncode == 2 and not invalid.stdout and b"bad duration" in invalid.stderr
    calls = (home / "calls.jsonl").read_text().splitlines()
    observations.append([json.loads(line) for line in calls])
    observations.append((invalid.returncode, invalid.stdout, invalid.stderr))
    return observations


def main():
    with tempfile.TemporaryDirectory() as d:
        base = Path(d).resolve()
        health = base / "health"
        with tempfile.TemporaryFile(dir=base) as f:
            subprocess.run(["git", "archive", HEALTH, "bin/scorecard", "conductor_orca", "config/health.json"],
                           stdout=f, cwd=ROOT, check=True)
            f.seek(0)
            with tarfile.open(fileobj=f) as tree:
                tree.extractall(health, filter="data")
        reference = exercise(ROOT, health, base / "v9")
        candidate = exercise(Path(sys.argv[1]).resolve(), health, base / "candidate")
        direct = exercise(Path(sys.argv[1]).resolve(), health, base / "native", native=True)
        assert direct == candidate == reference
        for stage, observation in zip(("missing", "launch", "accepted", "send_back replacement", "mixed"), reference):
            profile = json.loads(observation[3])["profiles"]["personal"]
            data = profile["current"]
            print(stage, {k: data[k] for k in ("lines", "accepted", "first_pass_acceptance")})
            if stage == "send_back replacement":
                assert data["accepted"] == 1 and data["first_pass_acceptance"] == 0.5
        assert profile["previous"]["lines"] == 1 and data["lines"] == 4
        assert data["jev_agreement"] == {"pairs": 1, "agreement": 1.0}
        print("Jev agreement", data["jev_agreement"], "bad duration exit", reference[-1][0])


if __name__ == "__main__":
    main()
