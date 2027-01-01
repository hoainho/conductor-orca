"""Aggregate-only comparison. Keep the scorer, observations and item mapping private."""
from pathlib import Path
from collections import Counter
import json,sys
current,previous=map(Path,sys.argv[1:3])
def read(root):
    d=json.loads((root/'.sealed/blind.json').read_bytes())
    assert d['frozen_sha256']=='ad9dee6a05978d79589d916197085ac00fce3b3aba887b2191d5f29d3c1ae76b'
    return d
a,b=read(previous),read(current)
assert a['binary']=='927b5644da09eb8f9648745e08dde07a34870fdcf9fce757e08e0418e43ac75b'
for phase in ['before','after']:
    for side in 'ab':
        c=Counter()
        for lang in ('en','vi','mix'):
            k=lang+'_'+side
            for key,r in b[phase][k]['results'].items():
                old=a[phase][k]['results'][key]
                assert old['server']==r['server'] and old['margin']==r['margin']
                def cat(v):
                    return 'absent' if v['conductor'] is None else 'right' if v['conductor']==key else 'wrong'
                c[cat(old)+' to '+cat(r)]+=1
        print(phase,side,dict(c))
