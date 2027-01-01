"""Remove only the pinned package and the private archive created by this replay."""
import re,shutil,sys,hashlib
from pathlib import Path
r,out=map(Path,sys.argv[1:])
root=r.parent
assert r.resolve()==r and re.fullmatch('/private/tmp/qaint-[A-Za-z0-9]{8}/toolkit',str(r))
assert not root.stat().st_mode&0o077 and (out/'root.txt').read_text().strip()==str(r)
tar=root/'toolkit.tar'
assert set(root.iterdir())=={tar,r}
assert hashlib.sha256(tar.read_bytes()).hexdigest()=='1ad23aee606b7d0365ff7f4228e4cbf6bcdcb34c4dd5483fb20053d212122707'
shutil.rmtree(r)
tar.unlink()
root.rmdir()
assert not root.exists()
print('Removed private package and archive copy',root)
