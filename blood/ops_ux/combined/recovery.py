"""Logical recovery regression, with confirmed source omissions rejected by the new package."""
import json
import re
from types import SimpleNamespace

import restore_check as life
from restore_check import (Trial, V9, DOC, PRIVATE, counts, dump, filehash, manifest,
                           copy_checked, digest, request)


def run(base, svc):
    failures = []
    early, prior, final = (base/(name+".dump") for name in ("early","prior","matching"))
    with svc.launch("original") as first:
        f = Trial(base,SimpleNamespace(calls=[],server_port=svc.port),
                  SimpleNamespace(baseline=False,toolkit=life.KIT,native=None))
        old = f.clone("old",V9)
        f.project("active")
        a = f.p
        flags = [*f.inputs,"--with-omp-rules"]
        f.call("plan","planned",*flags,tk=old)
        f.call("install","installed",*flags,tk=old)
        f.state.mkdir(exist_ok=True)
        notes = f.state/"preferences"
        notes.write_text(PRIVATE)
        hook = a/".git/hooks/fixture-hook"
        hook.write_text("# synthetic inactive hook\n")
        hook.chmod(0o700)
        extra = a/"notes.txt"
        extra.write_text("synthetic project file")
        extra.chmod(0o640)
        docs = f.state/"documents.jsonl"
        ledger = f.state/"orca-ledger.jsonl"
        docs.write_text(json.dumps(DOC)+"\n")
        f.call("verify","pass",tk=old)
        before = manifest(f.state)
        for cmd, status in (("plan","planned"),("install","installed")):
            f.call(cmd,status,"--upgrade-from",old,env=f.port)
        assert before==manifest(f.state)
        key = f.check(first,"upgraded",1,fact="requirements")
        f.project("other")
        b = f.p
        f.call("plan","planned",*f.inputs,env=f.port)
        f.call("install","installed",*f.inputs,env=f.port)
        f.state.mkdir(exist_ok=True)
        (f.state/"documents.jsonl").write_text(json.dumps(dict(DOC,topic="quota"))+"\n")
        f.call("plan","unchanged")
        f.call("install","unchanged")
        other = f.check(first,"second",1,"quota","requirements")
        assert key != other
        b_before = manifest(b)
        early_hash = dump(first,early)
        f.select(a)
        docs.write_text((json.dumps(dict(DOC,fact="policy"))+"\n")*2)
        f.call("plan","unchanged")
        update = f.call("install","unchanged")["memory"]
        assert update["new_documents"]==1 and update["new_vectors"]==1
        assert f.check(first,"updated",1)==key
        prior_hash = dump(first,prior)
        f.append(1,"Inspect the garden without fertilizer")
        f.stable(2)
        f.replay()
        assert f.check(first,"backup",2)==key
        garden = f.event("garden without fertilizer", ("garden","not","fertilizer"))
        assert garden != key
        a_before = manifest(a)
        original_ledger = ledger.read_bytes()
        final_hash = dump(first,final)
        assert manifest(a)==a_before
    # Hold the source and its database cold throughout all destructive simulations.
    db_before = manifest(first/"db")
    backup = base/"archive"
    original = base/"preserved"
    assert copy_checked(a,backup)==a_before
    a.rename(original)
    assert copy_checked(backup,a)==a_before
    for label, archive, checksum, expected in (("stale-revision",early,early_hash,2),
                                               ("missing-row",prior,prior_hash,2)):
        assert filehash(archive)==checksum
        with svc.launch(label, archive) as root:
            code, data = f.probe("plan","--status")
            verify, _ = f.probe("verify")
            print(label, "status",code,data["verdict"],"verify",verify,
                  data.get("error",data.get("next","")), "sql",counts(root,a))
            if not code or not verify:
                failures.append(label)
            else:
                assert code==expected and verify==1
                assert "restore" in data["error"]
                if label=="missing-row":
                    assert "matching private backup" in data["error"]
                    refused=f.call("plan","refused","--recall","hard drive capacity",code=2)
                    assert "matching private backup" in refused["error"] and "memory" not in refused
            assert manifest(a)==a_before
    assert filehash(final)==final_hash
    with svc.launch("matching", final) as restored:
        assert f.check(restored,"restored",2)==key
        assert manifest(a)==a_before
        assert f.event("garden without fertilizer", ("garden","not","fertilizer")) == garden
        hits = request(svc.port,"/api/v1/vsearch",workspace=digest(str(b)),scope="workspace",
                       query="garden without fertilizer",tags=["conductor_summary"],max_results=10)["results"]
        assert all(h["workspace_hash"]==digest(str(b)) and h["source_path"]==other for h in hits)
        f.select(b)
        assert f.check(restored,"second-restored",1,"quota","requirements")==other
        assert manifest(b)==b_before
        f.select(a)
        checkpoint = next(p for p in (f.mark/".blood-index").iterdir()
                          if re.fullmatch("[0-9a-f]{64}",p.name))
        held_checkpoint = base/"held-checkpoint"
        checkpoint.rename(held_checkpoint)
        try:
            m = f.call("plan","attention","--status",code=1)["memory"]
            assert [m[k] for k in ("eligible","local_vectors","server_embedded","pending","failed")]==[2,1,2,1,0]
            f.verify_memory_failure()
            print("one missing local checkpoint: status 1 verify 1")
        finally:
            held_checkpoint.rename(checkpoint)
        assert manifest(a)==a_before
        # This is the restored copy only. Never move an original file during fault injection.
        held = base/"held-ledger"
        ledger.rename(held)
        try:
            code, data = f.probe("plan","--status")
            verify, _ = f.probe("verify")
            print("omitted ledger", code, data["verdict"], "verify",verify, "eligible",
                  (data.get("memory") or {}).get("eligible"), "sql", counts(restored,a),
                  data.get("diagnosis",data.get("error")))
            if code==0:
                m = data["memory"]
                assert [m[k] for k in ("eligible","local_vectors","server_embedded","pending","failed")]==[1,1,1,0,0]
                assert counts(restored,a)==[2,2,0,2,2]
                assert len([p for p in (f.mark/".blood-index").iterdir()
                            if re.fullmatch("[0-9a-f]{64}",p.name)])==2
            if code and verify:
                assert code==2 and verify==1 and "matching private backup" in data["error"]
            if code==0 or verify==0:
                failures.append("omitted-ledger")
        finally:
            held.rename(ledger)
        assert manifest(a)==a_before
        f.append(2,"Review the bridge construction schedule")
        f.stable(3)
        f.replay()
        assert f.check(restored,"append",3)==key
        bridge = f.event("bridge construction schedule", ("bridge","construction"))
        assert bridge not in (garden,key)
        assert ledger.read_bytes().startswith(original_ledger)
        after = manifest(f.state)
    with svc.launch("restarted",restart=restored):
        assert f.check(restored,"restarted",3)==key
        assert f.event("bridge construction schedule", ("bridge","construction"))==bridge
        assert f.event("garden without fertilizer", ("garden","not","fertilizer"))==garden
        assert manifest(f.state)==after
        f.select(b)
        assert f.check(restored,"second-restarted",1,"quota","requirements")==other
        assert manifest(b)==b_before
        f.select(a)
    f.profile=re.sub(r'\(allow network-outbound [^\n]+', '', f.profile)
    assert "(deny network*)" in f.profile and "allow network" not in f.profile
    error = f.call("plan","missing_prerequisite","--status",code=3)
    assert "loopback" in error["error"]
    f.verify_memory_failure()
    f.call("plan","planned","--rollback-to",old)
    f.call("install","rolled_back","--rollback-to",old)
    f.call("verify","pass",tk=old)
    assert manifest(f.state)==after
    assert notes.read_text()==PRIVATE and ledger.read_bytes().startswith(original_ledger)
    for p in (hook,extra):
        assert manifest(a)[str(p.relative_to(a))]==a_before[str(p.relative_to(a))]
    assert manifest(backup)==manifest(original)==a_before
    assert manifest(first/"db")==db_before and manifest(b)==b_before
    assert filehash(final)==final_hash
    print("offline exit 3 verify 1 rollback plan 0 rollback 0 historical verify 0, all preserved")
    print("CLI observations", f.count,"unexpected scenarios", failures)
    return failures


