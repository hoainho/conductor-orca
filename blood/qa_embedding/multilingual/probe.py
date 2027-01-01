"""Offline-only checks using the Mac's installed SDK and disjoint synthetic prompts."""
import json
import os
from pathlib import Path
import shutil
import subprocess as sp
import sys
import tempfile

sys.path.insert(0,str(Path(__file__).resolve().parent))
from rank import controls, evaluate, words

HERE = Path(__file__).resolve().parent


class Offline:
    def __init__(self, root):
        self.root = root
        self.env = dict(HOME=str(root), TMPDIR=str(root), PATH='/usr/bin:/bin',
                        CLANG_MODULE_CACHE_PATH=str(root / 'cache'),
                        SWIFT_MODULE_CACHE_PATH=str(root / 'cache'))
        self.policy = f'''(version 1)(allow default)
            (deny file-read* (subpath "/Users") (subpath "/private/tmp"))
            (allow file-read* (subpath "{root}"))
            (deny file-write*)(allow file-write* (subpath "{root}") (literal "/dev/null"))
            (deny network*)(deny process-exec (subpath "/Applications/Orca.app"))'''

    def run(self, *args, payload=None, timeout=15, cwd=None):
        p = sp.run(['/usr/bin/sandbox-exec', '-p', self.policy, *args], input=json.dumps(payload),
                   text=True, cwd=cwd or self.root, env=self.env, capture_output=True, timeout=timeout)
        if p.returncode:
            raise RuntimeError(str(args[0]), p.returncode, p.stderr[:900])
        return p.stdout.strip()

    def build(self):
        shutil.copyfile(HERE/'Probe.swift', self.root/'Probe.swift')
        shutil.copyfile(HERE.parent/'apple.py', self.root/'apple.py')
        self.run('/usr/bin/swiftc','-parse-as-library','-target','arm64-apple-macosx26.4',
                 '-module-cache-path',self.root/'cache',self.root/'Probe.swift',
                 '-o',self.root/'probe',timeout=90,cwd='/')

    def check(self, kind, payload=None):
        try:
            return json.loads(self.run('./probe',kind,payload=payload))
        except sp.TimeoutExpired:
            return {'status':'timeout'}
        except RuntimeError as error:
            return {'status':'error','exit':error.args[1]}

    def english(self, texts):
        return json.loads(self.run(sys.executable,'-IB','apple.py',json.dumps(texts)))


def translate(client,kind,strings):
    result=client.check(kind,strings)
    if result.get('downloads') is False and len(result.get('translations',[]))==len(strings):
        if all(text.strip() for text in result['translations']):
            return result['translations']
    return None


def score(client,mode,original):
    matrices={}
    normalized={}
    for side in (0,1):
        inputs={key:[row[side] for row in pairs] for key,pairs in original.items()}
        if mode!='raw':
            other=inputs['vi']+inputs['mix']
            translated=translate(client,mode,other)
            if not translated:
                return dict(status='incomplete',reason='translation failed',side=side)
            inputs['vi'],inputs['mix']=translated[:4],translated[4:]
        texts=[s for group in inputs.values() for s in group]
        try:
            result=client.english(texts)
        except (RuntimeError,sp.TimeoutExpired):
            return dict(status='incomplete',reason='English sentence vector unavailable',side=side)
        profile=f'{mode}-apple-en-512-r{result["revision"]}'
        matrices[side]=(profile,{key:[result['vectors'][s] for s in seq] for key,seq in inputs.items()})
        normalized[side]=inputs
    dp,docs=matrices[0]
    qp,queries=matrices[1]
    if dp!=qp:
        return dict(status='incomplete',reason='model changed between document and query')
    outcomes={}
    for d,q in [('en','en'),('vi','vi'),('mix','mix'),('vi','en'),('en','vi'),('mix','vi')]:
        metrics=evaluate(docs[d],queries[q],dp,qp)
        for i,out in enumerate(metrics['rows']):
            source=original[q][i][1]
            out['raw_overlap']=sorted(words(source)&words(original[d][i][0]))
            out['normalized_overlap']=sorted(words(normalized[1][q][i])&words(normalized[0][d][i]))
        outcomes[f'{d}_docs_{q}_queries']=metrics
    return dict(profile=dp,status='ran',normalized=normalized,results=outcomes,
                controls=controls(docs['en'],dp))


def main():
    original=json.loads((HERE/'prompts.json').read_text())
    os.umask(0o077)
    with tempfile.TemporaryDirectory(prefix='qa-nl-',dir='/private/tmp') as path:
        client=Offline(Path(path))
        client.build()
        data={'catalog':client.check('catalog')}
        for mode in ('low','high'):
            data[mode]=client.check(mode,['Tàu dừng ở ga cuối.'])
        data['raw']=score(client,'raw',original)
        for mode in ('high','low'):
            if data[mode].get('translations'):
                data[mode+'_bridge']=score(client,mode,original)
        data['translation_path_ran']=any(data.get(key,{}).get('status')=='ran'
                                           for key in ['high_bridge','low_bridge'])
        print(json.dumps(data,indent=2,ensure_ascii=False))
        if not data['translation_path_ran']:
            sys.exit(3)


if __name__=='__main__':
    main()
