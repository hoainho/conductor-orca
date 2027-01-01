"""Additional direct and installed public context comparison, isolated from original runs."""
from helpers import main
from probes import exercise
from pathlib import Path
import json
q=Path(__file__).resolve().parents[1]
def run(fx):
    groups=json.loads((q/'public-recall-inputs.json').read_text())+json.loads((q/'public_comparison/exclusion-inputs.json').read_text())
    expected=[[1,2],[1,2,3],[None,None],[None,2,None],[2,1],[1,1],[None,1],[2,1]]
    return exercise(fx,{str(i):(g['tasks'],list(zip(g['queries'],expected[i],strict=True))) for i,g in enumerate(groups)})
if __name__=='__main__':main(run)
