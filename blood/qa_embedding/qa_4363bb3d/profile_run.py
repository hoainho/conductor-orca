"""Only v2 document keywords are joined with spaces. Keep typed summaries intact."""
import sys
from pathlib import Path
sys.path.insert(0,str(Path(__file__).resolve().parent))
from runner import cases,server,package
import re
plain=cases.oracle


def normalized(text):
    for prefix in ('Keywords v2 · ', 'Chủ đề v2 (EN) · '):
        if text.startswith(prefix):
            terms,separator,_=text[len(prefix):].partition('. ')
            words=terms.split(', ')
            assert separator and 1<=len(words)<=7
            assert all(t=='no' or re.fullmatch('[a-z]{3,20}',t) for t in words)
            return ' '.join(words)
    return text


def documents(fx,texts):
    inputs={s:normalized(s) for s in texts}
    data=plain(fx,sorted(set(inputs.values())))
    assert data['revision']==1
    return dict(revision=1,vectors={s:data['vectors'][t] for s,t in inputs.items()})


if __name__=='__main__':
    cases.oracle=server.oracle=documents
    package.main()
