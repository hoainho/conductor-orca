"""Check fixture separation and cleanup from receipts only."""
import re,sys
from pathlib import Path
n=Path(sys.argv[1])
roots=set()
ports=[]
for log in sorted(n.rglob('*.log')):
    name=log.relative_to(n)
    data=log.read_text()
    rc=int(log.with_suffix('.rc').read_text())
    if name.stem in ('public','blind','pack','controls','refresh','legacy-observed','native-refresh'):
        assert data.startswith('exclusive translation lock acquired\n')
    service,=re.findall(r'^(/private/tmp/cbnb\.[A-Za-z0-9]{8})/nano-brain: OK$',data,re.M)
    pair,=re.findall(r'^private_ports (\d+) (\d+)$',data,re.M)
    assert not Path(service).exists() and service not in roots and service!='/private/tmp/cbnb.Dm4ClOLZ'
    assert ('verified_payload_files 315' if 'reference' in name.parts else 'verified_payload_files 318') in data and len(set(pair))==2
    roots.add(service)
    ports.extend(pair)
    print(name,'exit',rc,'removed',service,*pair)
print('removed',len(roots),'roots with',len(set(ports)),'distinct listener ports of',len(ports))
