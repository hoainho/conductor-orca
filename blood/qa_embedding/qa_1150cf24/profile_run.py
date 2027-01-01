"""The original QA suite, with only the vector oracle's document input adapted."""
import re
import sys
from pathlib import Path

HERE=Path(__file__).resolve().parent
QA=HERE.parent
sys.path[:0]=[str(QA/'multilingual'),str(QA)]
import package
import cases
import server

plain = cases.oracle


def normalized(text):
    for prefix in ('Keywords · ', 'Chủ đề (EN) · '):
        if text.startswith(prefix):
            words,sep,_=text[len(prefix):].partition('.')
            assert sep and re.fullmatch(r'[a-z]{3,20}(, [a-z]{3,20}){0,6}',words)
            return words
    return text


def documents(fx,texts):
    inputs={s:normalized(s) for s in texts}
    data=plain(fx,sorted(set(inputs.values())))
    assert data['revision']==1
    return dict(revision=1,vectors={s:data['vectors'][input_] for s,input_ in inputs.items()})


if __name__=='__main__':
    # Applies only to fixture-side document comparisons, never the source program or ranking.
    cases.oracle=server.oracle=documents
    package.main()
