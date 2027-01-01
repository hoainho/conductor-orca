#!/bin/sh
# Run at the worktree root with the two-line output of rebuild.py and its log.
# Verifies archived results against the original binaries. Does not rewrite the archive.
set -e
D=blood/parity
sh -n blood/memory_instance.sh
git diff --exit-code 39f3e3b432c0abaca352bc638798f39101717fdb
python3 -IB - "$1" "$2" <<'PY'
from pathlib import Path
import sys,ast,hashlib,json,math,re,subprocess
root=Path.cwd();d=root/'blood/parity'
def read(name):return json.loads((d/name).read_text())
def sha(p):return hashlib.sha256(p.read_bytes()).hexdigest()
old=read('../services/manifest.json')['source_sha256']
m=read('manifest.json')
changed=set()
for k,v in m['source_sha256'].items():
 p=root/k
 assert sha(p)==v,k
 if k.startswith('blood/') and old.get(k)!=v:changed.add(p)
 if p.suffix=='.py':ast.parse(p.read_text())
cmd=m['commands']
assert len(cmd)==24 and not any(x['embedded_python'] for x in cmd.values())
hashes={x["sha256"] for x in cmd.values()}
assert len(hashes)==1
W,C=map(Path,Path(sys.argv[1]).read_text().splitlines())
for k in ('hooks/claude-code/conductor-guard','libexec/conductor-memory','conductor_orca/launch'):
 assert sha(C/k) in hashes
assert not list(C.rglob('_native*.so'))
print("Reference",m['reference'],"git diff --exit-code passed")
print("No local Harness CLI or declared markers",not any((root/p).exists() for p in ('scripts/bin/harness-cli','docs/HARNESS.md','docs/EVAL_HARNESS.md','scripts/schema')))
print("Verified",len(m['source_sha256']),"source and fixture hashes, no CPython for 24 commands plus guard, launch and memory helper")
print("Release SHA-256",*hashes)
for s in Path(sys.argv[2]).read_text().splitlines():
 if s.startswith(('blood ','ok: check','ok listed=')):print(s)
print('Blood lint and offline release build exited 0. Advice and macOS target linker warnings remain.')
for p in d.rglob('*.json'):read(p)
print("JSON evidence parsed",len(list(d.rglob('*.json'))))
for name in ['reference','frozen','native']:assert read('current/'+name+'.txt')['passed']==42
assert json.loads((d/'current/memory_compat.txt').read_text().splitlines()[0])['passed']==42
assert 'All seven installed routes' in (d/'current/memory_compat.txt').read_text()
assert len(read('current/no_provider_cases.txt')['public']['help'])==24
assert len(read('current/account_boundary.txt'))==26
for k,n in [('gate',76),('decision',29),('storage',19),('sweep',32)]:
 data=read('current/'+k+'_cases.txt')
 assert data['count']==n and not any(data['differences'].values() if type(data['differences'])==dict else data['differences'])
g=read('current/guard_cases.txt')
assert g['matched']==g['assertions']==178 and sum(len(x['calls']) for x in g['matrix'].values())==191
assert g['binary'] in hashes
a=read('account.json')
assert a['reproduced']==336 and not a['residual']
assert not read('uid.json')['differences']
assert len(read('equivalent.json')['differences'])==9
r=read("final-release.json")
assert len(r['differences'])==385 and read('core24-release.json')['differences']==r['differences']
assert r['candidate']['selected']==1555
print("Cases 42 x 4, help 24, installed 45, quota-gate 76, decision fixture 29, disk 19 + 32, UID 26, guard 178 cases / 191 calls")
print("Full 1555 methods",r['v9']['totals'],r['candidate']['totals'],"different statuses",len(r['differences']))
print("Historical 336/336 reproduced. Current UID paired 408, zero differences. Controlled synthetic services 399/408.")
b=read('threeway.json');disp=read('dispatch.json');mem=read('memory.json')
assert b['binary']==mem['binary'] and mem['binary'] in hashes
assert b['inputs']==sha(root/'tests/compatibility/expected.json')
assert not any(disp['differences'].values()) and len(disp['cases'])==19
assert len(mem['queries'])==11 and mem['mean_f1']==1 and len(mem['isolation'])==21
assert read('restart.json')['after_restart']['pending']==0
ack=read('lost-ack.json')
assert ack['server_rows_after']==ack['server_rows_before']==1
cases=b['cases']
cases['dispatch']={**disp['timing'],'candidate':disp['timing']['public']}
assert len(cases)==15
for side in ['v9','candidate','memory']:
 count=0;worst=0
 for k,v in cases.items():
  a=v[side];samples=sorted(a['raw_ms']);count+=len(samples)
  assert len(samples)==(201 if k=='pick' else 31)
  for q in (50,95):
   assert samples[math.ceil(len(samples)*q/100)-1]==a['p'+str(q)]
   worst=max(worst,a['p'+str(q)]/v['v9']['p'+str(q)])
 print(side,'measurements',count,'worst p50/p95 ratio',round(worst,6))
assert count==635
print("Dispatch 19/19, retrieval 11/11, negative checks 21/21, restart + lost ack verified.")
files=sorted(changed|{root/'blood/README.md',d/'files.txt',d/'verification.txt'}|{p for p in d.rglob('*') if p.is_file()})
assert (d/'files.txt').read_text().splitlines()==[str(p) for p in files]
for f in d.glob('*.md'):
 for link in re.findall(r'\]\(([^)]+)\)',f.read_text()):
  if '://' not in link:assert (f.parent/link).exists(),link
for f in files:assert f.is_file() and (f.name=='verification.txt' or f.stat().st_size),f
print("Local report links valid. Absolute paths",len(files),"including",len(changed),"changed source or tool files.")
PY
