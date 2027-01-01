"""Prepare the separately pinned post-retrieval integration. Never touch the release inputs."""
from pathlib import Path
import sys
t=Path(__file__).resolve().parent
h=t.parent/'qa_014501c7'
d=t.parent/'qa_537dfb38'
z=t.parent/'qa_df885a5e'
d.mkdir(mode=0o700)
old='32cf07a131a00e4d087d0f2dce284fbbb2ef9821'
new='fa0b47c95d6cb85a267ed6137ff1ee6fb4d2215a'
prior=(h/'archive-pins.txt').read_text().splitlines()
changes={old:new,'7507aef50f734c1d3c548a0404d295cb0e07b467':'1c86951d18da0ec3a73aa903160f57d75dcfdce1',
'1204f1a8867b04873090257f215105e8b8a716fb':'04a1533ac26f512947a8756982cf908f1eb1de95',
'/private/tmp/cb-backfill.JKvgQiGj/frozen':'/private/tmp/cb-life.71inifey/provisional',
prior[0][:64]:'955dbaffaf47c96764afa311190600db57d8db4c3661ec35bcc50b8ef00d4f39',
prior[1][:64]:'59cdae40f88d86114038d68ef5f5c638b9a82cbf9fec5a073dcf44e9084de693',
prior[2][:64]:'537dfb382e18d3880a7c424e3c9bda732834823a0db3724f420403782d9a2581',
prior[5][:64]:'5a781f0c58d10095871ea0f48f99e3b434fcc59aa4d0684858162c52b4bb24cd',
prior[6][:64]:'3e209aad954b83ff1b108470e87760c231cc218f318f7ea66002044106c14f62',
'head -2':'head -3','len(sums)==321':'len(sums)==326','verified_payload_files 320':'verified_payload_files 325'}
for name in ['archive-pins.txt','pins.txt','extract.sh','verify.py','cleanup.py','driver.py','observed.py','run.py','audit.py','safety.py','supplement.py','extended.py']:
    s=(h/name).read_text()
    for k,v in changes.items():s=s.replace(k,v)
    if name=='archive-pins.txt':s='78d1f4ffe70f1ca7493ba759cb32da4137ad62577c3351cf234eac1198e34089  /private/tmp/cb-life.71inifey/private.patch\n'+s
    if name=='extract.sh':s=s.replace('qa_014501c7',d.name)
    if name=='verify.py':
        tag="    release=json.loads"
        s=s.replace(tag,f"""    for ancestor,commits,paths in [(BASE,43,197),('{old}',12,24)]:
        assert git('merge-base',ancestor,C)==ancestor
        assert int(git('rev-list','--count',ancestor+'..HEAD'))==commits
        assert len(git('diff','--name-only',ancestor,C).splitlines())==paths
"""+tag)
    if name in ('driver.py','audit.py'):s=s.replace("'pack_blind'", "'pack_blind','direct_blind'").replace("'pack','controls'", "'pack','direct_blind','controls'")
    if name=='run.py':
        s=s[:s.index('    if suite in (\'additional')]+(z/name).read_text().split('    suite=sys.argv.pop(1)')[1].replace("assert HERE.name=='qa_df885a5e'","assert HERE.name=='qa_537dfb38'").replace("    if suite=='blind':","""    if suite in ('boundaries','pending','retirement'):
        runpy.run_path(str(previous/(suite+'.py')),run_name='__main__')
    elif suite=='collision':
        runpy.run_path(str(HERE.parent/'qa_7d1e583e/collision.py'),run_name='__main__')
    elif suite in ('verdict_confirmed','copied','journal'):
        runpy.run_path(str(h/(suite+'.py')),run_name='__main__')
    elif suite=='blind':""")
    if name=='supplement.py':s=s.split('for name in (\'public\'')[0]
    if name=='extended.py':
        s=s[:s.index("for name in ['public'")]+s[s.index("j=read('journal')"):s.index("if (n/'public_direct.json')")]
        u=(h/'integrity.py').read_text()
        s+="""\ncounts=[]
def check(label,ok):
    print('PASS' if ok else 'FAIL',label)
    counts.append(ok)
"""+u[u.index('def pack('):u.index("b=read('boundaries')")]+u[u.index("for k,r in read('removal')"):u.index("for k in ('legacy-observed'")].replace("read('removal')","read('journal')")
    (d/name).write_text(s)
