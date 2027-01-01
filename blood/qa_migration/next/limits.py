"""Discovery only. Real old installers, no service, no endpoint, no synthetic manifest."""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time

sys.path.insert(0,str(Path(__file__).resolve().parent))
from support import Observed, observe, verified
from frozen import INTEGRATED
from run import PINS, UP, check, checkout, tree, same, sha

MAX=16*1024*1024
GROWTH="a002006018c7d82affca16749bba05dadd46e7b6"
TOPICS=("quota","routing","storage","ledger","checkpoint","installer","reporting","recovery",
        "permissions","scheduling","performance","verification")
TYPES={"documents.jsonl":("document","requirements"),"decisions.jsonl":("decision","retain"),
       "checkpoints.jsonl":("outcome","passed"),"outcomes.jsonl":("outcome","passed")}


def wire(v):
    return json.dumps(v,sort_keys=True,separators=(",",":"),ensure_ascii=False).encode()


def typed(c):
    for name,(kind,fact) in TYPES.items():
        with (c.state/name).open("xb") as f:
            for topic in TOPICS:
                f.write(wire(dict(kind=kind,fact=fact,topic=topic,approved=True))+b"\n")


def bank(c, count=8194, scoped=False, controls=False):
    """Keep the two genuine historical rows. Generate once, validate all with the pinned schema."""
    rows=c.ledger.read_bytes().splitlines()
    check(len(rows)==2,"seed")
    seed=json.loads(rows[0])
    for i in range(2,count):
        row=dict(seed,item=90000+i,dispatch="ctx_capacity_"+str(i))
        if controls and i in (4096,8192):
            row["outcome"]="failed" if i==4096 else "abandoned"
        if scoped and i>=3:
            row["worktree_path"]=str(c.root/"unregistered")
        rows.append(wire(row))
    validator="""
import sys,json
sys.path.insert(0,sys.argv[1])
from conductor_orca.schema import load_schema,validate_node
s=load_schema('ledger-line')
keys=set()
for line in sys.stdin.buffer:
    row=json.loads(line)
    errors=validate_node(row,s,s)
    if errors or row['dispatch'] in keys or row['policy_commit']!=sys.argv[2]:
        raise ValueError("invalid synthetic row")
    keys.add(row['dispatch'])
print(len(keys))
"""
    p=subprocess.run(**c.command([sys.executable,"-IB", "-c",validator,c.old,c.rev],False),
                     input=b"\n".join(rows),capture_output=True,timeout=20)
    check(p.returncode==0 and p.stdout.strip()==str(count).encode(),"historical schema validation failed")
    return rows


def make(c,raw):
    c.ledger.write_bytes(raw)
    c.prior=tree(c.state,identity=True)
    c.continuity()


def items(dense,scoped):
    for count in (512,513,8192,8193,8194):
        for lf in (True,False):
            tail=b"\n" if lf else b""
            yield "dense",count,lf,b"\n".join(dense[:count])+tail,count,count
            if count<8192:
                continue
            yield "foreign",count,lf,b"\n".join(scoped[:count])+tail,count,3
            yield "sparse",count,lf,b"\n".join([*dense[:2],*([b""]*(count-3)),dense[2]])+tail,3,3
    for n in (8193,8194):
        yield "repeat",n,False,b"\n".join(dense[:2]+[dense[0]]*(n-2)),n,2
    triple=b"\n".join(dense[:3])
    for n in (MAX,MAX+1):
        yield "bytes",n,False,triple.ljust(n,b" "),3,3


def classify(r):
    error=r["error"] or ""
    if r["rc"]==3 and "CONDUCTOR_MEMORY_PORT" in error:
        return "requires_service"
    if r["rc"]==2 and "16 MiB" in error:
        return "reader_limit"
    if r["rc"]==2 and "512 eligible" in error:
        return "eligible_limit"
    return "unexpected"


def run_pin(base,kit,report,pin,rev):
    old=checkout(base,kit,pin+" old",rev)
    c=Observed(base,kit,old,pin+"-limits",(None,None,False),{})
    c.setup(True)
    c.seed()
    c.verify(True)
    original=tree(c.target,identity=True)
    initial=c.ledger.read_bytes()
    dense,scoped=bank(c),bank(c,scoped=True)
    c.ledger.rename(c.root/"offline")
    c.ledger.touch(mode=0o600)
    old_limits=report["release"]["base_commit"]==INTEGRATED
    for kind,n,lf,data,records,eligible in items(dense,scoped):
        key=f"{pin}-{kind}-{n}-"+("lf" if lf else "tail")
        make(c,data)
        count=data.count(b"\n")
        expected="requires_service"
        if len(data)>MAX or (count>8192 if old_limits else records>8193):
            expected="reader_limit"
        elif old_limits and eligible>512:
            expected="eligible_limit"
        d=report["cases"][key]=dict(lf=count,records=records,distinct_in_scope=eligible,
                       logical_lines=count+int(not data.endswith(b"\n")),size=len(data),expected=expected)
        before=tree(c.target,identity=True)
        start=time.monotonic()
        for verb in ("plan","install"):
            item,_=observe(c,verb,UP,c.old,timeout=35)
            same(before,tree(c.target,identity=True),key+" "+verb)
            item["observation"]=classify(item)
            d[verb]=item
        d.update(elapsed_s=round(time.monotonic()-start,3),unchanged=True,
                 result="pass" if all(d[v]["observation"]==expected for v in ("plan","install")) else "fail")
        print(key,d["result"],d["plan"]["observation"],file=sys.stderr,flush=True)
    # Exercise true historical append at an unterminated tail on a disposable copy.
    make(c,initial[:-1])
    result=c.append(dict(c.record,item=201,dispatch="ctx_tail"),False)
    current=c.ledger.read_bytes()
    joined=sum(1 for row in current.splitlines() if not valid(row))
    report.setdefault("old_writers",{})[pin]=dict(rc=0,original_prefix=current.startswith(initial[:-1]),
        lf_inserted=current.startswith(initial),lines=len(current.splitlines()),invalid_lines=joined,
        exact_output_suffix=current.endswith(wire(result)+b"\n"))
    (c.root/"offline").replace(c.ledger)
    now=tree(c.target,identity=True)
    for snap in (original,now):
        snap[".conductor-orca/state"]=snap[".conductor-orca/state"][:-1]
    same(original,now,"restored original")
    c.verify(True)
    check(c.legacy_only_probe(),"old launcher")
    report.setdefault("schema",{})[pin]=dict(recorded_commit=c.rev,distinct_valid_per_bank=len(dense),
        banks=["dense","foreign"],authentic_rows_per_bank=2,source_unchanged=True)


def valid(row):
    try:
        return isinstance(json.loads(row),dict)
    except ValueError:
        return False


if __name__=="__main__":
    os.umask(0o077)
    kit,deps,trusted=[Path(a).resolve(strict=True) for a in sys.argv[1:]]
    with tempfile.TemporaryDirectory(dir="/private/tmp",prefix="qamig-") as tmp:
        base=Path(tmp)
        private,report=verified(base,kit,trusted,deps)
        report["network"]="denied"
        for name,rev in PINS.items():
            run_pin(base,private,report,name,rev)
        print(json.dumps(report,indent=2,sort_keys=True).replace(tmp,"$TMP"))
        sys.exit(int(any(c["result"]!="pass" for c in report["cases"].values())))
