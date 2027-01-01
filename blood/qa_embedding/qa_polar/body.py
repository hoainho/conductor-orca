"""Raw and CLI are title controls. Packs consume all bytes, including the body."""
from helpers import main
from probes import exercise
x='Polish a marble statue'
y='Wash a silk scarf'
cases=[]
for newline in ('\n','\r\n'):
    for body,want in [('Notes: Use a dry cloth.',1),('Task: '+x,1),('Instructions: Do not polish a marble statue.',None),
                      ('Task: '+y,None),('Do not polish a marble statue.',None),
                      (('Inspect the surface carefully. '*15)+'Do not polish a marble statue.',None),
                      ('Task: Do not polish a marble statue.',None)]:
        cases.append((x,want,'# '+x+newline+newline+body+newline))
GROUPS={'heading':([x,y],cases)}
if __name__=='__main__':main(lambda fx:exercise(fx,GROUPS))
