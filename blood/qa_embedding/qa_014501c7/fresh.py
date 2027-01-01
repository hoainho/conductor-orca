"""New integrated-only English fixtures with intended IDs pinned before first execution."""
from helpers import main
from probes import exercise
GROUPS={
 'places':(['Buy a house by the river','Photograph a wild bird','Prepare a vegetable soup'],
           [('purchase a waterfront home',1),('take pictures of a sparrow',2),('cook a broth with carrots',3),
            ('buy a fishing rod',None),('clean a bird cage',None),('photograph the full moon',None)]),
 'chores':(['Mow the lawn','Repair the bathroom faucet','Collect the mail'],
           [('cut the grass',1),('fix a leaking tap',2),('pick up the letters',3),
            ('water the grass',None),('collect vintage toys',None),('repair a computer monitor',None)])}
if __name__=='__main__':main(lambda fx:exercise(fx,GROUPS))
