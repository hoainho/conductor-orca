"""The guide restricts rollback warnings to a terminal on stderr. Never append to the damaged tail."""
import select
import json
import os
from pathlib import Path
import pty
import subprocess
import sys
import tempfile

sys.path.insert(0,str(Path(__file__).resolve().parent))
from qualify import Archive,trusted,suite
from run import check,tree,same,UP,DOWN,checkout,PINS
from private_service import queue_service,digest


class Terminal(Archive):
    def call(self,command,native,**kwargs):
        if DOWN not in command:
            return super().call(command,native,**kwargs)
        read,write=pty.openpty()
        try:
            p=subprocess.run(**self.command(command,native),stdin=subprocess.DEVNULL,stdout=subprocess.PIPE,
                             stderr=write,timeout=30)
            # Darwin discards unread output on last slave close.
            message=os.read(read,4096).decode().strip() if select.select([read],[],[],.25)[0] else ""
        finally:
            os.close(write)
            os.close(read)
        self.observations[command[1]]=dict(rc=p.returncode,warning=message)
        check(p.returncode==0,"terminal rollback")
        return json.loads(p.stdout)


def run(base,kit,deps,pins):
    private,r=trusted(base,kit,pins,deps)
    waiting=[]
    with queue_service(base,deps/"pg",deps/"nano-brain",private/"libexec/conductor-memory") as (port,proc,cfg):
        r["queue"]=cfg
        for pin,rev in PINS.items():
            old=checkout(base,private,pin,rev)
            for terminated in (True,False):
                key=pin+("-lf" if terminated else "-tail")
                with suite.step(r["cases"],key) as d:
                    c=Terminal(base,private,old,key,(port,proc,True),d)
                    c.setup(True)
                    c.seed()
                    if not terminated:
                        backup=c.root/"complete"
                        c.ledger.rename(backup)
                        c.ledger.write_bytes(backup.read_bytes()[:-1])
                        c.prior=tree(c.state,identity=True)
                    c.verify(True)
                    d.update(recorded_commit=rev,input_digest=digest(c.ledger),last_byte=c.ledger.read_bytes()[-1:].hex())
                    c.installer("plan",UP,c.old,port=True)
                    c.check_memory(c.installer("install",UP,c.old,port=True),2,2)
                    c.native_identity()
                    c.verify(False)
                    waiting.append((key,c,pin=="main" and not terminated))
                    d["result"]="awaiting_shutdown"
    r["queue_stopped"]=proc.returncode==0
    for key,c,warn in waiting:
        with suite.step(r["cases"],key) as d:
            d.update(c.observations)
            d["result"]="blocked"
            c.observations=d
            c.port=None
            check(c.installer("plan",DOWN,c.old)["verdict"]=="planned","plan")
            check(c.installer("install",DOWN,c.old)["verdict"]=="rolled_back","rollback")
            c.restored()
            d["unchanged_ledger"]=digest(c.ledger)==d["input_digest"]
            check(d["unchanged_ledger"],"ledger bytes")
            for verb in ("plan","install"):
                msg=d[verb]["warning"]
                check(all(text in msg for text in ("final LF","844e5a04","writers paused")) if warn else not msg,"TTY warning")
    return r


if __name__=="__main__":
    os.umask(0o077)
    with tempfile.TemporaryDirectory(dir="/private/tmp",prefix="qamig-") as tmp:
        r=run(Path(tmp),*(Path(x).resolve(strict=True) for x in sys.argv[1:4]))
        print(json.dumps(r,indent=2,sort_keys=True).replace(tmp,"$TMP"))
        sys.exit(int(not r["queue_stopped"] or any(d["result"]!="pass" for d in r["cases"].values())))
