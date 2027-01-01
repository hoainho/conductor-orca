"""Check inert paths when the opt-in adapter is configured. No memory data is required by these commands."""
import json,os,sys,tempfile
from pathlib import Path
sys.path.insert(0,str(Path(__file__).resolve().parent))
from compare import fixture
from memory_cases import Client,setup,document
import routes_cases,no_provider_cases

def run(work,kit,root):
    os.umask(0o077)
    base=Path(tempfile.mkdtemp(dir=root))
    client=Client(base,root,setup(root))
    client.approve([document('routing')])
    cfg={k:v for k,v in client.env.items() if k.startswith('CONDUCTOR_MEMORY')}
    cfg['CONDUCTOR_MEMORY_TOPIC']='routing'
    original=fixture.setup
    fixture.setup=lambda home:dict(original(home),**cfg)
    try:
        print(json.dumps(fixture.replay(kit/'bin',0,False)))
    finally:
        fixture.setup=original
    routes_cases.run(work,kit,cfg)
    no_provider_cases.run(work,kit,cfg)
    assert [f.name for f in client.store.iterdir()]==['approved.json']

if __name__=='__main__':run(*[Path(s).resolve() for s in sys.argv[1:]])
