"""Exact public operator question, factual mismatches and competing documents."""
from helpers import main
from probes import exercise
GROUPS={
 'single':([('storage','requirements')],[('How should storage work',1),('How should storage work?',1),
   ('Storage requirements',1),('Storage',1),('Document storage requirements',1),
   ('Storage policy',None),('Storage limitations',None),('storage of fresh vegetables',None),
   ('diplomatic relations',None)]),
 'several':([('scheduling','procedure'),('permissions','policy'),('quota','requirements')],
   [('Scheduling procedure',1),('How should permissions work',2),('Document permissions policy',2),
    ('Quota requirements',3),('How does scheduling work',1),('Quota policy',None),('Requirements',None),
    ('Scheduling a music festival',None)]),
 'competing':([('storage','requirements'),('routing','policy'),('recovery','procedure')],
   [('How should storage work',1),('How should storage work?',1),('How should routing work?',2),
    ('Recovery procedure',3),('Storage procedure',None),('How should storage and routing work?',None),
    ('Storage of medicine',None),('How does routing work across countries?',None)])}
if __name__=='__main__':main(lambda fx:exercise(fx,GROUPS,True))
