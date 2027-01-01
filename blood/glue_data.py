"""Freeze v9 declarative data for offline report-glue builds. No runtime Python."""
import json
from pathlib import Path
import runpy

ROOT=Path(__file__).resolve().parents[1]

def export(stream):
    folder=ROOT/"conductor_orca/glue_templates"
    data=runpy.run_path(str(ROOT/"conductor_orca/glue.py"))
    params={key:data[key] for key in ("MODEL","OMP_OVERLAY","OMP_FLAGS","NOTES","PLAN_NOTE")}
    for name in ("QUOTA","URL","ID","ID_KV","PR","PATH","SHA","ITEM","NUMBER","STATUS","NUM_TOKEN","MARKER"):
        pattern=data[name+"_RE"].pattern
        if name in ("QUOTA","ITEM","STATUS"): pattern="(?i)"+pattern
        if name=="ID_KV": pattern="(?m)"+pattern
        params[name]=pattern
    params["KNOWN_DIRS"]=sorted(data["KNOWN_DIRS"])
    params["templates"]={name:json.loads((folder/(name+".json")).read_text()) for name in data["KINDS"]}
    params["prompt"]=(folder/"prompt.txt").read_text()
    literal=json.dumps(json.dumps(params,ensure_ascii=False),ensure_ascii=False).replace("$","$$")
    print(f"fn glue_constants() -> std.json.Value {{ parsed({literal}) }}",file=stream)
