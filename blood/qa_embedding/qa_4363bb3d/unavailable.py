"""Make selected assets unavailable only to a disposable installer process."""
import json
import sys
from pathlib import Path
sys.path.insert(0,str(Path(__file__).resolve().parent))
from targeted import release, setup, prepare, make, report, snapshot, BINARY

DENIAL='''(deny file-read* (regex #"(?i).*(translat|linguisticdata.*viet).*"))
          (deny mach-lookup (global-name-regex #"(?i).*(translat|mobileasset).*"))'''


LIMIT_IPC='(deny mach-lookup (require-not (global-name-regex #"(?i).*([.]opendirectory|[.]system[.]notify|[.]cfprefsd|[.]directoryservice|[.]libinfo).*")))'


def run(fx):
    results={'binary':BINARY}
    with fx.initial():
        en=make(fx,'english-control',['Check disk storage'])
        vi=make(fx,'vietnamese-denial',['Hoàn tiền giao dịch'])
        before=snapshot(vi.base)
        for label,subject in [('english',en),('vietnamese',vi)]:
            try:
                report(results,label,subject.call(block=DENIAL))
            except RuntimeError as exc:
                results[label]={'rc':exc.args[0],'no_json':True}
        results['legacy_unchanged']=before==snapshot(vi.base) and not vi.docs()
        report(results,'unrestricted_translation_control',vi.call())
        try:
            report(results,'missing_query_translation',vi.call('plan','--recall','hoàn phí',
                                                               block=DENIAL,use_port=False))
        except RuntimeError as exc:
            results['missing_query_translation']={'rc':exc.args[0],'no_json':True}
        results['retained']=snapshot(vi.state)=={k[6:]:v for k,v in before.items() if k.startswith('state/')}
    return results


if __name__=='__main__':
    if '--no-ipc' in sys.argv:
        DENIAL='(deny mach-lookup)'
    if '--assets' in sys.argv:
        DENIAL+='(deny file-read* (subpath "/System/Library/AssetsV2") (subpath "/System/Library/Assets"))'
    if '--restricted-ipc' in sys.argv:
        DENIAL=LIMIT_IPC
    prepare()
    with release.release() as (fx,pkg):
        setup(fx)
        data=run(fx)
    assert not fx.root.exists()
    print(json.dumps(data,indent=2))
