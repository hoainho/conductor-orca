"""An explicit omission requires matching evidence in the approved event."""
from pathlib import Path
import sys,json
sys.path.insert(0,str(Path(__file__).resolve().parent))
from intent_cases import exercise
groups={
    'meal':dict(titles=['Prepare a picnic lunch without nuts','Prepare a picnic lunch without cheese','Prepare a picnic lunch'],
                queries=[('picnic lunch without nuts',1),('picnic lunch without cheese',2),('picnic lunch without bread',None),
                         ('picnic lunch',3),('ride a bicycle without nuts',None)]),
    'outing':dict(titles=['Plan an island trek without swimming'],queries=[('island trek without climbing',None),
                         ('island trek without swimming',1),('island trek without swimming and climbing',None)])}
groups.update({
 'walk':dict(titles=['Arrange a quiet forest walk for tired coastal travelers without dogs','Arrange a quiet forest walk for tired coastal travelers without bicycles'],
           queries=[('forest walk without dogs',1),('forest walk without bicycles',2),('cooking lesson without dogs',None),('forest walk without maps',None)]),
 'course':dict(titles=['Prepare an evening training course for young emergency pilots without uniforms'],
           queries=[('training course without uniforms',1),('training course without helmets',None),('business management without uniforms',None)])})
if __name__=='__main__':
    data=exercise(Path(sys.argv[1]),Path(sys.argv[2]),groups)
    print(json.dumps(data,indent=2),flush=True)
    if '--baseline' not in sys.argv:
        for c in data['results']:
            assert c['cli']==c['pack'] and c['cli'] in (None,c['want'])
            # Separate unsupported-vocabulary control. Its positive is
            # still counted as missed whenever the local tagger abstains.
            if c['group']=='course' and c['reason']=='unsupported':
                assert c['cli'] is None
                continue
            assert c['cli']==c['want']==c['pack'],(c['group'],c['index'])
        assert all(any(c['group']==key and c['cli'] for c in data['results']) for key in ('walk','meal','outing'))
