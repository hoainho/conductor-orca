"""Pack specifications and canonical query controls. CLI and raw are title baselines."""
from helpers import main,MARKER
from probes import exercise
t='Repair a broken telescope'
x='Repair a broken telescope without glue'
q='Do not repair a broken telescope'
GROUPS={'format':([t,'Paint a garden gate'],[
 (t,1,t),(t,1,t+'\n'),(t,1,t+'\r\n'),(t,1,'# '+t+'\n\nInspect the glass.\n'),
 (t,1,'## '+t+'\r\n\r\n'+MARKER),(t,1,'Repair a broken\ntelescope\n'),
 (t,1,'task: '+t+'\nnotes: '+MARKER),(t,1,'{"task":"'+t+'"}\n'),
 (q,None,'# '+q+'\n\nDetails.'),(x,None,'## '+x+'\n'),
 (t,None,'# '+t+'\n\nDo not repair a broken telescope.'),
 (t,None,'# '+t+'\n# Paint a garden gate\n'),
 (t,None,'task: [\n# '+t),(t,None,'notes: '+t+'\n'),
 ('Find a library',None,'# Find a library\n\n'+t)]),
 'condition':([x,q],[(x,1,x+'\n'),(x,1,'## '+x+'\n'),(q,2,'# '+q+'\n'),
  ('Repair a broken telescope with glue',None,'# Repair a broken telescope with glue\n')])}
if __name__=='__main__':main(lambda fx:exercise(fx,GROUPS))
