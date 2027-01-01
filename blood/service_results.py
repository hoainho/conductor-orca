"""Retain raw failures, including successful method discovery with failed subtests."""
import json,re,sys
from pathlib import Path
sys.path.insert(0,str(Path(__file__).resolve().parent))
from results import summary

def parsed(paths):
    rows={}
    diagnostics=[]
    for path in paths:
        text=Path(path).read_text()
        counts=re.findall(r"^Ran (\d+) tests in ",text,re.M)
        assert len(counts)==1 and re.search(r"^(OK|FAILED)\b",text,re.M)
        # A failed subtest leaves the parent line empty. Fold failures by
        # method identity and retain every child name and failure count too.
        body=text.split("\n======")[0]
        matches=list(re.finditer(r"^test_\w+ \((tests\.[^\n)]+)\)",body,re.M))
        matches=[m for i,m in enumerate(matches) if not i or m.group(1)!=matches[i-1].group(1)]
        assert len(matches)==int(counts[0]),(path,counts,len(matches))
        count=0
        for i,m in enumerate(matches):
            name=m.group(1)
            batch=body[m.start():matches[i+1].start() if i+1<len(matches) else len(body)]
            results=re.findall(r" \.\.\. (ok|FAIL|ERROR|skipped[^\n]*)$",batch,re.M)
            assert results and name not in rows,(name,batch)
            failures=[r for r in results if r in ("FAIL","ERROR")]
            rows[name]="ERROR" if "ERROR" in failures else "FAIL" if failures else results[0]
            count+=len(failures)
        totals=sum(int(n) for n in re.findall(r"(?:failures|errors)=(\d+)",text))
        assert count==totals,(path,count,totals)
        diagnostics.append(dict(shard=Path(path).name,events=count,account_denials=len(re.findall(r"Operation not permitted: [^\n]*?route-decisions[.]jsonl",text)),nonpassing=[line.strip() for line in body.splitlines() if line.endswith((" ... FAIL"," ... ERROR"))]))
    return rows,diagnostics

def run(left,right):
    a,first=parsed(left);b,second=parsed(right)
    assert set(a)==set(b)
    print(json.dumps(dict(v9=summary(a),candidate=summary(b),diagnostics=[first,second],
        differences={k:[a[k],b[k]] for k in sorted(a) if a[k]!=b[k]}),indent=2))
if __name__=="__main__":
    i=sys.argv.index("--")
    run(sys.argv[1:i],sys.argv[i+1:])
