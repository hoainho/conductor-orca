"""Pin each separate archive before any service command. Use shared probes only."""
from pathlib import Path
import sys
here=Path(__file__).resolve().parent
base=here.parent/'qa_014501c7'
dest=Path(sys.argv[1]).resolve()
assert dest.parent==here.parent
old='32cf07a131a00e4d087d0f2dce284fbbb2ef9821'
first='e6e4d903a5c27e203be458259bd7fffcc66789cf'
initial=(base/'archive-pins.txt').read_text().splitlines()
targets={
 'qa_f9f69e1a':('scoped',first,'e0fc4010e461d4ef866944615f48a68e2cd576ea','78586a87e1e60f62c1d47fa89a12e5705c5d2196',6,
  'b83e34936257a7284d1fb44df51691a4b9cea745b0029aec0bc310b6ebe3f65f',
  'a35886c7354a807858ba2231e2f933fc14cf2c2f54a64b9239f12556e59d6acb',
  '25edde492d9d20a312613fce4d728beb80616971718f853a40525c87b804d7b6',
  '2f210fb41b65b81c135758a98e1b2a0203b0d58ecf63dd2162f30863f62caba4',
  'f9f69e1a8d17fc1e232ba52fa1580c9772f72f79b841d51f9c9cba619084b73e'),
 'qa_df885a5e':('release','8e660fea0b6f09681e87865a284100db5134c659','dcc2851513d249498c9e4e064b3e10390a8471f2',first,7,
  'b087ac4d4f0f4cd0cd765fcab51bf0071286c4a94e2b902e68ef3a92cac3b583',
  '1ad23aee606b7d0365ff7f4228e4cbf6bcdcb34c4dd5483fb20053d212122707',
  '7bf333f1de7f244cbb878f3ece78368b918aeee681ea5c02699c709452818f9e',
  'adaf27ea2888fd623d1ef9c0bc7a880b3ec9d50f609e2eb4e86b2e011e62862f',
  'df885a5e7f314a351ed6b4273c9cea62c9ffce3397ce8b20b6a6e7ec8fc4032c')}
dest.mkdir(mode=0o700)
if dest.name in targets:
    label,commit,tree,parent,count,patch,archive,sums,release,binary=targets[dest.name]
    f='/private/tmp/cb-polar.WOn2B7Ts/evidence/'+label
    changes={old:commit,'7507aef50f734c1d3c548a0404d295cb0e07b467':tree,'1204f1a8867b04873090257f215105e8b8a716fb':parent,
         '844e5a0427026e605097df9c1ef7f3b1f6049fee':old,
         '/private/tmp/cb-backfill.JKvgQiGj/frozen':f,initial[0][:64]:sums,initial[1][:64]:archive,initial[2][:64]:binary,initial[6][:64]:release,
         'head -2':'head -3','len(sums)==321':'len(sums)==324','verified_payload_files 320':'verified_payload_files 323','assert git(\'merge-base\',BASE,C)==BASE':f'assert git("merge-base",BASE,C)==BASE and git("rev-list","--count",BASE+"..HEAD")=="{count}"'}
else:
    assert dest.name=='qa_polar_reference'
    changes={}
for name in ['archive-pins.txt','extract.sh','verify.py','cleanup.py','driver.py','observed.py','run.py','audit.py']:
    s=(base/name).read_text()
    for prev,new in changes.items():s=s.replace(prev,new)
    if name=='archive-pins.txt' and changes:s=patch+'  '+f+'/all.patch\n'+s
    if name=='extract.sh':s=s.replace('qa_014501c7',dest.name)
    if name in ('driver.py','audit.py'):s=s.replace("'pack_blind'", "'pack_blind','direct_blind'").replace("'pack','controls'", "'pack','direct_blind','controls'")
    if name=='run.py':
        s=s[:s.index('    if suite in (\'additional')]+"""
    h=HERE.parent/'qa_014501c7'
    t=HERE.parent/'qa_polar'
    sys.path.extend([str(h),str(t),str(HERE.parent/'qa_7d1e583e'),str(HERE.parent/'qa_a5555c2b')])
    if suite=='blind':
        assert HERE.name=='qa_df885a5e'
        observe()
        sys.argv=[sys.argv[0],'blind','--release',str(runner.SRC),'--sha',runner.BINARY,'--docs-sha',runner.GUIDE]
        runner.package.main()
    elif suite in ('pack_blind','direct_blind'):
        assert HERE.name=='qa_df885a5e'
        import pack_blind
        if suite=='direct_blind':
            def pack(p,q):
                file=p.path/'question.yaml'
                file.write_text(json.dumps(dict(task=q)))
                env=dict(p.lab.env,POLICY_DIR=str(p.params[1]),OMP_CONFIG=str(p.params[3]))
                return p.lab.command(p.lab.kit/'bin/context-pack','personal','fixture','--task',file,extra=p.lab.client,cwd=p.path,env=env)
            pack_blind.pack=pack
        pack_blind.main(pack_blind.run)
    elif suite in ('novel','typed','formats','public_direct','fresh'):
        runpy.run_path(str(h/(suite+'.py')),run_name='__main__')
    else:
        assert suite in ('actions','body','conditions')
        runpy.run_path(str(t/(suite+'.py')),run_name='__main__')
"""
    (dest/name).write_text(s)
