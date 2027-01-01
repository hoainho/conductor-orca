"""Verify cleanup of worker-created service roots from the isolated harness receipts."""
import json,re,sys
from pathlib import Path
root=Path(sys.argv[1])
ports=set()
roots=set()
for name in ('public','extra','boundaries','pending','retirement','collision','paraphrase','.sealed/blind','pack'):
    log=(root/(name+'.log')).read_text()
    rc=int((root/(name+'.rc')).read_text())
    assert rc in ([0,1] if name=='.sealed/blind' else [0])
    service,=re.findall(r'^(/private/tmp/cbnb\.[A-Za-z0-9]{8})/nano-brain: OK$',log,re.M)
    pair,=re.findall(r'^private_ports (\d+) (\d+)$',log,re.M)
    assert service!='/private/tmp/cbnb.Dm4ClOLZ' and service not in roots
    assert not Path(service).exists() and len(set(pair))==2 and not ports.intersection(pair)
    assert 'verified_payload_files 315' in log
    ports.update(pair)
    roots.add(service)
    print(name,rc,service,'removed',*pair)
print(len(roots),'private service roots removed,',len(ports),'distinct ports')
