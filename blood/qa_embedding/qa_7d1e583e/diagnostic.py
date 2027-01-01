"""Isolate supplementary synthetic paraphrases from the prior public denominator."""
from pathlib import Path
import sys
sys.path.insert(0,str(Path(__file__).resolve().parent))
import run
assert __debug__ and run.verify(run.runner.SRC)['commit']==run.runner.REV
run.release.Release.prepare=run.prepare
from paraphrase import main,run as test
main(test)
