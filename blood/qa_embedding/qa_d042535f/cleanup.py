import sys,shutil,json,re
from pathlib import Path
r,n=map(Path,sys.argv[1:3])
assert r==r.resolve() and re.fullmatch('/private/tmp/qa-r7-[A-Za-z0-9]{8}/toolkit',str(r))
assert not r.parent.stat().st_mode&0o077 and list(r.parent.iterdir())==[r]
assert (n/'root.txt').read_text().strip()==str(r) and json.loads((r/'blood-release.json').read_bytes())['commit']=='b65a84b6194709c9771eb642bd8bbd6e2e0e8eda'
shutil.rmtree(r)
r.parent.rmdir()
print('Removed',r.parent)
