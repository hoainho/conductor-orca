"""MiniMac e16707. Only public Apple catalog metadata and a HEAD request. Never creates a VM."""
import datetime,json,os,platform,re,subprocess,tempfile
from pathlib import Path
from urllib.parse import urlparse

HERE=Path(__file__).resolve().parent
ROOT=HERE.parents[1]
GIB=2**30
def probe():
    if platform.node().split('.')[0].lower()!='mac-mini' or platform.machine()!='arm64':
        raise SystemExit('Only authorized on MiniMac arm64')
    with tempfile.TemporaryDirectory(prefix='apple-catalog-',dir=ROOT/'.scratch') as folder:
        env=dict(HOME=folder,TMPDIR=folder,PATH='/usr/bin:/bin:/usr/sbin:/sbin',LC_ALL='C')
        def run(*args):
            return subprocess.check_output(args,cwd=folder,env=env,text=True,timeout=45).strip()
        def sysctl(name):return run('sysctl','-n',name)
        if sysctl('kern.hv_support')!='1':raise SystemExit('Host virtualization unavailable')
        host={k:sysctl(k) for k in ('hw.model','hw.logicalcpu','hw.memsize','machdep.cpu.brand_string',
                'kern.hv_support','vm.loadavg','kern.memorystatus_vm_pressure_level','vm.swapusage')}
        host['os']=run('sw_vers','-productVersion')
        host['arch']=platform.machine()
        host['pressure']=run('memory_pressure','-Q').splitlines()[-1]
        host['samples']=[s.strip() for s in run('top','-l','3','-s','1','-n','0').splitlines()
                         if s.startswith(('CPU usage','PhysMem'))]
        Path(folder,'vz.plist').write_text('<plist version="1.0"><dict><key>com.apple.security.virtualization</key><true/></dict></plist>')
        run('clang','-fobjc-arc','-framework','Foundation','-framework','Virtualization',HERE/'catalog.m','-o','catalog')
        run('codesign','-f','-s','-','--entitlements','vz.plist','catalog')
        result=run('./catalog').splitlines()
        url=result[-1]
        parts=urlparse(url)
        if not (parts.scheme=='https' and parts.hostname=='updates.cdn-apple.com' and parts.path.endswith('.ipsw')
                and not parts.query and not parts.fragment and not parts.username):raise SystemExit('Unexpected image origin')
        header=run('curl','-q','--proto','=https','-fsSI','--max-time','25',url)
        if ' 200 ' not in header.splitlines()[0]:raise SystemExit('Apple CDN did not return 200')
        size=int(re.search('^Content-Length: ([0-9]+)',header,re.I|re.M)[1])
        space=os.statvfs(ROOT)
        available=space.f_bavail*space.f_frsize
        host['data_and_tmp_same_device']=ROOT.stat().st_dev==Path('/private/tmp').stat().st_dev
        plan=dict(ipsw_bytes=size,guest_disk_budget_bytes=32*GIB,install_temp_bytes=6*GIB,
                  fixture_and_tool_staging_bytes=2*GIB,host_headroom_bytes=12*GIB)
        return dict(utc=datetime.datetime.now(datetime.UTC).isoformat(),host=host,apple_catalog=result,ipsw_head_bytes=size,
            free_bytes=available,planning_estimates=plan,budget_total_bytes=sum(plan.values()),
            shortfall_bytes=max(0,sum(plan.values())-available),vm_created=False)
if __name__=='__main__':
    print(json.dumps(probe(),indent=2))
