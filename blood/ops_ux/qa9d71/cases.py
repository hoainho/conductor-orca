"""9d712b80 only. Exercise public operator commands in private fixtures."""
from qa3098.scenarios import (MAIN,V9,fixture,ledger,write,legacy,upgrade,copy_at_path,
                              manage,life,bare,reinstall,event,run,PRIVATE)
from communication import DOC
import json
import os
import subprocess
import select
import shutil
from pathlib import Path


def topics(fx,work,svc,kit):
    with svc.launch("topics") as root:
        f=fixture(work,svc,kit)
        f.project("typed")
        reinstall(f,f.tk)
        f.state.mkdir()
        (f.state/"documents.jsonl").write_text(json.dumps(DOC)+"\n")
        f.call("install","unchanged")
        bare.inspect(f,root,1)
        for term in ("How should storage work","Storage requirements","Storage","Document storage requirements",
                     "Storage hard drive capacity and filesystem usage","Storage policy","Project recovery"):
            m=f.call("plan","ready","--recall",term)["memory"]
            print("topic",term,m["recall_status"],bool(m["nearest"]))
    return 0
