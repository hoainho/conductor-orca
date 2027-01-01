"""Replay ledger result transactions with a local worker-show stub and isolated state."""
from datetime import datetime
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
from uuid import UUID

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tests/compatibility"))
import run as fixture


def replay(folder, launch):
    with tempfile.TemporaryDirectory(prefix="ledger transaction ") as d:
        home = Path(d).resolve()
        env = fixture.setup(home)
        # No real worker process, account or network. Only the exact read query is allowed.
        stub = home / "tools/orca"
        stub.write_text("""#!/usr/bin/env python3
import sys, json, os
assert sys.argv[1:] == ['orchestration','worker-show','--environment','local','--dispatch','fixture-dispatch','--json','--full']
with open("calls.jsonl","a") as out:
    print(json.dumps({"tool":"orca","args":sys.argv[1:]}),file=out)
row = dict(id="fixture-dispatch", taskId="t1", status=os.environ["STATUS"],
           completedAt=1795435260, dispatchedAt=1795435200)
print(json.dumps(dict(ok=True,result=dict(dispatch=row,worker=dict(state="succeeded")))))
""")
        tool = folder / (launch or "bin") / "ledger-append"
        command = [tool] if launch else [sys.executable, "-I", "-B", tool]
        ledger = home / "ledger.jsonl"
        calls = home / "calls.jsonl"
        launch_row = json.loads((home / "record.json").read_text())
        launch_row.update(dispatch_event="dispatch", event_type="update", outcome="pending",
                          task="t1", bot="fixture", lineage="trace")
        results, identifiers = [], {}
        args = "result --profile personal --dispatch fixture-dispatch --outcome "
        accept = args + "accepted --evidence test:green"
        change = args + "send_back --evidence review:correction"
        for operation, status, expected, rows in [
            ("-", "completed", 0, 1),
            (accept, "running", 2, 1),
            (accept, "completed", 0, 2),
            (accept, "completed", 0, 2),
            (change, "completed", 2, 2),
            (change+" --replace 1", "completed", 2, 2),
            (accept+" --replace 2", "completed", 2, 2),
            (change+" --replace 2", "completed", 0, 3),
            (change, "completed", 0, 3),
            (accept+" --replace 2", "completed", 2, 3),
            (accept+" --replace 0", "completed", 2, 3),
        ]:
            calls.unlink(missing_ok=True)
            before = ledger.read_bytes() if ledger.exists() else b""
            p = subprocess.run([*command, *operation.split()], env=dict(env,STATUS=status), cwd=home,
                               input=json.dumps(launch_row).encode(), capture_output=True, timeout=10)
            assert p.returncode == expected, (operation,p.stdout,p.stderr)
            data = ledger.read_bytes()
            lines = [json.loads(line) for line in data.splitlines()]
            assert len(lines)==rows and data.startswith(before), operation
            if expected or len(before.splitlines()) == rows:
                assert data == before
            if not expected:
                assert json.loads(p.stdout) == lines[-1]
            else:
                assert not p.stdout
            for i,row in enumerate(lines[1:],2):
                key = row["run_id"], row["ts"]
                assert UUID(key[0]).version == 4 and datetime.fromisoformat(key[1]).tzinfo
                assert identifiers.setdefault(i,key)==key
                row.update(run_id=f"uuid-{i}",ts=f"time-{i}")
            assert len(set(identifiers.values()))==len(identifiers)
            results.append((p.returncode,p.stderr,lines,ledger.stat().st_mode,
                            calls.read_bytes() if calls.exists() else b""))
        return results


if __name__ == "__main__":
    os.umask(0o077)
    candidate = Path(sys.argv[1]).resolve()
    ref = replay(ROOT, None)
    for launch in (None, "bin", "native-bin"):
        assert ref == replay(candidate,launch)
        print(launch or "compatibility", len(ref), "ledger transitions matched")
