"""Read-only inspection of the current synthetic service. Never retain raw embedding values."""
from collections import Counter
import json
import math
import os
from pathlib import Path
import re
import struct
import sys
from types import SimpleNamespace

sys.path.insert(0,str(Path(__file__).resolve().parent))
from publication import check, sql, keys, sha, H, MODEL, digest, queue
from private_service import verify_dependencies


def examine(c):
    require=lambda cond:check(cond,"unrecognized private publication fixture")
    require(re.fullmatch("[0-9a-f]{64}",c.ws) and c.instance.parent==Path("/private/tmp"))
    expected=keys(c)
    # Use one SQL statement for a coherent snapshot. Fetch each distinct active
    # stored vector only once, then count distinct float32 values independently.
    result=sql(c,f"""WITH refs AS MATERIALIZED (
      SELECT d.source_path path,d.content body,d.id doc,ch.id chunk,e.id mapping,e.vector_id vid
      FROM document_views d LEFT JOIN chunks ch ON ch.document_id=d.id AND ch.workspace_hash=d.workspace_hash
      LEFT JOIN embeddings e ON e.chunk_id=ch.id
      WHERE d.workspace_hash='{c.ws}' AND d.collection='conductor_summary'
    )
    SELECT json_build_array('v',v.id,v.embedding::text) FROM embedding_vectors v JOIN (SELECT DISTINCT vid FROM refs) r ON v.id=r.vid
    UNION ALL SELECT json_build_array('s',path,body,doc,chunk,mapping,vid) FROM refs""")
    vectors={}
    sources=[]
    for raw in result.splitlines():
        tag,*items=json.loads(raw)
        if tag=="s":
            sources.append(items)
        else:
            vid,text=items
            vector=json.loads(text)
            check(len(vector)==768 and not any(vector[512:]) and all(map(math.isfinite,vector)) and any(vector),"bad server vector")
            vectors[vid]=vector
    value_ids={vid:sha(struct.pack(">768f",*vector)) for vid,vector in vectors.items()}
    used=Counter()
    seen=set()
    docs=set()
    chunks=set()
    mappings=set()
    projections=set()
    cross=[]
    missing_local=bad=dupe=unmapped=0
    lowest=1.0
    for path,body,doc,chunk,mapping,vid in sources:
        key=path.rsplit("/",1)[-1]
        if key in seen:
            dupe+=1
        seen.add(key)
        if key not in expected or path!="session://conductor/"+c.ws+"/legacy/"+key:
            bad+=1
            continue
        topic,projection=expected[key]
        if not (body==projection if projection else topic in body):
            bad+=1
        if any(v is None for v in (doc,chunk,mapping)) or vid not in vectors:
            unmapped+=1
            continue
        docs.add(doc)
        chunks.add(chunk)
        mappings.add(mapping)
        projections.add(body)
        used[value_ids[vid]]+=1
        cross.append(json.dumps([path,body,doc,chunk,mapping,vid]))
        checkpoint=c.index/H(MODEL+"\n"+c.ws+"\n"+key)
        if not checkpoint.exists():
            missing_local+=1
            continue
        obj=json.loads(checkpoint.read_bytes())
        local=obj["vector"]
        check(obj["content_hash"]==H(body) and obj["model"]==MODEL and len(local)==512 and
              all(map(math.isfinite,local)) and any(local),"bad checkpoint")
        remote=vectors[vid][:512]
        dot=sum(a*b for a,b in zip(local,remote))
        cosine=dot/math.sqrt(sum(a*a for a in local)*sum(a*a for a in remote))
        lowest=min(lowest,cosine)
    return dict(eligible=len(expected),active_rows=len(sources),distinct_paths=len(seen),document_ids=len(docs),
                chunk_ids=len(chunks),mapping_ids=len(mappings),server_blob_ids=len(vectors),projections=len(projections),
                distinct_f32_values=len(used),vector_use_histogram=dict(Counter(used.values())),
                sorted_values_sha256=H("\n".join(sorted(used))),sorted_mappings_sha256=H("\n".join(sorted(cross))),
                missing_identities=len(set(expected)-seen),unexpected_or_wrong=bad,duplicates=dupe,
                no_active_vector=unmapped,missing_local=missing_local,minimum_cosine=lowest,
                dimensions=[512,768],zero_padding_verified=True,queue=queue(c))


def complete(d):
    return (all(d[k]==d["eligible"] for k in ("active_rows","distinct_paths","document_ids","chunk_ids","mapping_ids"))
            and all(d[k]==0 for k in ("missing_identities","unexpected_or_wrong","duplicates","no_active_vector","missing_local"))
            and d["minimum_cosine"]>=0.99 and d["queue"]["pg_status"]=="healthy"
            and not any(d["queue"][k] for k in ("queue_depth","queue_pending","embedding_queue_depth")))


if __name__=="__main__":
    # Sidecar for the already running maximum trial. No source, port or project discovery.
    os.umask(0o077)
    root,n,deps=[Path(v).resolve(strict=True) for v in sys.argv[1:4]]
    pins=json.loads(Path(__file__).with_name("pins-3098341a.json").read_bytes())["release"]
    check(re.fullmatch(r"/private/tmp/qamig-[0-9a-z_]{8}",str(root)) and
          re.fullmatch(r"/private/tmp/cbnb\.[A-Za-z0-9]{8}",str(n)) and
          all(p.stat().st_uid==os.getuid() and p.stat().st_mode&0o077==0 for p in (root,n)),"private roots required")
    check(deps==Path("/private/tmp/cbnb.Dm4ClOLZ") and n!=deps,"wrong prefix")
    verify_dependencies(deps/"pg",deps/"nano-brain")
    target=root/"case-maximum/project with spaces"
    mark=target/".conductor-orca"
    check(digest(root/"private kit/native-bin/conductor-install")==pins["installer_sha256"] and
          digest(n/"libexec/conductor-memory")==pins["provider_sha256"] and
          digest(n/"nano-brain")==digest(deps/"nano-brain"),"binary identity")
    c=SimpleNamespace(instance=n,port=int((n/"port").read_text()),ws=H(str(target)),pg=deps/"pg",
                      state=mark/"state",index=mark/".blood-index",ledger=mark/"state/orca-ledger.jsonl")
    cfg=json.loads((c.index/"service").read_bytes())
    check(cfg["workspace"]==c.ws and int(cfg["port"])==c.port,"wrong service")
    d=examine(c)
    d.update(complete=complete(d),recorded_ledger_sha256=digest(c.ledger),build=pins["base_commit"])
    print(json.dumps(d,indent=2,sort_keys=True))
