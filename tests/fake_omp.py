#!/usr/bin/env python3
import json, os, sys, time, signal, subprocess
ROLES = {"implement": "devin/claude-sonnet-5-5:high", "review": "devin/claude-opus-5:high",
         "slow": "openai-codex/gpt-6-astra:high", "verify": "openai-codex/gpt-6.1-sol:high",
         "security": "openai-codex/gpt-6-astra:high", "review2": "devin/claude-opus-5:high,openai-codex/r:high",
         "reviewmix": "openai-codex/r:high,devin/claude-opus-5:high"}
a = sys.argv[1:]
if os.environ.get("FAKE_CALL_LOG"):
    with open(os.environ["FAKE_CALL_LOG"], "a") as f:
        f.write("called\n")
def opt(n):
    for i, x in enumerate(a):
        if x == n: return a[i + 1]
        if x.startswith(n + "="): return x.split("=", 1)[1]
if a[:1] == ["usage"]:
    if os.environ.get("FAKE_USAGE_FLAG") and os.path.exists(os.environ["FAKE_USAGE_FLAG"]):
        time.sleep(1000)
    if os.environ.get("FAKE_USAGE_FAIL"):
        sys.exit(1)
    inconclusive = os.environ.get("FAKE_INCONCLUSIVE", "").split(",")
    blocked = [p for p in os.environ.get("FAKE_BLOCKED", "").split(",") if p]
    reps, cap = [], {}
    for p in ["devin", "openai-codex", "anthropic"]:
        b = p in blocked
        if p in inconclusive:
            reps.append({"provider": p, "error": "fetch failed"}); cap[p] = []; continue
        reps.append({"provider": p, "metadata": {"limitReached": b, "allowed": not b},
                     "limits": [{"amount": {"remainingFraction": 0 if b else 0.5},
                                 "window": {"resetsAt": int(os.environ.get("FAKE_RESET_MS", "1999999999000"))}}]})
        if p in os.environ.get("FAKE_PARTIAL", "").split(","):
            reps.append({"provider": p, "metadata": {"limitReached": False, "allowed": True},
                         "limits": [{"amount": {"remainingFraction": 0.3}}]})
            reps[-2]["metadata"] = {"limitReached": True}
        cap[p] = [{"accounts": 1, "usedAccounts": 1 if b else 0.5, "remainingAccounts": 0 if b else 0.5, "window": "5h"}]
    print(json.dumps({"reports": reps, "capacity": cap})); sys.exit(0)
if a[:2] == ["config", "get"]:
    print(json.dumps({"key": "modelRoles", "value": ROLES})); sys.exit(0)
if a[:1] == ["token"]:
    sys.exit(1)
model = opt("--model"); cwd = opt("--cwd")
sel = ROLES.get(model[1:], model) if model.startswith("@") else model
prov, mod = sel.split(":")[0].split("/", 1)
with open(os.environ["FAKE_LOG"], "a") as f:
    f.write(json.dumps({"argv": a, "provider": prov, "pid": os.getpid()}) + "\n")
def ev(text="done", stop="stop", err=None):
    m = {"role": "assistant", "provider": prov, "model": mod, "credentialId": 1, "stopReason": stop,
         "usage": {"input": 100, "output": 10, "cost": {"total": 0.01}}, "content": [{"type": "text", "text": text}]}
    if err: m["errorMessage"] = err
    print(json.dumps({"type": "message_end", "message": m}), flush=True)
sys.stderr.write('Warning: MCP server "viggle" failed to connect: HTTP 401: unauthorized\n')
modes = os.environ.get("FAKE_MODE", "ok").split(",")
if prov in os.environ.get("FAKE_LIMIT_PROVIDERS", "").split(","):
    ev("", "error", "429 Too Many Requests: usage limit reached for this plan"); sys.exit(1)
if prov in os.environ.get("FAKE_POLICY_PROVIDERS", "").split(","):
    ev("", "error", "Codex error event: This content was flagged for possible cybersecurity risk. (code=cyber_policy)"); sys.exit(1)
prompt = open(opt("-p")[1:]).read()
for m in modes:
    if m == "ok":
        open(os.path.join(cwd, "hello.txt"), "w").write("hi from %s\n" % prov)
    elif m == "check":
        ev(json.dumps({"x": os.path.exists(os.path.join(cwd, "assets/x.json")),
                       "big": os.path.exists(os.path.join(cwd, "big/b.txt")),
                       "nm": os.path.islink(os.path.join(cwd, "node_modules")),
                       "nmfile": os.path.exists(os.path.join(cwd, "node_modules/dep/index.js")),
                       "preamble": "conductor worker" in prompt, "readonly": "READ-ONLY" in prompt,
                       "resume_note": "continuing an interrupted run" in prompt}))
    elif m == "probe":
        import subprocess as sp
        n = len([l for l in sp.run(["git","-C",cwd,"ls-files","-t"],capture_output=True,text=True).stdout.splitlines() if not l.startswith("S ")])
        miss = [p for p in os.environ.get("FAKE_PATHS","").split(",") if p and not os.path.exists(os.path.join(cwd,p))]
        tsc = sp.run([os.path.expanduser("~/.nvm/versions/node/v22.22.3/bin/node"),"node_modules/typescript/bin/tsc","--noEmit","-p","."],cwd=cwd,capture_output=True,text=True)
        ev(json.dumps({"materialized": n, "missing": miss, "tsc_rc": tsc.returncode, "tsc": (tsc.stdout+tsc.stderr)[-400:],
                       "status": sp.run(["git","-C",cwd,"status","--porcelain"],capture_output=True,text=True).stdout[:400]}))
    elif m == "paths":
        miss = [p for p in os.environ.get("FAKE_PATHS", "").split(",") if p and not os.path.lexists(os.path.join(cwd, p))]
        ev(json.dumps({"missing": miss}))
    elif m == "stubborn":
        subprocess.Popen([sys.executable, "-c", "import signal,time,os; signal.signal(signal.SIGTERM, signal.SIG_IGN); open(os.environ['FAKE_MARK'],'w').write(str(os.getpid())); time.sleep(1000)"])
        time.sleep(0.5)
    elif m == "lock":
        gd = subprocess.run(["git", "-C", cwd, "rev-parse", "--git-dir"], capture_output=True, text=True).stdout.strip()
        open(os.path.join(cwd, gd, "index.lock") if not os.path.isabs(gd) else os.path.join(gd, "index.lock"), "w").write("")
        open(os.path.join(cwd, "newfile.txt"), "w").write("precious\n")
    elif m == "crlf":
        open(os.path.join(cwd, "crlf.txt"), "wb").write(b"a\r\nB\r\n")
    elif m == "comment":
        p = os.path.join(cwd, "tests/a.test.ts")
        t = open(p).read(); open(p, "w").write(t.replace("  expect(add(1, 2)).toBe(3);", "  // expect(add(1, 2)).toBe(3);"))
    elif m == "seehello":
        ev(json.dumps({"hello": os.path.exists(os.path.join(cwd, "hello.txt"))}))
    elif m == "mixedlimit":
        ev("step one", "stop")
        prov = "openai-codex"; mod = "x"
        ev("", "error", "429 Too Many Requests: usage limit reached"); sys.exit(1)
    elif m == "mcp429":
        sys.stderr.write('Warning: MCP server "x" failed to connect:\n  HTTP 429 Too Many Requests\n  [WWW-Authenticate: Bearer]\n'); sys.stderr.flush()
        ev("", "stop"); sys.exit(3)
    elif m == "blockcomment":
        p = os.path.join(cwd, "tests/a.test.ts"); t = open(p).read()
        open(p, "w").write(t.replace("  expect(add(1, 2)).toBe(3);\n", "  /*\n  expect(add(1, 2)).toBe(3);\n  */\n"))
    elif m == "deluni":
        os.remove(os.path.join(cwd, "tests/\u00e9.test.ts"))
    elif m == "deltest":
        os.remove(os.path.join(cwd, "tests/sp ace.test.ts"))
    elif m == "longblock":
        p = os.path.join(cwd, "tests/long.test.ts"); L = open(p).read().split("\n")
        L.insert(1, "/*"); L.insert(len(L) - 1, "*/"); open(p, "w").write("\n".join(L))
    elif m == "errsequence":
        prov = "devin"; ev("", "error", "429 quota exhausted")
        prov = "openai-codex"; ev("fine", "stop"); ev("", "error", "401 invalid token"); sys.exit(1)
    elif m == "bigedit":
        sp = __import__("subprocess")
        sp.run(["git", "-C", cwd, "update-index", "--no-skip-worktree", "big/b.txt"]); sp.run(["git", "-C", cwd, "checkout", "--", "big/b.txt"])
        open(os.path.join(cwd, "big/b.txt"), "w").write("changed\n")
    elif m == "seebig":
        p = os.path.join(cwd, "big/b.txt"); ev(json.dumps({"big": open(p).read() if os.path.exists(p) else None}))
    elif m == "staletext":
        ev("ACCEPT", "stop"); ev("", "stop"); sys.exit(0)
    elif m == "longuni":
        p = os.path.join(cwd, "tests/\u00e9.long.test.ts"); L = open(p).read().split("\n")
        L.insert(1, "/*"); L.insert(len(L) - 1, "*/"); open(p, "w").write("\n".join(L))
    elif m == "hangfile":
        open(os.path.join(cwd, "x.hang"), "w").write("data\n")
    elif m == "newbig":
        os.makedirs(os.path.join(cwd, "big"), exist_ok=True); open(os.path.join(cwd, "big/new2.txt"), "w").write("n\n")
    elif m == "bigrename":
        sp = __import__("subprocess")
        sp.run(["git", "-C", cwd, "update-index", "--no-skip-worktree", "big/b.txt"]); sp.run(["git", "-C", cwd, "checkout", "--", "big/b.txt"])
        os.rename(os.path.join(cwd, "big/b.txt"), os.path.join(cwd, "big/renamed.txt"))
    elif m == "seerenamed":
        p = os.path.join(cwd, "big/renamed.txt"); ev(json.dumps({"renamed": open(p).read() if os.path.exists(p) else None}))
    elif m == "movetest":
        os.rename(os.path.join(cwd, "tests/long.test.ts"), os.path.join(cwd, "src/fixture.ts"))
    elif m == "renamein":
        os.rename(os.path.join(cwd, "tests/long.test.ts"), os.path.join(cwd, "tests/fixture.ts"))
    elif m in ("subedit", "subcommit", "subnogm"):
        sp = __import__("subprocess"); sub = os.environ.get("FAKE_SUBPATH", "sub")
        sp.run(["git", "-c", "protocol.file.allow=always", "-C", cwd, "submodule", "update", "--init"], capture_output=True)
        open(os.path.join(cwd, sub, "precious.txt"), "w").write("do not lose\n")
        if m == "subcommit":
            sp.run(["git", "-C", os.path.join(cwd, sub), "add", "-A"]); sp.run(["git", "-C", os.path.join(cwd, sub), "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", "inside"])
        if m == "subnogm":
            os.remove(os.path.join(cwd, ".gitmodules"))
    elif m == "subrm":
        sp = __import__("subprocess")
        sp.run(["git", "-c", "protocol.file.allow=always", "-C", cwd, "submodule", "update", "--init"], capture_output=True)
        open(os.path.join(cwd, "sub/precious.txt"), "w").write("do not lose\n")
        sp.run(["git", "-C", cwd, "rm", "--cached", "-q", "sub"]); open(os.path.join(cwd, ".gitignore"), "a").write("sub/\n")
    elif m == "usagehang":
        open(os.environ["FAKE_USAGE_FLAG"], "w").write("1")
    elif m == "sleep":
        time.sleep(1000)
    elif m == "barrier":
        release = os.path.join(os.environ["FAKE_RELEASE_DIR"], os.environ["CONDUCTOR_TASK_ID"])
        ready_dir = os.environ.get("FAKE_READY_DIR")
        deadline = None
        if ready_dir:
            deadline = time.monotonic() + int(opt("--max-time"))
            with open(os.path.join(ready_dir, os.environ["CONDUCTOR_TASK_ID"]), "w"):
                pass
        while not os.path.exists(release):
            if deadline is not None and time.monotonic() >= deadline:
                sys.exit("fake barrier deadline exceeded")
            time.sleep(0.03)
    elif m == "hint":
        sys.stderr.write("[Recovery]\n  Main: omp --resume 01a205d3-daa5-719d-811b-7c92a6f52e94\n"); sys.stderr.flush()
    elif m == "child":
        subprocess.Popen(["sleep", "1000"])
    elif m == "weaken":
        p = os.path.join(cwd, "tests/a.test.ts")
        s = open(p).read().replace("  expect(add(1, 2)).toBe(3);\n", "").replace("test('neg'", "test.skip('neg'")
        open(p, "w").write(s)
    elif m == "touchbase":
        open(os.path.join(os.environ["FAKE_BASE"], "touched.txt"), "w").write("x")
    elif m == "deadline":
        ev("", "aborted", "Deadline exceeded"); sys.exit(1)
    elif m == "selfkill":
        os.kill(os.getpid(), signal.SIGTERM)
    elif m == "cost":
        ev("", "stop"); sys.exit(3)
ev("done by %s" % prov)
