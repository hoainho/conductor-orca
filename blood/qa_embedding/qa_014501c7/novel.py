"""New public-only positives, confusers, conditional polarity and weak ties."""
from helpers import main
from probes import exercise
GROUPS={
 'animals':(['Treat an injured horse','Deliver fresh bread','Measure ocean waves'],
 [('care for a wounded pony',1),('bring newly baked loaves',2),('record the height of sea swells',3),
  ('clean a horse saddle',None),('treat a broken washing machine',None),('fresh water fishing',None)]),
 'music':(['Purchase a concert ticket','Mend a wool sweater','Clean the kitchen floor'],
 [('buy admission to a musical performance',1),('repair a knitted jumper',2),('wash the cooking area tiles',3),
  ('purchase a parking permit',None),('repair a concert piano',None),('buy a winter coat',None)]),
 'weak':(['Repair a wooden chair','Repair a wooden table'],
 [('repair wooden furniture',None),('repair a wooden chair',1),('repair a wooden table',2),
  ('repair a wooden door',None),('restore a garden bench',None)]),
 'condition':(['Deliver a parcel without a signature','Do not deliver a parcel'],
 [('deliver a parcel without a signature',1),('do not deliver a parcel',2),
  ('deliver a parcel with a signature',None),('deliver a parcel without insurance',None),
  ('do not deliver a parcel without a signature',None)]),
 'single':(['Photograph a desert sunset'],
 [('take pictures at dusk in the desert',1),('photograph a wedding',None),
  ('desert water supplies',None),('infectious disease research',None)]),
 'opposite':(['Do not collect seashells','Collect smooth stones'],
 [('collect seashells',None),('do not collect seashells',1),('collect smooth stones',2),
  ('collect smooth stones, not seashells',2),('collect smooth stones without gloves',None)])}
if __name__=='__main__':main(lambda fx:exercise(fx,GROUPS))
