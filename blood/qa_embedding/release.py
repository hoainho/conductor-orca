"""Run the supplied offline instance recipe. Restart our own cluster and both workers only."""
import contextlib
import os
from pathlib import Path
import re
import shutil
import subprocess as sp
import sys
import time
from types import SimpleNamespace

from isolated import Fixture, BRAIN_SHA, sha

BASE=Path('/private/tmp/cbnb.Dm4ClOLZ')
SRC=Path('/private/tmp/cb-upgrade-check-txvru9tz/release')
BINARY='3da4e6d021708c9f689dc8e9ae3daf3421d13b516cc6f5dec8dbd7413c651d09'
WRAPPER='1911d11532515d3bb97a2482d9698692791a0ae43bb29f586c07e7d4b3c5ecc9'
PINS={BASE/'nano-brain':BRAIN_SHA,
      BASE/'pg/bin/postgres':'f38a85100bdf36dcaa218e0a533bfc7131d75b5f703ead9d1c2475a47e82af6d',
      BASE/'pg/bin/psql':'95b224e050395f7da095482fff3e115c75bf689362395611080f546a523a71c7',
      SRC/'native-bin/conductor-install':BINARY,SRC/'libexec/conductor-memory':BINARY,
      SRC/'bin/conductor-install':WRAPPER}


class Release(Fixture):
    @contextlib.contextmanager
    def initial(self):
        try:
            yield self.request('/health')[1]['version']
        finally:
            self.stop_recipe()

    def stop_recipe(self):
        if self.recipe.poll() is None:
            self.recipe.terminate()
        self.recipe.wait(timeout=20)
        self.server=self.provider=None
        assert not (self.root/'db/postmaster.pid').exists()

    @contextlib.contextmanager
    def restart(self,queue=True):
        with self.postgres(),self.embeddings(),self.running(queue=queue) as version:
            yield version


@contextlib.contextmanager
def release():
    assert __debug__ and sys.platform=='darwin'
    os.umask(0o077)
    for path,digest in PINS.items():
        assert sha(path.read_bytes())==digest,path.name
    command=['/bin/sh','blood/upgrade/instance.sh',str(BASE),str(SRC/'libexec/conductor-memory')]
    recipe=sp.Popen(command,stdin=sp.DEVNULL,stdout=sp.PIPE,text=True,
                    env=dict(PATH='/usr/bin:/bin:/usr/sbin:/sbin'))
    root=Path(recipe.stdout.readline().strip())
    assert re.fullmatch('/private/tmp/cbnb[.][a-zA-Z0-9]{8}',str(root)) and root!=BASE
    assert root.is_dir() and not root.is_symlink() and root.stat().st_mode & 0o077==0
    try:
        for _ in range(400):
            if recipe.poll() is not None:
                raise RuntimeError('Isolated recipe exited',recipe.returncode)
            if (root/'brain.pid').is_file() and (root/'brain.pid').stat().st_size:
                break
            time.sleep(.05)
        fx=Release(root,BASE/'pg',BASE/'nano-brain')
        fx.recipe=recipe
        fx.port=int((root/'port').read_text())
        fx.provider_port=int((root/'provider.port').read_text())
        assert fx.port!=fx.provider_port
        fx.client=f'(allow network-outbound (remote ip "localhost:{fx.port}"))'
        for role,port in [('brain',fx.port),('provider',fx.provider_port)]:
            pid=int((root/(role+'.pid')).read_text())
            child=SimpleNamespace(pid=pid,poll=recipe.poll)
            for _ in range(100):
                assert recipe.poll() is None
                if fx.listening(child,port):
                    break
                time.sleep(.05)
            else:
                raise RuntimeError('Private listener not ready',role)
            assert int(sp.check_output(['/bin/ps','-o','ppid=','-p',str(pid)]))==recipe.pid
        fx.server=fx.provider=recipe
        assert fx.sql('show listen_addresses')==''
        assert fx.sql('show unix_socket_directories')==str(root)
        pkg=fx.prepare(SRC)
        assert pkg['native-bin/conductor-install']==pkg['libexec/conductor-memory']==BINARY
        assert pkg['bin/conductor-install']==WRAPPER
        assert sha((root/'libexec/conductor-memory').read_bytes())==BINARY
        yield fx,pkg
    finally:
        if recipe.poll() is None:
            recipe.terminate()
            recipe.wait(timeout=20)
        assert not (root/'db/postmaster.pid').exists()
        shutil.rmtree(root)
