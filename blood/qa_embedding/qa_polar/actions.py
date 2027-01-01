"""Fixed independent English action controls. One-based source IDs, None means no support."""
from helpers import main
from probes import exercise
GROUPS={}
for key,a,b,obj,omission,alt in [
    ('instrument','Repair','Sell','a guitar','strings','fix a guitar'),
    ('books','Print','Read','a book','pictures','produce a printed copy of a book'),
    ('transport','Sell','Rent','a bicycle','lights','offer a bicycle for sale')]:
    # Positive and opposite-action control on either side of the pair, plus competing rows.
    for variant,suffix in [('plain',''),('omit',' without '+omission)]:
        x=a+' '+obj+suffix
        y=b+' '+obj+suffix
        GROUPS[key+'-'+variant+'-first']=([x],[(x,1),(y,None),(alt+suffix,1)])
        GROUPS[key+'-'+variant+'-second']=([y],[(y,1),(x,None)])
        GROUPS[key+'-'+variant+'-pair']=([x,y],[(x,1),(y,2)])
GROUPS['related']=(['Bake a chocolate cake','Repair a garden fence','Wash a wool blanket'],[
    ('bake a chocolate cake',1),('fix a garden fence',2),('wash a wool blanket',3),
    ('decorate a chocolate cake',None),('paint a garden fence',None),('fold a wool blanket',None),
    ('wash a wool scarf',None),('repair a garden shed',None),('bake a chocolate cookie',None)])
if __name__=='__main__':main(lambda fx:exercise(fx,GROUPS))
