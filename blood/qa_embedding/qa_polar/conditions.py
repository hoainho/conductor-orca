from helpers import main
from probes import exercise
import extra,paraphrase
groups=dict(extra.CASES)
groups['paraphrase']=(paraphrase.tasks,list(zip(paraphrase.queries,paraphrase.wants,strict=True)))
if __name__=='__main__':main(lambda fx:exercise(fx,groups))
