"""Only transport and routing dependencies are doubles. The launcher, retrieval and DB are real."""
import json
from pathlib import Path
import shutil
import sys
sys.path.insert(0,str(Path(__file__).resolve().parent))
from targeted import setup,prepare,make,release,server,snapshot,BINARY
from isolated import sha


def capture(p,query):
    fx=p.lab
    assert sha((fx.kit/'native-bin/dispatch').read_bytes())==BINARY
    path=fx.root/'transport.py'
    shutil.copyfile(Path(__file__).with_name('mock_transport.py'),path)
    result=json.loads(fx.command(sys.executable,'-IB',path,fx.old,fx.kit,p.path,query,p.ws,
                      extra=fx.client+'(deny file-read* (subpath "/private/tmp"))(allow file-read-metadata (literal "/private/tmp"))'+
                      f'(allow file-read* (subpath "{fx.root}"))'))
    return result


def check(p,q,expected):
    before=snapshot(p.state)
    response=p.call('plan','--recall',q,use_port=False)
    m=response['memory']
    local=m.get('nearest') or {}
    result=capture(p,q)
    body=result.pop('body','')
    result.update(cli_rc=response['rc'],status=m.get('recall_status'),user_hit=bool(local),
                  ledger_intact=snapshot(p.state)==before)
    if expected:
        result['correct']=bool(local and not local['trusted'] and expected in local['summary']
                               and local['summary'] in body and local['source'] in body
                               and result.get('header') and result.get('local'))
    else:
        result['correct']=not local and not body and result.get('evidence') is False
    result['passed']=result['rc']==0 and result['captured']==1 and result['ledger_intact'] and result['correct']
    return result


def run(fx):
    results={'binary':BINARY}
    with fx.initial():
        p=make(fx,'dispatch',['Repair the broken violin','Repair the broken violin','Inspect solar panels'])
        assert p.call()['rc']==0
        results['coverage']=server.audit(p)
        for key,q,target in [('unique','inspect solar panels','solar'),('tie','repair broken violin',None)]:
            results[key]=check(p,q,target)
            print(key,results[key],file=sys.stderr)
    with fx.restart():
        results['unique_after']=check(p,'inspect solar panels','solar')
        results['tie_after']=check(p,'repair broken violin',None)
    return results


if __name__=='__main__':
    prepare()
    with release.release() as (fx,pkg):
        setup(fx)
        output=run(fx)
    print(json.dumps(output,indent=2))
