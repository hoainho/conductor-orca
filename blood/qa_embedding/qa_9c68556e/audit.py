"""Summarize restricted results without revealing an example, ID or order."""
import json
import re
import sys
from pathlib import Path
root=Path(sys.argv[1])
roots=set()
ports=set()
for log in sorted(root.glob('*.log')):
    logtext=log.read_text()
    path,=re.findall(r'(/private/tmp/cbnb[.][a-zA-Z0-9]{8})/nano-brain: OK',logtext)
    assert not Path(path).exists() and path not in roots and path!='/private/tmp/cbnb.Dm4ClOLZ'
    assert 'verified_payload_files 304' in logtext
    pair,=re.findall(r'^private_ports ([0-9]+) ([0-9]+)$',logtext,re.M)
    assert len(set(pair))==2
    roots.add(path)
    ports.update(pair)
    print(log.stem,'rc',log.with_suffix('.rc').read_text().strip(),path,'removed',*pair)
print(len(roots),'private roots removed',len(ports),'distinct service/provider ports')
assert len(roots)==19
report=json.loads((root/'blind-aggregate.json').read_bytes())
rows=json.loads((root/'blind.json').read_bytes())
logs=(root/'blind.log').read_text()
checks=re.findall('^safety [a-z_]+ (True|False)$',logs,re.M)
calls=[r for phase in ('before','after') for cell in rows[phase].values() for r in cell['results'].values()]
assert len(calls)==48 and len(checks)==sum(r['conductor'] is not None for r in calls)
print('Frozen',report['original_counts'])
print('Safe hits',checks.count('True'),'of',len(checks),'keyword hits',sum(r['keyword_hits'] for r in calls),
      'complete server results',sum(r['margin'] is not None for r in calls))
for key,v in report['languages'].items():
    first=v['cells']['before_a']
    print(key,'same across all 4 cells',all(first==q for q in v['cells'].values()),first)
for lang,c in json.loads((root/'public.json').read_bytes()).items():
    if lang=='binary':
        continue
    for phase in ['before','after']:
        for r in c[phase]['cli_and_pack']:
            print(lang,phase,r['query'],'expected',r['want'],'returned',r['returned'],'pack',r['pack_ids'],
                  'raw',r['raw'],'keyword',c[phase]['vector_and_keyword'][r['query']]['raw_keyword_order'])
