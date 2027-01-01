"""Compare exact unittest IDs and outcomes, including skips and failures."""
from collections import Counter
import hashlib
import json
from pathlib import Path
import re
import sys


def collect(logs):
    rows = {}
    for path in logs:
        text = Path(path).read_text()
        tests = re.findall(r"^test_\w+ \((tests\.[^\n)]+)\)(?:\n[^\n]*)? \.\.\. (ok|FAIL|ERROR|skipped[^\n]*)$", text, re.M)
        counts = re.findall(r"^Ran (\d+) tests in ", text, re.M)
        if counts != [str(len(tests))] or not re.search(r"^(OK|FAILED)\b", text, re.M):
            sys.exit(f"unparsed or incomplete test log {path}")
        for test, status in tests:
            if test in rows:
                sys.exit(f"duplicate test {test}")
            rows[test] = status
    if not rows:
        sys.exit("no test results")
    return rows


def summary(rows):
    modules = {}
    for test, status in sorted(rows.items()):
        modules.setdefault(test.split(".")[1], Counter())[status.split()[0]] += 1
    return dict(selected=len(rows), modules=len(modules),
                totals=Counter(v.split()[0] for v in rows.values()),
                id_status_sha256=hashlib.sha256(json.dumps(rows, sort_keys=True).encode()).hexdigest(),
                nonpassing={k: v for k, v in sorted(rows.items()) if v != "ok"},
                by_module=modules)


if __name__ == "__main__":
    sep = sys.argv.index("--")
    left = collect(sys.argv[1:sep])
    right = collect(sys.argv[sep+1:])
    changes = {k: [left.get(k), right.get(k)] for k in sorted(left.keys() | right.keys())
               if left.get(k) != right.get(k)}
    print(json.dumps(dict(v9=summary(left), candidate=summary(right), differences=changes), indent=2))
    sys.exit(bool(changes))
