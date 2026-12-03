#!/usr/bin/env python3
"""Run one conductor task as a headless `omp` worker and record it in a ledger.

  conductor.py run --id T1-a1 --role implement --repo PATH --task FILE [--base REF] [--readonly]
                   [--against T0-a1 ...] [--resume-from T1-a0] [--max-time 30m] [--max-cost USD]
  conductor.py apply  --id T1-a1 --to PATH [--check]   # apply a worker's diff.patch to a checkout
  conductor.py cancel --id T1-a1                       # stop a running task (worker killed, ledger written)
  conductor.py clean  --id T1-a1 [--force]             # remove a finished worker's worktree + branch
  conductor.py gc     [--apply]                        # list/remove leftover worktrees of finished tasks
  conductor.py judge  --questions JSON [--state JSON]  # typed decision from Jev (TypeSafe System One)
  conductor.py status [--json [--since ISO]]           # running, recent, blocked providers, resets (--json: one object)
  conductor.py usage                                   # per-provider capacity, limits and reset times

Use a fresh --id for every attempt. Everything in the ledger comes from omp's own JSON events, git,
and `omp usage` snapshots; nothing is estimated. Limits and switching rules come from ../policy.json.
Automated here: worktree setup (sparse-checkout + dependency links), independence (--against, which
also applies the implementer's patch for review), switching provider on a usage limit or
content-policy refusal, failure classification, diff capture and quality flags, interrupt cleanup.
Not automated: judging quality, retries after a failed gate, PRs.
"""
import argparse, datetime, fcntl, glob, json, math, os, re, shutil, signal, subprocess, sys, time

HOME = os.path.abspath(os.path.expanduser(os.environ.get("CONDUCTOR_HOME", "~/.conductor")))
LEDGER = os.path.join(HOME, "ledger")
RUNNING = os.path.join(HOME, "running")
EVENTS = os.path.join(HOME, "events.log")       # quota switches, blocks, resets (append-only)
BLOCKED = os.path.join(HOME, "blocked.json")    # provider -> {at, resetsAt, task}
WRAPPERS = os.path.join(HOME, "wrappers")       # <id>.json for every live `run`, from reservation to ledger write
OMP = os.environ.get("CONDUCTOR_OMP", "omp")    # overridable for tests
GRACE_S = int(os.environ.get("CONDUCTOR_GRACE_S", "60"))
QUEUE_S = int(os.environ.get("CONDUCTOR_QUEUE_S", "3600"))
POLICY_OVERRIDE = os.environ.get("CONDUCTOR_POLICY")
POLICY_PATH = POLICY_OVERRIDE if POLICY_OVERRIDE is not None else \
    os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "policy.json")

USAGE_LIMIT_RE = re.compile(
    r"usage[ _-]?limit|(?:exceeded|exhausted|out of)\s+(?:your\s+|the\s+|any\s+)?quota|quota\s+(?:exceeded|exhausted|reached|limit)|"
    r"rate[ _-]?limit|too many requests|\b429\b|limit (?:reached|exceeded)|"
    r"insufficient[ _](?:quota|balance|credit)|out of credits|credit balance", re.I)
POLICY_RE = re.compile(r"cyber_policy|content[ _-]?policy|flagged for|safety (?:system|policy)|usage policies", re.I)
AUTH_RE = re.compile(r"\b401\b|unauthori[sz]ed|invalid[ _-]?(?:api[ _-]?key|token|credentials)|authentication failed|"
                     r"no (?:api key|credentials)", re.I)
DEADLINE_RE = re.compile(r"deadline exceeded|max[ _-]?time", re.I)
MCP_NOISE_RE = re.compile(r"^\s*(?:Warning: MCP server|\[WWW-Authenticate)", re.I)
TEST_PATH_RE = re.compile(r"(^|/)(tests?|__tests__|spec)/|[._-](test|spec)\.[A-Za-z0-9]+$|(^|/)test_[^/]+\.py$")
ASSERT_RE = re.compile(r"\bexpect\s*\(|\bassert\w*\b|\.should\b|\bto(?:Be|Equal|Throw|Match|Contain)\w*\s*\(|"
                       r"(?:^|[\s;])(?:it|test)\s*\(|\bt\.(?:Error|Fatal)f?\s*\(")
SKIP_RE = re.compile(r"\.(?:skip|only|todo)(?:\s*\.\s*[A-Za-z]+)*\s*(?:[(`]|(?://.*|/\*.*?\*/\s*)?$)|\b(?:xit|xdescribe|xtest)\s*\(|@pytest\.mark\.(?:skip|xfail)|"
                     r"@unittest\.skip|\bt\.Skip\s*\(|#\[ignore\]")
TEST_NAME_RE = re.compile(r"[._-](?:test|spec)\.[A-Za-z0-9]+$|^test_[^/]+\.py$|_test\.[A-Za-z0-9]+$")
COMMENT_RE = re.compile(r"^\s*(?://|#|/\*|\*|--|<!--)")
SIGNALS = (signal.SIGTERM, signal.SIGHUP, signal.SIGINT)


CANCEL = None    # the run's Signals while in a cancellable phase (setup, queue, attempts); None during cleanup


def run_proc(cmd, text, timeout=None):
    """subprocess.run that, in a cancellable phase, stops (killing the child's whole group, e.g. a git
    LFS smudge filter) as soon as a signal is recorded, instead of blocking until the child exits."""
    if CANCEL is None and timeout is None:
        return subprocess.run(cmd, capture_output=True, text=text, stdin=subprocess.DEVNULL)
    p = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, stdin=subprocess.DEVNULL,
                         text=text, start_new_session=True)
    end = time.time() + timeout if timeout else None
    done = False
    try:
        while True:
            try:
                out, err = p.communicate(timeout=0.2)
                done = True
                return subprocess.CompletedProcess(cmd, p.returncode, out, err)
            except subprocess.TimeoutExpired:
                if CANCEL is not None and CANCEL.got:
                    raise Interrupted(CANCEL.got)
                if end and time.time() > end:
                    raise subprocess.TimeoutExpired(cmd, timeout)
    finally:
        if not done:
            kill_group(p.pid)                # the whole group, even if the leader already exited
            try:
                p.communicate(timeout=5)
            except subprocess.TimeoutExpired:
                pass


def sh(cmd, timeout=None):
    return run_proc(cmd, True, timeout)


def git(repo, *args, **kw):
    return sh(["git", "-C", repo] + list(args), **kw)


def git_bytes(repo, *args):
    """Raw bytes (no newline translation: CRLF content must survive into patches)."""
    return run_proc(["git", "-C", repo] + list(args), False)


def must(r, what):
    if r.returncode:
        err = r.stderr if isinstance(r.stderr, str) else r.stderr.decode("utf-8", "replace")
        raise RuntimeError("%s failed: %s" % (what, err.strip()[:300]))
    return r


def log(msg):
    print("conductor: " + msg, file=sys.stderr, flush=True)


def note_event(kind, **kw):
    """Append to events.log and echo a loud line: the coordinator must relay these to the user."""
    rec = dict(kw, kind=kind, at=time.time())
    try:
        with open(EVENTS, "a") as f:
            f.write(json.dumps(rec) + "\n")
    except OSError:
        pass
    log("%s: %s" % (kind.upper(), json.dumps(kw)))


def parse_duration(s):
    """'90', '90s', '30m', '2h30m', '1h 5m 10s' -> seconds."""
    t = str(s).strip().lower().replace(" ", "")
    if re.fullmatch(r"\d+", t):
        return int(t)
    parts = re.findall(r"(\d+)([hms])", t)
    if not parts or "".join(n + u for n, u in parts) != t:
        raise ValueError("bad duration: %r (use e.g. 600, 45m, 2h30m)" % s)
    return sum(int(n) * {"h": 3600, "m": 60, "s": 1}[u] for n, u in parts)


def policy_error(reason):
    source = "default policy.json" if POLICY_OVERRIDE is None else "CONDUCTOR_POLICY"
    sys.exit("conductor: %s: %s" % (source, reason))


def load_policy():
    if POLICY_OVERRIDE == "":
        policy_error("empty path")
    try:
        with open(POLICY_PATH, encoding="utf-8") as f:
            policy = json.load(f, parse_constant=lambda _: policy_error("invalid JSON"))
    except FileNotFoundError:
        if POLICY_OVERRIDE is None and not os.path.islink(POLICY_PATH):
            return {}
        policy_error("policy file not found")
    except OSError as e:
        policy_error("cannot read policy: %s" % e.strerror)
    except (ValueError, RecursionError):
        policy_error("invalid JSON")

    if not isinstance(policy, dict):
        policy_error("policy must be an object")
    for section in ("limits", "quota", "worktree", "independence", "roles"):
        if not isinstance(policy.get(section, {}), dict):
            policy_error("%s must be an object" % section)
    limits, quota = policy.get("limits", {}), policy.get("quota", {})
    for field, value in (("limits.max_workers", limits.get("max_workers", 0)),
                         ("limits.per_provider", limits.get("per_provider", 0)),
                         ("quota.max_switches", quota.get("max_switches", 2))):
        if type(value) is not int or value < 0:
            policy_error("%s must be a non-negative integer" % field)
    if not isinstance(quota.get("auto_switch", True), bool):
        policy_error("quota.auto_switch must be a boolean")
    for field, value in (("quota.switch_to", quota.get("switch_to", [])),
                         ("worktree.link_untracked", policy.get("worktree", {}).get("link_untracked", [])),
                         ("independence.alternate_roles", policy.get("independence", {}).get("alternate_roles", [])),
                         ("worker_flags", policy.get("worker_flags", []))):
        if not isinstance(value, list) or not all(isinstance(item, str) for item in value):
            policy_error("%s must be a list of strings" % field)
    for roles in policy.get("roles", {}).values():
        if not isinstance(roles, list) or not all(isinstance(role, str) for role in roles):
            policy_error("roles entries must be lists of strings")
    try:
        parse_duration(policy.get("worker_timeout", "30m"))
    except ValueError:
        policy_error("worker_timeout must be a duration")
    budget = policy.get("worker_max_cost_usd")
    if budget is not None:
        try:
            valid_budget = type(budget) in (int, float, str) and 0 <= float(budget) < math.inf
        except (ValueError, OverflowError):
            valid_budget = False
        if not valid_budget:
            policy_error("worker_max_cost_usd must be null or a finite non-negative number")
    return policy


POLICY = load_policy()
LIMITS = {"max_workers": POLICY.get("limits", {}).get("max_workers", 0),
          "per_provider": POLICY.get("limits", {}).get("per_provider", 0)}
WT_POLICY = POLICY.get("worktree", {})
QUOTA = POLICY.get("quota", {})


def redact(text, secret):
    return text.replace(secret, "***") if secret else text


def jload(path, default=None):
    try:
        with open(path) as f:
            return json.load(f)
    except (OSError, ValueError):
        return default


def jdump(obj, path):
    tmp = path + ".tmp%d" % os.getpid()
    with open(tmp, "w") as f:
        json.dump(obj, f, indent=2)
    os.replace(tmp, path)


class FileLock:
    def __init__(self, name, timeout=None):
        self.path = os.path.join(HOME, name)
        self.timeout, self.held = timeout, False

    def __enter__(self):
        os.makedirs(HOME, exist_ok=True)
        self.f = open(self.path, "w")
        if CANCEL is None and self.timeout is None:
            fcntl.flock(self.f, fcntl.LOCK_EX)
            self.held = True
            return self
        end = time.time() + self.timeout if self.timeout else None
        while True:                       # cancellable/bounded wait: a stuck holder must not hang us
            try:
                fcntl.flock(self.f, fcntl.LOCK_EX | fcntl.LOCK_NB)
                self.held = True
                return self
            except BlockingIOError:
                if CANCEL is not None and CANCEL.got:
                    self.f.close()
                    raise Interrupted(CANCEL.got)
                if end and time.time() > end:
                    self.f.close()
                    raise TimeoutError("lock %s busy" % self.path)
                time.sleep(0.05)

    def __exit__(self, *a):
        self.f.close()


def provider_of(selector):
    return (selector or "").split(",")[0].split(":")[0].split("/")[0] or None


def selectors_of(selector):
    return [s.strip() for s in (selector or "").split(",") if s.strip()]


# ---------------------------------------------------------------- quota observation

def usage_raw():
    t = time.time()                       # observation time = when we asked, not when it answered
    try:
        r = sh([OMP, "usage", "--json"], timeout=120)
        d = json.loads(r.stdout) if r.returncode == 0 else None
        if isinstance(d, dict):
            d["_observed_at"] = t
        return d
    except (ValueError, OSError, subprocess.TimeoutExpired):
        return None


def snapshot(raw=None):
    """provider -> first capacity window {accounts, usedAccounts, remainingAccounts}."""
    d = raw if raw is not None else usage_raw()
    if not d:
        return {"error": "omp usage unavailable"}
    return {p: v[0] for p, v in d.get("capacity", {}).items() if v}


def provider_state(raw=None):
    """provider -> {credentials, limited, blocked, resetsAt}; blocked = every credential reports a limit."""
    d = raw if raw is not None else usage_raw()
    out = {}
    for rep in (d or {}).get("reports", []):
        p = rep.get("provider")
        if not p:
            continue
        s = out.setdefault(p, {"credentials": 0, "limited": 0, "usable": 0, "resetsAt": None, "minRemaining": None,
                               "observed_at": (d or {}).get("_observed_at", 0)})
        s["credentials"] += 1
        md = rep.get("metadata") or {}
        lims = rep.get("limits") or []
        hit = bool(md.get("limitReached")) or md.get("allowed") is False or \
            any((l.get("amount") or {}).get("remainingFraction", 1) <= 0 for l in lims)
        exhausted, every, unknown_exhausted = [], [], False
        for l in lims:
            rf = (l.get("amount") or {}).get("remainingFraction")
            if rf is not None:
                s["minRemaining"] = rf if s["minRemaining"] is None else min(s["minRemaining"], rf)
            ra = (l.get("window") or {}).get("resetsAt")
            if ra:
                every.append(ra)
            if rf is not None and rf <= 0:
                if ra:
                    exhausted.append(ra)
                else:
                    unknown_exhausted = True       # that window may outlast the known ones
        # a credential is back when its exhausted windows reset (a healthy window's time is irrelevant)
        back = None if (not hit or unknown_exhausted) else (max(exhausted) if exhausted else min(every) if every else None)
        if back and (s["resetsAt"] is None or back < s["resetsAt"]):
            s["resetsAt"] = back
        s["limited"] += hit
        # usable needs positive evidence; a report with an error and no data proves nothing
        s["usable"] += (not hit) and (md.get("allowed") is True or md.get("limitReached") is False or
                                      any(((l.get("amount") or {}).get("remainingFraction") or 0) > 0 for l in lims))
    for s in out.values():
        s["blocked"] = s["credentials"] > 0 and s["limited"] >= s["credentials"]
    return out


def usage_diff(before, after):
    out = {}
    for p, a in (after or {}).items():
        b = (before or {}).get(p)
        if isinstance(a, dict) and isinstance(b, dict) and "usedAccounts" in a and "usedAccounts" in b:
            out[p] = round(a["usedAccounts"] - b["usedAccounts"], 4)
    return out


def fmt_ts(ms):
    return time.strftime("%Y-%m-%d %H:%M", time.localtime(ms / 1000)) if ms else "unknown"


def mark_blocked(provider, task_id, state):
    with FileLock("blocked.lock"):
        b = jload(BLOCKED, {}) or {}
        b[provider] = {"at": time.time(), "task": task_id, "resetsAt": (state.get(provider) or {}).get("resetsAt")}
        jdump(b, BLOCKED)


def check_resets(state):
    """Providers we saw blocked that `omp usage` now shows usable (>= 1 credential not limited). An
    unavailable or silent usage report proves nothing, so it never counts as a reset."""
    if not state:
        return []
    freed = []
    with FileLock("blocked.lock"):
        b = jload(BLOCKED, {}) or {}
        for p, info in list(b.items()):
            s = state.get(p)
            # only an observation made after the block was recorded can clear it (no stale resets)
            if s and s.get("usable", 0) >= 1 and s.get("observed_at", 0) > info.get("at", 0):
                freed.append((p, info))
                del b[p]
        if freed:
            jdump(b, BLOCKED)
    for p, info in freed:
        note_event("quota_reset", provider=p, blocked_since=time.strftime("%H:%M", time.localtime(info["at"])))
    return [p for p, _ in freed]


# ---------------------------------------------------------------- roles and processes

_ROLES = None


def model_roles():
    global _ROLES
    if _ROLES is None:
        try:
            v = json.loads(sh([OMP, "config", "get", "modelRoles", "--json"], timeout=30).stdout)
            _ROLES = v.get("value", v) if isinstance(v, dict) else {}
        except Exception:
            _ROLES = {}
    return _ROLES


def expand(model):
    """'@role' or 'a,b' -> concrete selector list (the role's whole fallback chain)."""
    return selectors_of(model_roles().get(model[1:])) if model.startswith("@") else selectors_of(model)


def selector_provider(model):
    """Provider of the first selector, or None."""
    sels = expand(model)
    return provider_of(sels[0]) if sels else None


def proc_start(pid):
    """Process start time string, used with the pid to survive pid reuse."""
    try:
        return sh(["ps", "-o", "lstart=", "-p", str(pid)]).stdout.strip() or None
    except OSError:
        return None


def alive(ref):
    """True only if the pid exists AND it is still the process whose start time we recorded (fail closed)."""
    if not ref or not ref.get("pid") or not ref.get("start"):
        return False
    try:
        os.kill(ref["pid"], 0)
    except ProcessLookupError:
        return False
    except OSError:
        pass                      # exists but not ours to signal
    return proc_start(ref["pid"]) == ref["start"]


def kill_group(pid):
    for sig in (signal.SIGTERM, signal.SIGKILL):
        try:
            os.killpg(pid, sig)
        except OSError:
            return
        for _ in range(50):
            try:
                os.killpg(pid, 0)
            except OSError:
                return
            time.sleep(0.1)


class Interrupted(BaseException):
    pass


class Signals:
    """SIGTERM/SIGHUP/SIGINT are only *recorded* (never raised asynchronously), so no signal can land
    inside a finally, a git call, or the ledger write. Waits poll .got and stop at safe checkpoints."""

    def __init__(self):
        self.old, self.got = {}, None

    def __enter__(self):
        if not self.old:                   # idempotent: one object (and one recorded state) for the whole run
            for s in SIGNALS:
                self.old[s] = signal.signal(s, self._handle)
        return self

    def _handle(self, signum, _frame):
        if self.got is None:
            self.got = signal.Signals(signum).name

    def check(self):
        if self.got:
            raise Interrupted(self.got)

    def sleep(self, seconds):
        end = time.time() + seconds
        while time.time() < end:
            self.check()
            time.sleep(min(0.2, max(0, end - time.time())))
        self.check()

    def __exit__(self, *a):
        for s, h in self.old.items():
            signal.signal(s, h)
        self.old = {}


def count_cap_text(cap):
    return "unlimited" if cap == 0 else str(cap)


class Slot:
    """Track wrapper AND worker pids, with optional total and per-provider count caps.
    acquire()/release() instead of a context manager: release() is idempotent and safe to call from
    a finally even when acquire() was interrupted after publishing the slot file."""

    def __init__(self, task_id, provider, model=None, providers=None):
        self.id, self.provider, self.model = task_id, provider, model
        self.providers = sorted({x for x in (providers or []) if x} | {provider}, key=str)   # every provider a fallback chain can reach
        self.path = os.path.join(RUNNING, task_id + ".json")
        self.me = {"pid": os.getpid(), "start": proc_start(os.getpid())}
        self.published = False
        if not self.me["start"]:
            raise RuntimeError("cannot read this process's start time (ps failed); refusing to take a slot")

    def acquire(self, sig):
        os.makedirs(RUNNING, exist_ok=True)
        max_workers, per_provider = LIMITS["max_workers"], LIMITS["per_provider"]
        deadline, said = time.time() + QUEUE_S, False
        while True:
            with FileLock("lock"):
                live = []
                for f in os.listdir(RUNNING):
                    p = os.path.join(RUNNING, f)
                    j = jload(p)
                    if j and (alive(j.get("wrapper")) or alive(j.get("worker"))):
                        live.append(j)
                    elif not f.startswith("."):
                        try: os.remove(p)
                        except OSError: pass
                if any(j.get("id") == self.id for j in live):
                    raise RuntimeError("task id %s is already running" % self.id)
                same = max(sum(1 for j in live if q in (j.get("providers") or [j.get("provider")]))
                           for q in self.providers) if per_provider != 0 else None
                if (max_workers == 0 or len(live) < max_workers) and (same is None or same < per_provider):
                    self.published = True            # set first: an interrupt right after must still release
                    jdump({"id": self.id, "provider": self.provider, "providers": self.providers, "model": self.model, "started": time.time(),
                           "wrapper": self.me, "worker": None}, self.path)
                    return
            if not said:
                provider_count = "" if same is None else ", %d on %s" % (same, self.provider)
                log("queued: %d running%s (caps %s/%s)" % (len(live), provider_count,
                    count_cap_text(max_workers), count_cap_text(per_provider)))
                said = True
            if time.time() > deadline:
                raise RuntimeError("queue timeout: no worker slot in %ds" % QUEUE_S)
            sig.sleep(2)

    def set_worker(self, pid):
        with FileLock("lock"):
            j = jload(self.path)
            if j is None:
                return
            start = proc_start(pid)
            j["worker"] = {"pid": pid, "start": start} if start else None   # no start time = already exited
            jdump(j, self.path)

    def release(self):
        """Idempotent; never hangs: if the semaphore lock stays busy we still drop our own slot file
        (removing it needs no lock for correctness: other runs only ever read or reap it)."""
        if not self.published:
            return                              # never took a slot: nothing to release, no lock to wait for
        try:
            with FileLock("lock", timeout=2):
                self._drop()
        except TimeoutError:
            self._drop()

    def _drop(self):
        j = jload(self.path)
        if j and j.get("wrapper") == self.me:   # only release our own slot
            try: os.remove(self.path)
            except OSError: pass


# ---------------------------------------------------------------- events and classification

def parse_events(path):
    res = {"requests": 0, "usage": {"input": 0, "output": 0, "cacheRead": 0, "cacheWrite": 0}, "cost_api_equiv": 0.0,
           "models": [], "credentialIds": [], "stopReason": None, "text": "", "errors": [], "last_nonempty": "", "last_provider": None, "last_model": None,
           "error_provider": None, "terminal_error": None, "terminal_provider": None}
    try:
        with open(path, errors="replace") as f:
            lines = f.read().split("\n")
    except OSError:
        return res
    for line in lines:
        try:
            e = json.loads(line)
        except ValueError:
            continue
        if not isinstance(e, dict):
            continue
        m = e.get("message", {}) if e.get("type") == "message_end" else {}
        if not isinstance(m, dict) or m.get("role") != "assistant":
            continue
        res["requests"] += 1
        u = m.get("usage") or {}
        for k in res["usage"]:
            res["usage"][k] += u.get(k, 0) or 0
        res["cost_api_equiv"] += (u.get("cost") or {}).get("total", 0) or 0
        sel = "%s/%s" % (m.get("provider"), m.get("model"))
        if sel not in res["models"]: res["models"].append(sel)
        cid = m.get("credentialId")
        if cid is not None and cid not in res["credentialIds"]: res["credentialIds"].append(cid)
        res["stopReason"] = m.get("stopReason")
        res["last_provider"] = m.get("provider") or res["last_provider"]
        res["last_model"] = sel
        res["terminal_error"] = str(m["errorMessage"])[:300] if m.get("errorMessage") else None   # last message only
        res["terminal_provider"] = m.get("provider")
        if m.get("errorMessage"):
            res["errors"].append(str(m["errorMessage"])[:300])
            res["error_provider"] = m.get("provider") or res["error_provider"]
        txt = "".join(c.get("text", "") for c in m.get("content", []) if isinstance(c, dict) and c.get("type") == "text")
        res["text"] = txt                       # terminal message only (a stale earlier report never counts)
        if txt: res["last_nonempty"] = txt
    res["cost_api_equiv"] = round(res["cost_api_equiv"], 6)
    return res


def stderr_tail(path, n=4000):
    """Tail of stderr without MCP connection warnings (header line plus its indented/bracketed continuation)."""
    try:
        with open(path, errors="replace") as f:
            lines = f.read()[-20000:].splitlines()
    except OSError:
        return ""
    keep, in_mcp = [], False
    for l in lines:
        if MCP_NOISE_RE.match(l):
            in_mcp = True
            continue
        if in_mcp and (not l.strip() or l[:1].isspace() or l.lstrip().startswith("[")):
            continue
        in_mcp = False
        keep.append(l)
    return "\n".join(keep)[-n:]


def classify(code, p, err_text, wrapper_timeout, interrupted):
    """-> (status, kind). kind in usage_limit, content_policy, auth, deadline, cost_cap, killed, interrupted, worker_error."""
    model_errs = p.get("terminal_error") or ""      # earlier (retried) errors are history, not the verdict
    blob = model_errs + "\n" + err_text
    if interrupted:
        return "interrupted", "interrupted"
    if wrapper_timeout:
        return "timed_out", "deadline"
    failed = code != 0 or p["stopReason"] == "error"
    if not failed and p["stopReason"] != "aborted":
        return "ok", None
    if code == 3:                                   # authoritative: omp's --max-cost exit code
        return "failed", "cost_cap"
    evidence = model_errs if model_errs.strip() else blob   # stderr only when the model stream has no error
    if USAGE_LIMIT_RE.search(evidence):
        return "failed", "usage_limit"
    if POLICY_RE.search(model_errs):
        return "failed", "content_policy"
    if DEADLINE_RE.search(model_errs):
        return "timed_out", "deadline"
    if code in (-15, -9, -1, 137, 143, 129, -2, 130):
        return "killed", "killed"
    if AUTH_RE.search(model_errs) or (p["requests"] == 0 and AUTH_RE.search(err_text)):
        return "failed", "auth"
    return "failed", "worker_error"


def resume_hint(err_path):
    try:
        with open(err_path, errors="replace") as f:
            raw = f.read()[-20000:]          # raw: the recovery block can follow an MCP warning
    except OSError:
        return None
    m = re.search(r"omp --resume ([0-9a-f-]{8,})", raw)
    return m.group(1) if m else None


# ---------------------------------------------------------------- worktree

def git_bool(repo, key):
    return git(repo, "config", "--bool", key).stdout.strip() == "true"


def pattern_escape(path):
    """Literal path -> anchored gitignore/sparse pattern."""
    e = re.sub(r"([\\*?\[\]])", r"\\\1", path)
    if e[:1] in ("!", "#"):
        e = "\\" + e
    if e.endswith(" "):
        e = e[:-1] + "\\ "
    return "/" + e


def materialized(repo):
    """Paths not skip-worktree. Read as bytes (text mode would turn CR into LF) and decoded losslessly."""
    r = must(git_bytes(repo, "ls-files", "-t", "-z"), "git ls-files")
    out = [e.decode("utf-8", "surrogateescape") for e in r.stdout.split(b"\0")]
    return [e[2:] for e in out if len(e) > 2 and e[0] != "S"]


def git_path(repo, name):
    p = git(repo, "rev-parse", "--git-path", name).stdout.strip()
    return (p if os.path.isabs(p) else os.path.join(repo, p)) if p else None


def make_worktree(repo, wt, base_sha, branch, own):
    """Worktree at base_sha holding exactly the files the source checkout has materialized.
    Sets own['owned'] only once the worktree really exists, so a failed add never deletes a stranger's dir."""
    os.makedirs(os.path.dirname(wt), exist_ok=True)
    try:
        os.mkdir(wt)                       # atomic reservation: only one run can ever own this destination
    except FileExistsError:
        raise RuntimeError("worktree path already exists (another run, or a leftover): %s" % wt)
    own["owned"] = True                    # we created the directory, so it is ours whatever happens next
    if branch:                             # ref creation is atomic too: we own the branch only if *we* made it
        ref = "refs/heads/" + branch
        if git(repo, "rev-parse", "--verify", "--quiet", ref).returncode == 0:
            raise RuntimeError("branch %s already exists (another run?)" % branch)
        must(git(repo, "branch", "--no-track", branch, base_sha), "git branch")
        own["branch_made"] = True          # only after git confirmed it created the ref (an ambiguous ref is kept)
    target = [wt, branch] if branch else ["--detach", wt, base_sha]
    must(git(repo, "worktree", "add", "--no-checkout", *target), "worktree add")
    info = {"sparse": False}
    odd = []
    if git_bool(repo, "core.sparseCheckout"):
        try:
            with open(git_path(repo, "info/sparse-checkout"), encoding="utf-8", errors="surrogateescape") as f:
                patterns = [l.rstrip("\n") for l in f]
        except (OSError, TypeError):
            patterns = []
        mat = materialized(repo)
        odd = [m for m in mat if "\n" in m or "\r" in m]          # cannot be written as a pattern line
        with open(git_path(wt, "info/sparse-checkout") or "", "w", encoding="utf-8", errors="surrogateescape", newline="") as f:
            f.write("\n".join([p for p in patterns if p.strip()] + [pattern_escape(m) for m in mat if m not in odd]) + "\n")
        if git_bool(repo, "extensions.worktreeConfig"):
            must(git(wt, "config", "--worktree", "core.sparseCheckout", "true"), "sparse config")
            must(git(wt, "config", "--worktree", "core.sparseCheckoutCone", "false"), "sparse config")
        info = {"sparse": True, "patterns": len(patterns), "materialized_paths": len(mat)}
    must(git(wt, "reset", "--hard", "-q", base_sha), "worktree checkout")   # honours sparse rules and LFS
    for m in odd:
        must(git(wt, "update-index", "--no-skip-worktree", "--", m), "update-index " + repr(m))
        must(git(wt, "checkout", "--", m), "checkout " + repr(m))
    if info["sparse"]:
        info.update(source_files=len(materialized(repo)), worker_files=len(materialized(wt)))
    info["links"] = link_deps(repo, wt)
    return info


def link_deps(repo, wt):
    """Symlink ignored dependency dirs (node_modules, .venv, ...) from the source checkout into the worktree."""
    linked = []
    ex = git_path(repo, "info/exclude")      # common dir: shared by linked worktrees
    for pat in WT_POLICY.get("link_untracked", ["node_modules"]):
        for srcp in sorted(glob.glob(os.path.join(glob.escape(repo), pat))):
            rel = os.path.relpath(srcp, repo)
            if rel.startswith("..") or rel.split(os.sep)[0] == ".conductor":
                continue
            if git(repo, "check-ignore", "-q", "--", rel).returncode != 0:
                continue                       # tracked or not ignored: never paper over real content
            dst = os.path.join(wt, rel)
            if os.path.lexists(dst):
                continue
            os.makedirs(os.path.dirname(dst), exist_ok=True)
            os.symlink(os.path.realpath(srcp), dst)
            linked.append(rel)
            add_exclude(ex, pattern_escape(rel))   # a symlink is not matched by 'node_modules/' patterns
    return linked


def add_exclude(ex, line):
    if not ex:
        return
    with FileLock("exclude.lock"):
        os.makedirs(os.path.dirname(ex), exist_ok=True)
        try:
            with open(ex) as f:
                have = f.read().splitlines()
        except OSError:
            have = []
        if line not in have:
            with open(ex, "a") as f:
                f.write("\n" + line + "\n")


def _bounded_git(repo, *args):
    """Cleanup git calls are bounded and group-reaped: a hanging repository hook (reference-transaction, ...)
    must not keep a cancelled wrapper from publishing its ledger. Failure leaves the refs for `gc`."""
    try:
        return git(repo, *args, timeout=float(os.environ.get("CONDUCTOR_CLEANUP_S") or 60))
    except subprocess.TimeoutExpired:
        log("cleanup step timed out and was abandoned (run `gc` later): git %s" % " ".join(args[:3]))
        return None


def remove_worktree(repo, wt, branch=None):
    """True when the worktree and (if given) its branch are really gone."""
    _bounded_git(repo, "worktree", "remove", "--force", wt)
    if os.path.exists(wt):
        shutil.rmtree(wt, ignore_errors=True)
        _bounded_git(repo, "worktree", "prune")
    if branch:
        r = _bounded_git(repo, "branch", "-D", branch)
        if r is None or r.returncode:
            return False
    return not os.path.exists(wt)


def porcelain(repo):
    r = git(repo, "status", "--porcelain", "-z", "--untracked-files=all")
    return set(r.stdout.split("\0")) - {""} if r.returncode == 0 else None


def patch_vs(wt, base_sha):
    """Full base-relative patch bytes: commits + uncommitted + untracked. Raises if git fails."""
    must(git(wt, "add", "--sparse", "-A", "-N"), "git add -N")          # --sparse: new files outside the sparse set
    return must(git_bytes(wt, "diff", "--binary", "--no-color", "--no-ext-diff", "--no-textconv", "--src-prefix=a/", "--dst-prefix=b/",
                          base_sha), "git diff").stdout


def numstat_z(raw):
    """`--numstat -z` output -> [{path, added, deleted}] with exact (unquoted) paths; renames use the new path."""
    parts = [p.decode("utf-8", "surrogateescape") for p in raw.split(b"\0")]
    out, i = [], 0
    while i < len(parts) and parts[i]:
        a, d, path = (parts[i].split("\t", 2) + ["", "", ""])[:3]
        old = None
        if path == "" and i + 2 < len(parts):          # rename/copy: ...\t\t<NUL>old<NUL>new<NUL>
            old, path, i = parts[i + 1], parts[i + 2], i + 2
        out.append({"path": path, "added": int(a) if a.isdigit() else None, "deleted": int(d) if d.isdigit() else None})
        if old:
            out[-1]["old_path"] = old
        i += 1
    return out


def initialized_submodules(wt, base_sha=None):
    """Submodules with a checkout (or repository) under `wt`. Gitlinks come from the index AND the base tree
    (a `git rm --cached` must not hide one) and from <gitdir>/modules (where their object stores live).
    Their files and commits are not in diff.patch, so such a worktree is never deleted automatically.
    Raises if git cannot be asked (callers fail closed)."""
    out = []
    listings = [must(git_bytes(wt, "ls-files", "-s", "-z"), "git ls-files -s").stdout]
    if base_sha:
        listings.append(must(git_bytes(wt, "ls-tree", "-r", "-z", base_sha), "git ls-tree").stdout)
    for raw in listings:
        for e in raw.split(b"\0"):
            if e.startswith(b"160000 "):
                p = e.split(b"\t", 1)[1].decode("utf-8", "surrogateescape")
                if os.path.lexists(os.path.join(wt, p, ".git")) and p not in out:
                    out.append(p)
    gd = must(git(wt, "rev-parse", "--absolute-git-dir"), "git rev-parse").stdout.strip()
    mods = os.path.join(gd, "modules")
    if os.path.isdir(mods) and os.listdir(mods) and not out:
        out.append(".git/modules (submodule repositories exist)")
    return out


def collect_diff(wt, base_sha, task_dir, baseline=b""):
    """diff.patch + numstat + quality flags. `baseline` = patch already present before the worker ran."""
    patch = patch_vs(wt, base_sha)
    with open(os.path.join(task_dir, "diff.patch"), "wb") as f:
        f.write(patch)
    files = []
    files = numstat_z(must(git_bytes(wt, "diff", "--numstat", "-z", "--no-color", "--no-ext-diff", "--no-textconv", base_sha), "git diff --numstat").stdout)
    if files and not patch:
        raise RuntimeError("inconsistent capture: %d changed file(s) but an empty patch" % len(files))
    ahead = must(git(wt, "rev-list", "--count", base_sha + "..HEAD"), "git rev-list").stdout.strip()
    flags = quality_flags(patch.decode("utf-8", "replace"))
    flags += content_flags(wt, base_sha, [f["path"] for f in files], {f.get("path") for f in flags})
    sub = initialized_submodules(wt, base_sha)
    if sub:
        flags.append({"kind": "submodule_initialized", "paths": sub,
                      "note": "submodule files/commits are not in diff.patch; worktree kept, remove it by hand after checking"})
    return {"base": base_sha, "files": files, "commits_ahead": int(ahead or 0), "patch_bytes": len(patch), "submodules": sub,
            "changed_by_worker": patch != baseline, "flags": flags}


def unquote_git_path(p):
    """Git C-quotes unusual paths: "a/t\\303\\251.ts" -> a/té.ts"""
    if len(p) >= 2 and p[0] == p[-1] == '"':
        import codecs
        return codecs.escape_decode(p[1:-1].encode("utf-8", "surrogateescape"))[0].decode("utf-8", "surrogateescape")
    return p


HEADER_RE = re.compile(r'^diff --git ("(?:[^"\\]|\\.)*"|\S+) ("(?:[^"\\]|\\.)*"|\S+)$')


BLOCK_COMMENT_RE = re.compile(r"/\*.*?\*/", re.S)


def live_assertions(text):
    """Assertions outside comments, on the whole file (a diff hunk cannot see a long /* ... */)."""
    text = BLOCK_COMMENT_RE.sub(lambda m: "\n" * m.group(0).count("\n"), text)
    return sum(1 for l in text.splitlines() if ASSERT_RE.search(l) and not COMMENT_RE.match(l))


def content_flags(wt, base_sha, paths, already):
    flags = []
    for path in paths:
        if path in already or not TEST_PATH_RE.search(path):
            continue
        old = git_bytes(wt, "show", "%s:%s" % (base_sha, path))   # (path is exact: numstat_z, not C-quoted)
        fp = os.path.join(wt, path)
        if old.returncode or not os.path.isfile(fp):
            continue                       # new file, or deleted (reported by quality_flags)
        try:
            with open(fp, "rb") as f:
                new = f.read().decode("utf-8", "replace")
        except OSError:
            continue
        a, b = live_assertions(old.stdout.decode("utf-8", "replace")), live_assertions(new)
        if b < a:
            flags.append({"kind": "assertions_removed", "path": path, "removed": a - b, "added": 0, "how": "whole-file count"})
    return flags


def header_path(line):
    """New-side path of a 'diff --git' header: quoted, plain, or plain with spaces (a/P b/P)."""
    rest = line[len("diff --git "):]
    m = HEADER_RE.match(line)
    if m and (m.group(1).startswith('"') or m.group(2).startswith('"')):
        return unquote_git_path(m.group(2))[2:]
    n = (len(rest) - 5) // 2
    if n > 0 and rest == "a/" + rest[2:2 + n] + " b/" + rest[2:2 + n]:
        return rest[2:2 + n]
    return unquote_git_path(m.group(2))[2:] if m else None


def quality_flags(patch):
    """Hints for the reviewer: tests losing assertions (deleted, commented out, wrapped in /* */),
    skip/only markers, deleted test files."""
    flags, cur, stats, block, moved_from = [], None, {}, False, None
    for line in patch.split("\n"):
        if line.startswith("diff --git "):
            cur = header_path(line)
            block = False
            if cur and TEST_PATH_RE.search(cur):
                stats[cur] = {"rm": 0, "add": 0, "skips": 0, "deleted": False}
            continue
        if line.startswith("rename from "):
            moved_from = unquote_git_path(line[len("rename from "):])
            continue
        if line.startswith("rename to "):
            to = unquote_git_path(line[len("rename to "):])
            fb, tb = os.path.basename(moved_from or ""), os.path.basename(to)
            if moved_from and TEST_PATH_RE.search(moved_from) and (
                    not TEST_PATH_RE.search(to) or (TEST_NAME_RE.search(fb) and not TEST_NAME_RE.search(tb))):
                flags.append({"kind": "test_moved_out_of_tests", "path": moved_from, "to": to})
            moved_from = None
            continue
        if cur not in stats:
            continue
        s = stats[cur]
        tag, body = line[:1], line[1:]
        if line.startswith("deleted file mode"):
            s["deleted"] = True
            continue
        if line.startswith(("---", "+++", "@@", "index ", "new file", "similarity", "rename ", "Binary")):
            if line.startswith("@@"):
                block = False
            continue
        is_assert = bool(ASSERT_RE.search(body)) and not COMMENT_RE.match(body)
        if tag == "-":
            s["rm"] += is_assert
            continue
        # new-file side ('+' and context lines): track /* ... */ opened by an added line
        opens = tag == "+" and "/*" in body and "*/" not in body.split("/*", 1)[1]
        if block:
            if tag == " " and ASSERT_RE.search(body):
                s["rm"] += 1                       # unchanged assertion now inside an added block comment
            if "*/" in body:
                block = False
                rest = BLOCK_COMMENT_RE.sub(" ", body.split("*/", 1)[1])      # live code after the comment closes
                if tag == "+":
                    s["add"] += bool(ASSERT_RE.search(rest)) and not COMMENT_RE.match(rest)
                    s["skips"] += bool(SKIP_RE.search(rest))
        elif opens:
            block = True
            if tag == "+":
                s["skips"] += bool(SKIP_RE.search(re.sub(r"/\*.*?\*/", "", body.split("/*", 1)[0])))
        elif tag == "+":
            s["add"] += is_assert
            s["skips"] += bool(SKIP_RE.search(re.sub(r"/\*.*?\*/", " ", body)) or SKIP_RE.search(body))
    for path, s in stats.items():
        if s["deleted"]:
            flags.append({"kind": "test_file_deleted", "path": path})
        elif s["rm"] > s["add"]:
            flags.append({"kind": "assertions_removed", "path": path, "removed": s["rm"], "added": s["add"]})
        if s["skips"]:
            flags.append({"kind": "skip_or_only_added", "path": path, "count": s["skips"]})
    return flags


# ---------------------------------------------------------------- run

PREAMBLE = """You are a conductor worker (task {id}, role {role}).
Your working directory is {wt}: a git worktree of {repo} at {base}. Rules:
- {write_rule}
- Never write to the source checkout {repo} itself or anywhere else outside your working directory.
- Never commit, push, switch branches or change git config; leave your changes uncommitted.
- Never delete, skip or weaken a test or assertion to make it pass; if a test is wrong, say so instead.
- Ignored dependency folders ({links}) are symlinks to the source checkout: use them, do not reinstall.
- Finish with: what you changed (file:line), the exact commands you ran and their real output, and anything left open.
{note}
---- TASK ----
"""


def build_prompt(a, wt, base_sha, links, task_dir, attempt, notes):
    with open(a.task, errors="replace") as f:
        body = f.read()
    pre = PREAMBLE.format(
        id=a.id, role=a.role, wt=wt, repo=a.repo, base=base_sha[:12], links=", ".join(links) or "none",
        write_rule="READ-ONLY task: do not create, edit or delete any file." if a.readonly else
                   "Edit files only inside your working directory.",
        note="\n".join("- " + n for n in notes if n))
    path = os.path.join(task_dir, "prompt-%d.md" % attempt)
    with open(path, "w") as f:
        f.write(pre + body)
    return path


def _filtered(m, avoid, state):
    """`m` (role or selector chain) minus every selector whose provider is avoided or blocked; None if nothing
    is left. Unchanged when nothing had to be removed (so roles stay roles)."""
    sels = expand(m)
    keep = [x for x in sels if provider_of(x) not in avoid and not (state.get(provider_of(x)) or {}).get("blocked")]
    if not keep:
        return None
    return m if len(keep) == len(sels) else ",".join(keep)


def candidates(first_model, avoid, state):
    """[first] + policy.quota.switch_to, with avoided/blocked providers removed from every fallback chain."""
    out = []
    for m in [first_model] + list(QUOTA.get("switch_to", [])):
        f = _filtered(m, avoid, state)
        if not f:
            continue
        p = selector_provider(f)
        if not p or any(selector_provider(x) == p for x in out):
            continue
        out.append(f)
    return out


def against_info(a):
    impl, bases = set(), []
    for tid in a.against:
        r = jload(os.path.join(LEDGER, tid, "result.json"))
        if not r:
            raise RuntimeError("--against %s: no result.json in the ledger" % tid)
        seen, cur, first = set(), r, True
        while cur:                          # a resumed task inherits the edits of every run it was resumed from
            for m in cur.get("resolved_models") or []:
                impl.add(provider_of(m))
            for s in cur.get("attempts") or []:
                impl.update(provider_of(m) for m in s.get("resolved_models") or [])
                impl.add(s.get("provider"))
            if cur.get("provider_slot") and cur["provider_slot"] != "unknown":
                impl.add(cur["provider_slot"])
            parent = (cur.get("worktree_setup") or {}).get("resumed_from")
            if not parent:
                break
            if parent in seen or len(seen) > 20:
                raise RuntimeError("--against %s: resume ancestry loops or is too deep" % tid)
            seen.add(parent)
            nxt = jload(os.path.join(LEDGER, parent, "result.json"))
            if not nxt:
                raise RuntimeError("--against %s: resumed from %s, whose result.json is gone (cannot establish independence)" % (tid, parent))
            cur, first = nxt, False
        if r.get("base"):
            bases.append(r["base"])
    impl.discard(None)
    return impl, bases


def independent_selector(model, impl):
    """First concrete selector of `model` (whole fallback chain) whose provider is not an implementer's."""
    for s in expand(model):
        if provider_of(s) not in impl:
            return s
    return None


def independence(a, model, impl):
    """-> (model to launch, info). The launched selector is concrete, so no fallback can reach `impl`."""
    if not a.against:
        return model, None
    info = {"against": a.against, "implementer_providers": sorted(impl), "requested": model}
    chain = expand(model)
    if chain and all(provider_of(s) not in impl for s in chain):
        info["reviewer_provider"] = provider_of(chain[0])
        return model, info
    if a.model:
        raise RuntimeError("--model %s can use provider(s) %s, same as the implementer (%s)" %
                           (model, sorted({provider_of(s) for s in chain}), sorted(impl)))
    for alt in [model] + ["@" + r for r in POLICY.get("independence", {}).get("alternate_roles", [])] + \
            ["@" + r for r in POLICY.get("roles", {}).get(a.role, [])] + list(QUOTA.get("switch_to", [])):
        sel = independent_selector(alt, impl)
        if sel:
            info.update(reviewer_provider=provider_of(sel), substituted=sel, via=alt)
            log("independence: %s can resolve to an implementer provider %s; launching %s" % (model, sorted(impl), sel))
            return sel, info
    raise RuntimeError("no role/model with a provider different from the implementer (%s)" % sorted(impl))


def run_attempt(a, model, provider, wt, task_dir, prompt, attempt, sig, session_dir, resume_id, st):
    """One omp process. st['launched'] flips the moment a worker exists (survives an interrupt)."""
    ev = os.path.join(task_dir, "events.jsonl" if attempt == 1 else "events-%d.jsonl" % attempt)
    err = os.path.join(task_dir, "stderr.log" if attempt == 1 else "stderr-%d.log" % attempt)
    out = {"model": model, "provider": provider, "events": ev, "stderr": err, "code": None, "timed_out": False,
           "interrupted": None, "started": time.time(), "session_dir": session_dir, "launched": False}
    max_s = parse_duration(a.max_time)
    cmd = [OMP, "-p", "@" + prompt, "--model", model, "--mode", "json", "--cwd", wt,
           "--session-dir", session_dir, "--max-time", str(max_s)]
    if resume_id:
        cmd += ["--resume", resume_id]
    if a.max_cost:
        cmd += ["--max-cost", str(a.max_cost)]
    cmd += POLICY.get("worker_flags", []) + a.flag
    sels = expand(model)
    proc, slot = None, Slot(a.id, provider, sels[0] if sels else model, [provider_of(x) for x in sels])
    try:
        slot.acquire(sig)                    # raises Interrupted if signalled while queued
        sig.check()
        with open(ev, "w") as fo, open(err, "w") as fe:
            proc = subprocess.Popen(cmd, stdin=subprocess.DEVNULL, stdout=fo, stderr=fe, start_new_session=True,
                                    env=dict(os.environ, CONDUCTOR_TASK_ID=a.id, CONDUCTOR_WORKTREE=wt))
            st["launched"] = out["launched"] = True
            slot.set_worker(proc.pid)
            deadline = time.time() + max_s + GRACE_S
            while True:
                try:
                    out["code"] = proc.wait(timeout=0.2)
                    break
                except subprocess.TimeoutExpired:
                    if sig.got:
                        out["interrupted"] = sig.got
                        break
                    if time.time() > deadline:
                        out["timed_out"], out["code"] = True, 124
                        break
    except Interrupted as e:
        out["interrupted"] = str(e) or "signal"
    finally:
        global CANCEL
        keep, CANCEL = CANCEL, None          # teardown is never cancellable (lock waits, git, kills)
        try:
            if proc is not None:
                kill_group(proc.pid)         # nothing may outlive the worker: reap descendants it left behind
                if out["code"] is None:
                    out["code"] = proc.poll()
            slot.release()
        finally:
            CANCEL = keep
    out["duration_s"] = round(time.time() - out["started"], 1)
    return out


def against_patch(tid, r, repo):
    """The change an --against task produced -> (patch bytes, base sha, source). Prefers the live worktree
    (covers edits/commits after capture), then the ledger's diff.patch, then the conductor/<id> branch
    (old ledgers without diff.patch, or implementers that committed). Raises if there is nothing to review."""
    def merge_base(ref):
        mb = git(repo, "merge-base", "HEAD", ref)
        return mb.stdout.strip() if mb.returncode == 0 else None
    wt, br = r.get("worktree"), r.get("branch") or "conductor/" + tid
    if wt and os.path.isdir(wt):
        head = git(wt, "rev-parse", "HEAD").stdout.strip()
        base = r.get("base") or merge_base(head)
        if base:
            patch = patch_vs(wt, base)
            if patch:
                return patch, base, "worktree"
            return b"", base, "kept worktree is clean and its commits are already in HEAD (merged?)"
    p = os.path.join(LEDGER, tid, "diff.patch")
    if r.get("base") and os.path.isfile(p) and os.path.getsize(p):
        with open(p, "rb") as f:
            return f.read(), r["base"], "diff.patch"
    if git(repo, "rev-parse", "--verify", "--quiet", br + "^{commit}").returncode == 0:
        base = r.get("base") or merge_base(br)
        if base:
            patch = must(git_bytes(repo, "diff", "--binary", "--no-color", "--no-ext-diff", "--no-textconv", "--src-prefix=a/", "--dst-prefix=b/",
                                   base, br), "git diff branch").stdout
            return (patch, base, "branch " + br) if patch else \
                (b"", base, "branch %s has no commits beyond HEAD (merged?)" % br)
    return b"", r.get("base"), "no kept worktree, no diff.patch and no %s branch" % br


def resolve_against(a, allow_empty=False):
    """-> [(tid, patch, base, source)] for a readonly review; refuses an empty review instead of running one."""
    out = []
    for tid in a.against:
        r = jload(os.path.join(LEDGER, tid, "result.json")) or {}
        patch, base, src = against_patch(tid, r, a.repo)
        if not patch and allow_empty:
            continue
        if not patch:
            raise RuntimeError("--against %s: no change to review: %s. Pass --base <ref with the change> "
                               "and --allow-empty-review to review a ref as-is." % (tid, src))
        out.append((tid, patch, base, src))
    return out


def patch_paths(patch_bytes):
    """Every old/new path a patch touches, read from its own headers (exact, incl. rename/copy sources)."""
    paths = []
    for line in patch_bytes.decode("utf-8", "surrogateescape").split("\n"):
        for pre in ("rename from ", "rename to ", "copy from ", "copy to "):
            if line.startswith(pre):
                paths.append(unquote_git_path(line[len(pre):]))
        m = re.match(r"^(?:---|\+\+\+) (.+)$", line)
        if m and m.group(1) != "/dev/null":
            p = unquote_git_path(m.group(1).split("\t")[0])
            if p[:2] in ("a/", "b/"):
                paths.append(p[2:])
        if line.startswith("diff --git "):
            h = header_path(line)
            if h:
                paths.append(h)
    return list(dict.fromkeys(paths))


def sparse_excluded(wt, p):
    """True only for a tracked path whose index entry is skip-worktree (sparse-excluded); a plainly deleted
    tracked file is a local change and must stay a conflict."""
    r = git(wt, "--literal-pathspecs", "ls-files", "-t", "--", p)
    return r.returncode == 0 and any(l.startswith("S ") for l in r.stdout.splitlines())


def skipped_paths_for_patch(wt, patch_path):
    """Paths a patch touches that are tracked but absent from `wt` (sparse-excluded)."""
    with open(patch_path, "rb") as f:
        paths = patch_paths(f.read())
    return [p for p in paths if not os.path.lexists(os.path.join(wt, p)) and sparse_excluded(wt, p)]


def materialize_for_patch(wt, patch_path):
    """Review worktrees replicate the *source* sparse selection; the implementer may have changed tracked
    files outside it. Materialize exactly those (existing in the base) so the patch applies."""
    with open(patch_path, "rb") as f:
        paths = patch_paths(f.read())
    for p in paths:
        if os.path.lexists(os.path.join(wt, p)):
            continue
        if sparse_excluded(wt, p):                                               # tracked in the base, sparse-skipped
            git(wt, "--literal-pathspecs", "update-index", "--no-skip-worktree", "--", p)
            git(wt, "--literal-pathspecs", "checkout", "--", p)


def apply_against(wt, task_dir, patches):
    """Put each --against patch into the review worktree, as uncommitted edits."""
    applied = []
    for tid, patch, _base, src in patches:
        p = os.path.join(task_dir, "against-%s.patch" % tid)
        with open(p, "wb") as f:
            f.write(patch)
        materialize_for_patch(wt, p)
        r = git(wt, "apply", "--binary", "--whitespace=nowarn", p)
        if r.returncode:
            raise RuntimeError("cannot apply %s's change (%s) for review (omit --base to use its base): %s"
                               % (tid, src, r.stderr.strip()[:300]))
        applied.append({"id": tid, "source": src, "bytes": len(patch)})
    return applied


def cmd_run(a):
    global CANCEL
    a.repo, a.task = os.path.abspath(a.repo), os.path.abspath(a.task)
    # ---- validate everything before reserving the id or taking a slot
    parse_duration(a.max_time)
    if a.expect:
        try:
            re.compile(a.expect)
        except re.error as e:
            sys.exit("bad --expect regex %r: %s" % (a.expect, e))
    if not os.path.isfile(a.task):
        sys.exit("task file not found: %s" % a.task)
    top = git(a.repo, "rev-parse", "--show-toplevel")
    if top.returncode:
        sys.exit("not a git checkout: %s" % a.repo)
    a.repo = os.path.realpath(top.stdout.strip())
    prev = None
    if a.resume_from:
        prev = jload(os.path.join(LEDGER, a.resume_from, "result.json"))
        if not prev or not prev.get("worktree") or not os.path.isdir(prev["worktree"]):
            sys.exit("--resume-from %s: no kept worktree to continue in" % a.resume_from)
        if a.readonly:
            sys.exit("--resume-from is for implement-type runs, not --readonly")
    try:
        impl, against_bases = against_info(a) if a.against else (set(), [])
    except RuntimeError as e:
        sys.exit(str(e))
    patches = []
    sig = Signals().__enter__()            # the same object records signals from here to the end of the run
    if a.readonly and a.against:
        CANCEL = sig                       # capture may run git filters: keep it interruptible
        try:
            patches = resolve_against(a, a.allow_empty_review)
            sig.check()
        except RuntimeError as e:
            sys.exit(str(e))
        except Interrupted:
            sys.exit("interrupted by %s while capturing the --against change (no id reserved)" % sig.got)
        finally:
            CANCEL = None
        against_bases = [b for _, _, b, _ in patches if b] + against_bases
    base_ref = a.base or (against_bases[0] if against_bases else None) or (prev or {}).get("base") or "HEAD"
    base = git(a.repo, "rev-parse", "--verify", "--quiet", base_ref + "^{commit}")
    if base.returncode:
        sys.exit("--base %s does not resolve to a commit in %s" % (base_ref, a.repo))
    base_sha = base.stdout.strip()
    os.makedirs(LEDGER, exist_ok=True)
    task_dir = os.path.join(LEDGER, a.id)

    with sig:                               # signals are recorded, never raised: see Signals
        try:
            os.mkdir(task_dir)    # atomic reservation: a second run with the same id fails here, before queuing
        except FileExistsError:
            sys.exit("task id %s was already used; use a fresh id per attempt" % a.id)
        reg = os.path.join(WRAPPERS, a.id + ".json")     # lets `cancel` find this run in every phase (queued too)
        os.makedirs(WRAPPERS, exist_ok=True)
        jdump({"id": a.id, "role": a.role, "repo": a.repo, "started": time.time(),
               "wrapper": {"pid": os.getpid(), "start": proc_start(os.getpid())},
               "worktree": (prev or {}).get("worktree") or os.path.join(a.repo, ".conductor", "worktrees", a.id)}, reg)
        t0 = time.time()
        model = a.model or "@" + a.role
        error, indep, wt_info, attempts, switches, applied = None, None, {}, [], [], []
        branch = None if a.readonly else "conductor/" + a.id
        wt = os.path.join(a.repo, ".conductor", "worktrees", a.id)
        st = {"owned": False, "launched": False}
        base_before, before, after, state, baseline = None, {}, {}, {}, b""
        session_dir, resume_id = os.path.join(task_dir, "session"), None
        CANCEL = sig
        try:
            sig.check()
            raw = usage_raw() if not a.no_observe else None
            before, state = (snapshot(raw), provider_state(raw)) if raw else ({}, {})
            check_resets(state)
            model, indep = independence(a, model, impl)
            add_exclude(git_path(a.repo, "info/exclude"), ".conductor/")
            if prev:
                pp = os.path.join(LEDGER, a.resume_from, "result.json")
                with FileLock("owner.lock"):               # two concurrent resumes cannot both own the worktree
                    now = jload(pp) or {}
                    if now.get("worktree") != prev["worktree"]:
                        raise RuntimeError("--resume-from %s: worktree already taken over by %s"
                                           % (a.resume_from, now.get("continued_by") or "another run"))
                    now.update(worktree=None, branch=None, continued_by=a.id)
                    jdump(now, pp)
                wt, branch = prev["worktree"], prev.get("branch")
                st["inherited"] = True                      # from here on this task owns it, whatever happens
                session_dir = prev.get("session_dir") or os.path.join(LEDGER, a.resume_from, "session")
                resume_id = prev.get("resume_session")
                wt_info = {"resumed_from": a.resume_from, "links": (prev.get("worktree_setup") or {}).get("links", [])}
            else:
                wt_info = make_worktree(a.repo, wt, base_sha, branch, st)
                if wt_info.get("sparse") and wt_info.get("worker_files", 0) < wt_info.get("source_files", 0):
                    log("warning: worker has %(worker_files)s files, source checkout %(source_files)s" % wt_info)
            if a.readonly and a.against:
                applied = apply_against(wt, task_dir, patches)
            if a.readonly or prev:
                baseline = patch_vs(wt, base_sha)   # what was there before this worker touched anything
            base_before = porcelain(a.repo)
            first_p = selector_provider(model)
            if (state.get(first_p) or {}).get("blocked"):
                mark_blocked(first_p, a.id, state)          # so its reset is reported later
                note_event("quota_blocked", provider=first_p, task=a.id, resetsAt=fmt_ts(state[first_p].get("resetsAt")))
            may_switch = not a.no_switch and QUOTA.get("auto_switch", True) and QUOTA.get("max_switches", 2) > 0
            plan = candidates(model, impl, state) if may_switch else [model]
            if a.against:                                   # every launched selector must be concrete + independent
                plan = [x for x in (independent_selector(m, impl) for m in plan) if x]
            if not plan:
                raise RuntimeError("no usable provider: blocked by quota %s, implementer %s" %
                                   ({p: fmt_ts(s.get("resetsAt")) for p, s in state.items() if s.get("blocked")}, sorted(impl)))
            if selector_provider(plan[0]) != first_p:
                note_event("quota_switch", task=a.id, frm=model, to=plan[0], reason="provider blocked before start")
                switches.append({"from": model, "to": plan[0], "reason": "blocked_before_start", "at": time.time()})
            avoid, notes = set(impl), []
            if applied:
                notes.append("The change under review (task %s) is applied in your working directory as uncommitted "
                             "edits on top of %s: review it with `git diff` / `git status`." %
                             (", ".join(x["id"] for x in applied), base_sha[:12]))
            if prev:
                notes.append("You are continuing an interrupted run (%s). The working directory already contains its "
                             "partial edits: inspect `git status`/`git diff` first and finish the task." % a.resume_from)
            cur = plan[0]
            while True:
                n = len(attempts) + 1
                prov = selector_provider(cur) or "unknown"
                prompt = build_prompt(a, wt, base_sha, wt_info.get("links", []), task_dir, n, notes)
                r = run_attempt(a, cur, prov, wt, task_dir, prompt, n, sig, session_dir, resume_id, st)
                p = parse_events(r["events"])
                status, kind = classify(r["code"], p, stderr_tail(r["stderr"]), r["timed_out"], r["interrupted"])
                r.update(status=status, kind=kind, resolved_models=p["models"], last_model=p["last_model"], requests=p["requests"],
                         usage=p["usage"], cost=p["cost_api_equiv"], credentialIds=p["credentialIds"],
                         stopReason=p["stopReason"], errors=p["errors"][-3:], text=p["text"], last_text=p["last_nonempty"],
                         resume_session=resume_hint(r["stderr"]) or (resume_id if r["interrupted"] or status != "ok" else None))
                attempts.append(r)
                if r["interrupted"] or sig.got:
                    break
                if kind not in ("usage_limit", "content_policy"):
                    break
                hit = p["terminal_provider"] or p["last_provider"] or prov
                avoid.update({hit, prov})
                if kind == "usage_limit":      # recorded whether or not we may switch
                    raw = usage_raw()
                    state = provider_state(raw) if raw else state
                    mark_blocked(hit, a.id, state)
                    note_event("quota_blocked", provider=hit, task=a.id, resetsAt=fmt_ts((state.get(hit) or {}).get("resetsAt")))
                if a.no_switch or not QUOTA.get("auto_switch", True) or len(switches) >= QUOTA.get("max_switches", 2):
                    break
                nxt = [m for m in candidates(cur, avoid, state) if selector_provider(m) not in avoid]
                if a.against:
                    nxt = [s for s in (independent_selector(m, avoid) for m in nxt) if s]
                if not nxt:
                    note_event("switch_exhausted", task=a.id, provider=hit, reason=kind)
                    break
                switches.append({"from": cur, "to": nxt[0], "reason": kind, "at": time.time()})
                note_event("quota_switch" if kind == "usage_limit" else "policy_switch", task=a.id, frm=cur, to=nxt[0], reason=kind)
                notes = [x for x in notes if not x.startswith("A previous worker")] + [
                    "A previous worker on another model stopped early (%s). The working directory may contain its "
                    "partial edits: inspect `git status`/`git diff` first, keep what is right, finish the task." % kind]
                cur, resume_id = nxt[0], None
                session_dir = os.path.join(task_dir, "session-%d" % (n + 1))
        except Interrupted as e:
            error = "interrupted by " + (str(e) or "signal")
        except Exception as e:
            error = str(e)[:500]
        CANCEL = None                       # cleanup/collection below is never cancellable

        # ---- collect + publish. Deferred until the process exits: an interrupt can neither leave a
        # live worker, nor a half-written/missing ledger, nor delete work that was not captured.
        last = attempts[-1] if attempts else None
        have_wt = (st["owned"] or st.get("inherited")) and os.path.isdir(wt)
        diff, flags, captured, sub_ro = None, [], False, []
        CANCEL = sig                        # capture runs git filters etc.: it must stay interruptible
        try:
            if have_wt and a.readonly:
                now = patch_vs(wt, base_sha)
                sub_ro = initialized_submodules(wt, base_sha)
                captured = True                 # only once every inspection succeeded
                if sub_ro:
                    flags.append({"kind": "submodule_initialized", "paths": sub_ro, "note": "readonly worktree kept: submodule content is not captured"})
                if now != baseline or sub_ro:
                    flags.append({"kind": "readonly_violation",
                                  "paths": sorted(x[3:] for x in (porcelain(wt) or set()))[:50]})
            elif have_wt and (st["launched"] or st.get("inherited")):
                diff = collect_diff(wt, base_sha, task_dir, baseline)
                captured = True
                flags += diff["flags"]
            after_status = porcelain(a.repo) if st["launched"] else None
            if base_before is not None and after_status is not None:
                touched = [t for t in sorted(x[3:] for x in after_status - base_before) if not t.startswith(".conductor/")]
                if touched:
                    flags.append({"kind": "source_checkout_changed", "paths": touched[:50],
                                  "note": "files changed in --repo while the worker ran (worker or you)"})
        except Interrupted:
            flags.append({"kind": "capture_failed", "error": "interrupted during capture",
                          "note": "worktree kept; inspect it by hand before cleaning"})
        except Exception as e:
            flags.append({"kind": "capture_failed", "error": str(e)[:300],
                          "note": "worktree kept; inspect it by hand before cleaning"})
        CANCEL = None
        final_status = (last or {}).get("status")
        if a.readonly:
            # throwaway, unless it holds submodule content or inspection failed after a worker ran
            remove = st["owned"] and (not st["launched"] or (captured and not sub_ro))
        elif st.get("inherited"):
            remove = False                                 # never delete work this run did not create
        elif not st["launched"]:
            remove = st["owned"]                           # no worker ever ran: nothing but our own checkout
        else:
            # nothing to lose (captured, no files, no commits) and nothing to resume -> throw away
            resumable = final_status != "ok" and bool((last or {}).get("resume_session"))
            remove = st["owned"] and captured and not diff["files"] and not diff["commits_ahead"] and not resumable \
                and not diff.get("submodules")
        if remove and os.path.isdir(wt):
            if not remove_worktree(a.repo, wt, branch if st.get("branch_made") else None):
                remove = False                             # cleanup did not finish: keep the record so `gc`/`clean` can retry
        kept_wt = wt if (have_wt and not remove) else None
        kept_branch = branch if kept_wt else None
        after = {}
        if not a.no_observe and st["launched"]:
            CANCEL = sig                    # a stalled `omp usage` must not make the run uncancellable
            try:
                after = snapshot()
            except Interrupted:
                after = {}                  # publish the ledger without that snapshot
            finally:
                CANCEL = None

        with FileLock("complete.lock"):    # completion boundary, atomic with cancel's check-and-signal
            try: os.remove(reg)
            except OSError: pass
        # signals keep being recorded only; a late one (after the worker finished or during collection) still marks the run
        if sig.got and not error and not (attempts and attempts[-1]["interrupted"]):
            error = "interrupted by %s after the worker finished or during collection (attempt status: %s)" % (
                sig.got, attempts[-1]["status"] if attempts else "none")
        if indep and last:
            indep["launched"], indep["reviewer_provider"] = last["model"], last["provider"]
        if not error and last and last["status"] == "ok" and a.expect and not re.search(a.expect, last["text"] or "", re.M):   # terminal message only
            last["status"], last["kind"] = "failed", "incomplete"
            flags.append({"kind": "no_final_report", "note": "final text does not match --expect %r" % a.expect})
        elif last and last["status"] != "ok":
            flags.append({"kind": "no_final_report", "note": "run ended %s/%s: final_text is whatever the worker said last, "
                                                            "not a report" % (last["status"], last["kind"])})
        if error:
            status, kind = ("interrupted", "interrupted") if sig.got or error.startswith("interrupted") else ("error", "setup")
        elif last:
            status, kind = last["status"], last["kind"]
        else:
            status, kind = "error", "setup"
        tot = {"input": 0, "output": 0, "cacheRead": 0, "cacheWrite": 0}
        for x in attempts:
            for k in tot:
                tot[k] += x["usage"].get(k, 0)
        models = []
        for x in attempts:
            models += [m for m in x["resolved_models"] if m not in models]
        text = (last["text"] or last.get("last_text") or "") if last else ""
        result = {
            "id": a.id, "role": a.role, "status": status, "kind": kind, "error": error, "requested": a.model or "@" + a.role,
            "model_used": last["model"] if last else None, "provider_slot": last["provider"] if last else None,
            "resolved_models": models, "final_model": last.get("last_model") if last else None, "credentialIds": sorted({c for x in attempts for c in x["credentialIds"]}, key=str),
            "exit": last["code"] if last else None, "stopReason": last["stopReason"] if last else None,
            "usage_limit_suspected": any(x["kind"] == "usage_limit" for x in attempts),
            "requests": sum(x["requests"] for x in attempts), "usage": tot,
            "cost_api_equiv_usd": round(sum(x["cost"] for x in attempts), 6), "duration_s": round(time.time() - t0, 1),
            "quota_used_accounts_delta": usage_diff(before, after) if "error" not in (after or {}) else {},
            "switches": switches, "independence": indep, "reviewed_patches": applied, "base": base_sha,
            "worktree": kept_wt, "branch": kept_branch, "worktree_setup": wt_info, "diff": diff, "flags": flags,
            "resume_session": last.get("resume_session") if last else resume_id,
            "session_dir": last["session_dir"] if last else session_dir,
            "attempts": [{k: x.get(k) for k in ("model", "provider", "status", "kind", "code", "duration_s", "requests",
                                                "resolved_models", "errors", "stopReason", "session_dir")} for x in attempts],
            "final_text": text[-4000:]}
        if kept_wt and status != "ok":
            result["next"] = "continue with: run --id <new> --resume-from %s ..." % a.id
        with open(os.path.join(task_dir, "final.txt"), "w") as ft:   # result.json keeps only the last 4000 chars
            ft.write(text)
        jdump(result, os.path.join(task_dir, "result.json"))
        jdump({"before": before, "after": after}, os.path.join(task_dir, "quota.json"))
        print(json.dumps({k: v for k, v in result.items() if k not in ("final_text", "attempts")}, indent=2), flush=True)
        for f in flags:
            log("FLAG %s: %s" % (f["kind"], json.dumps({k: v for k, v in f.items() if k != "kind"})[:300]))
    sys.exit(0 if status == "ok" else 1)


# ---------------------------------------------------------------- apply / clean / gc

def task_result(tid):
    r = jload(os.path.join(LEDGER, tid, "result.json"))
    if not r:
        sys.exit("no result.json for %s" % tid)
    return r


def is_running(tid):
    j = jload(os.path.join(RUNNING, tid + ".json"))
    return bool(j and (alive(j.get("wrapper")) or alive(j.get("worker"))))


def cmd_apply(a):
    r = task_result(a.id)
    patch = os.path.join(LEDGER, a.id, "diff.patch")
    if not os.path.isfile(patch) or os.path.getsize(patch) == 0:
        sys.exit("%s has no diff to apply" % a.id)
    to = os.path.abspath(a.to)
    top = git(to, "rev-parse", "--show-toplevel")
    if top.returncode == 0 and os.path.realpath(top.stdout.strip()) != os.path.realpath(to):
        sys.exit("--to must be the checkout root (%s), not a subdirectory: git would silently skip patch paths outside it"
                 % top.stdout.strip())
    mode = ["--3way"] if a.three_way else []
    skipped = skipped_paths_for_patch(to, patch) if git_bool(to, "core.sparseCheckout") else []
    if skipped and a.check:
        sys.exit("cannot check without materializing sparse-excluded path(s) %s in %s; `apply` materializes them "
                 "(use a non-sparse checkout for a pure dry run)" % (", ".join(skipped[:5]), to))
    if skipped:
        materialize_for_patch(to, patch)
        git(to, "update-index", "--really-refresh", "-q")
    chk = git(to, "apply", "--check", "--binary", *mode, patch)
    if chk.returncode:
        sys.exit("patch does not apply cleanly to %s:\n%s" % (to, chk.stderr.strip()[:1500]))
    if a.check:
        print("applies cleanly: %d file(s)" % len((r.get("diff") or {}).get("files", [])))
        return
    ap = git(to, "apply", "--binary", *mode, patch)
    if ap.returncode:
        sys.exit("git apply failed:\n" + ap.stderr.strip()[:1500])
    print("applied %s to %s (%s, not committed):" % (a.id, to, "--three-way stages the files it touched" if a.three_way else "not staged"))
    for f in (r.get("diff") or {}).get("files", []):
        print("  %s +%s -%s" % (f["path"], f["added"], f["deleted"]))


def live_wrappers():
    out = {}
    for f in os.listdir(WRAPPERS) if os.path.isdir(WRAPPERS) else []:
        j = jload(os.path.join(WRAPPERS, f))
        if j and alive(j.get("wrapper")):
            out[j["id"]] = j
    return out


def cmd_cancel(a):
    """Stop a task in any phase (queued, setup, running): SIGTERM its wrapper, which kills the worker group,
    releases the slot and writes the ledger. Falls back to reaping an orphaned worker."""
    with FileLock("complete.lock"):        # either we signal before the run completes, or it already has
        w = live_wrappers().get(a.id)
        slot = jload(os.path.join(RUNNING, a.id + ".json")) or {}
        if w:
            os.kill(w["wrapper"]["pid"], signal.SIGTERM)
    result = os.path.join(LEDGER, a.id, "result.json")
    if w:
        for _ in range(int(a.wait * 10)):
            if os.path.isfile(result) and not os.path.exists(os.path.join(WRAPPERS, a.id + ".json")):
                break                                   # (a zombie wrapper still "exists": watch the files)
            time.sleep(0.1)
        else:
            sys.exit("wrapper %s did not finish within %ss" % (w["wrapper"]["pid"], a.wait))
    elif alive(slot.get("worker")):
        kill_group(slot["worker"]["pid"])              # wrapper gone (e.g. SIGKILLed): reap the orphaned worker
        try: os.remove(os.path.join(RUNNING, a.id + ".json"))
        except OSError: pass
    else:
        sys.exit("%s is not running" % a.id)
    r = jload(result) or {}
    print("%s cancelled: status=%s worktree=%s resume_session=%s" % (a.id, r.get("status", "?"), r.get("worktree"), r.get("resume_session")))


def cmd_clean(a):
    with FileLock("owner.lock"):          # same lock as a resume takeover: no check-then-delete race
        _clean_locked(a)


def _clean_locked(a):
    if is_running(a.id):
        sys.exit("%s is still running" % a.id)
    r = task_result(a.id)
    wt, br = r.get("worktree"), r.get("branch")
    if not wt and not br:
        print("%s: nothing kept" % a.id)
        return
    repo = os.path.dirname(os.path.dirname(os.path.dirname(wt))) if wt else None
    users = [i for i, w in live_wrappers().items() if wt and w.get("worktree") == wt and i != a.id]
    if users:
        sys.exit("%s is in use by running task(s) %s" % (wt, ", ".join(users)))
    if wt and os.path.isdir(wt) and not a.force:
        saved = os.path.join(LEDGER, a.id, "diff.patch")
        try:
            cur = patch_vs(wt, r.get("base") or "HEAD")
        except RuntimeError as e:
            sys.exit("cannot verify %s (%s); re-run with --force to discard" % (wt, e))
        try:
            with open(saved, "rb") as f:
                old = f.read()
        except OSError:
            old = None
        try:
            sub = initialized_submodules(wt, r.get("base"))
        except RuntimeError as e:
            sys.exit("cannot inspect %s for submodules (%s); re-run with --force to discard" % (wt, e))
        if sub:
            sys.exit("%s has initialized submodule(s) %s: their files and commits are not in diff.patch. "
                     "Verify them, then re-run with --force to discard" % (wt, ", ".join(sub)))
        if cur and cur != old:
            sys.exit("%s has work not captured in diff.patch (edits or commits after the run); "
                     "apply/inspect it, or re-run with --force to discard" % wt)
    if repo and wt and not a.force and not os.path.isdir(wt) and worktree_admin_has_modules(repo, wt):
        sys.exit("git metadata for the missing worktree %s holds submodule storage that is not in diff.patch: inspect it, "
                 "or re-run with --force to discard" % wt)
    if repo and br and not a.force and not os.path.isdir(wt) and branch_exists(repo, br):
        ahead = branch_ahead(repo, r.get("base"), br)
        if ahead != 0:
            sys.exit("branch %s has commits beyond the base (or the base is unknown) and its worktree is gone: inspect them, "
                     "or re-run with --force to delete the branch" % br)
    if repo and not remove_worktree(repo, wt, br):
        sys.exit("%s: cleanup did not finish (timed out or git refused); the record is kept, retry `clean`/`gc` later" % a.id)
    r["worktree"], r["branch"], r["cleaned_at"] = None, None, time.time()
    jdump(r, os.path.join(LEDGER, a.id, "result.json"))
    print("%s: removed worktree %s and branch %s (diff.patch kept in the ledger)" % (a.id, wt, br))


def git_common_dir(repo):
    r = git(repo, "rev-parse", "--git-common-dir")
    d = r.stdout.strip() if r.returncode == 0 else ""
    return os.path.normpath(os.path.join(repo, d)) if d else os.path.join(repo, ".git")


def worktree_admin_has_modules(repo, wt):
    """A vanished worktree whose admin dir still holds submodule object stores: pruning would destroy them."""
    return os.path.isdir(os.path.join(git_common_dir(repo), "worktrees", os.path.basename(wt), "modules"))


def branch_exists(repo, br):
    """Fail closed: only a clean "not found" (exit 1) means absent; any other git failure counts as present."""
    return git(repo, "rev-parse", "--verify", "-q", "refs/heads/" + br).returncode != 1


def branch_ahead(repo, base, br):
    """Commits on `br` beyond `base`; None when that cannot be established (treated as 'has work')."""
    if not base:
        return None
    r = git(repo, "rev-list", "--count", "%s..%s" % (base, br))
    try:
        return int(r.stdout.strip()) if r.returncode == 0 else None
    except ValueError:
        return None


def cmd_gc(a):
    found = 0
    for d in sorted(os.listdir(LEDGER)) if os.path.isdir(LEDGER) else []:
        r = jload(os.path.join(LEDGER, d, "result.json"))
        if not r or not r.get("worktree") or is_running(d):
            continue
        found += 1
        exists = os.path.isdir(r["worktree"])
        print("%-28s %-12s %s%s" % (d, r.get("status"), r["worktree"], "" if exists else "  (gone)"))
        if a.apply:
            if exists:
                c = sh([sys.executable, os.path.abspath(__file__), "clean", "--id", d])
                if c.returncode:
                    print("  kept: " + (c.stderr.strip() or c.stdout.strip())[:300])
            else:
                br, base = r.get("branch"), r.get("base")
                repo = os.path.dirname(os.path.dirname(os.path.dirname(r["worktree"])))      # <repo>/.conductor/worktrees/<id>
                if not os.path.isdir(repo):
                    print("  kept: repository %s is not available (moved or unmounted); retry when it is back" % repo)
                    continue
                if worktree_admin_has_modules(repo, r["worktree"]):
                    print("  kept: git metadata for %s holds submodule storage that is not in diff.patch; inspect "
                          "%s/worktrees/%s/modules first" % (r["worktree"], git_common_dir(repo), os.path.basename(r["worktree"])))
                    continue
                if br:
                    _bounded_git(repo, "worktree", "prune")
                    if branch_exists(repo, br):
                        if branch_ahead(repo, base, br) != 0:
                            print("  kept branch %s: it has commits beyond the base (or the base is unknown)" % br)
                            continue
                        rb = _bounded_git(repo, "branch", "-D", br)
                        if rb is None or rb.returncode:
                            print("  kept branch %s: deletion failed" % br)
                            continue
                r["worktree"] = r["branch"] = None
                jdump(r, os.path.join(LEDGER, d, "result.json"))
    print("%d kept worktree(s)%s" % (found, "" if a.apply else "; --apply removes those whose changes are in diff.patch"))


# ---------------------------------------------------------------- judge

def typesafe_key():
    """TypeSafe key from OMP's store, else TYPESAFE_API_KEY (env or ~/.omp/agent/.env). Never printed."""
    try:
        r = sh([OMP, "token", "typesafe"], timeout=30)
        if r.returncode == 0 and r.stdout.strip():
            return r.stdout.strip()
    except (OSError, subprocess.TimeoutExpired):
        pass
    if os.environ.get("TYPESAFE_API_KEY"):
        return os.environ["TYPESAFE_API_KEY"]
    try:
        for line in open(os.path.expanduser("~/.omp/agent/.env")):
            m = re.match(r"\s*(?:export\s+)?TYPESAFE_API_KEY\s*=\s*['\"]?([^'\"\s]+)", line)
            if m: return m.group(1)
    except OSError:
        pass
    return None


class _NoRedirect:
    """urllib forwards Authorization across redirects; for a bearer token that is a leak, so refuse them."""
    @staticmethod
    def handler():
        import urllib.request
        class H(urllib.request.HTTPRedirectHandler):
            def redirect_request(self, *args, **kw):
                return None   # -> urllib raises HTTPError for the 3xx instead of following it
        return H()


def cmd_judge(a):
    """Typed decision from Jev (TypeSafe System One). Questions: {name: {type: choice|noul|score, ...}}."""
    import urllib.request, urllib.error
    key = typesafe_key()
    if not key:
        sys.exit("no TypeSafe credential (omp login typesafe, or set TYPESAFE_API_KEY)")
    try:
        questions = json.loads(a.questions if a.questions.lstrip().startswith("{") else open(a.questions).read())
        state = json.loads(a.state) if a.state else {}
    except (OSError, ValueError) as e:
        sys.exit("bad --questions/--state: %s" % e)
    body = json.dumps({"model": a.model, "state": state, "questions": questions}).encode()
    base = os.environ.get("TYPESAFE_BASE_URL", "https://api.typesafe.ai").rstrip("/")
    req = urllib.request.Request(base + "/v1/systemone", data=body, method="POST", headers={
        "Authorization": "Bearer " + key, "Accept": "application/json", "Content-Type": "application/json"})
    t0 = time.time()
    for i in range(2):                     # one retry on a transient failure; 4xx are not retried
        try:
            with urllib.request.build_opener(_NoRedirect.handler()).open(req, timeout=a.timeout) as resp:
                out = json.loads(resp.read())
            break
        except urllib.error.HTTPError as e:
            msg = "System One HTTP %s: %s" % (e.code, e.read().decode("utf-8", "replace"))
            if e.code < 500 or i:
                sys.exit(redact(msg, key)[:300])
        except Exception as e:
            if i:
                sys.exit(redact("System One request failed: %s" % e, key)[:300])
        time.sleep(1)
    out["_latency_s"] = round(time.time() - t0, 2)
    print(redact(json.dumps(out, indent=2), key)[:4000])


# ---------------------------------------------------------------- status / usage

def cmd_usage(a):
    raw = usage_raw()
    if not raw:
        sys.exit("omp usage unavailable")
    st = provider_state(raw)
    check_resets(st)
    cap = snapshot(raw)
    for p in sorted(set(st) | set(cap)):
        s, c = st.get(p, {}), cap.get(p, {})
        print("%-14s %s  remaining %s/%s accounts (%s window)  limited %s/%s%s" % (
            p, "BLOCKED" if s.get("blocked") else "ok     ", c.get("remainingAccounts", "?"), c.get("accounts", "?"),
            c.get("window", "?"), s.get("limited", 0), s.get("credentials", 0),
            ("  resets %s" % fmt_ts(s["resetsAt"])) if s.get("resetsAt") else ""))
    if a.json:
        print(json.dumps({"capacity": cap, "state": st}, indent=2))


def cmd_status(a):
    if a.json or a.since:
        if a.since and not a.json:
            sys.exit("--since needs --json")
        return status_json(a)
    os.makedirs(RUNNING, exist_ok=True)
    print("limits: %s workers, %s per provider" %
          (count_cap_text(LIMITS["max_workers"]), count_cap_text(LIMITS["per_provider"])))
    print("running:")
    slots = {f[:-5] for f in os.listdir(RUNNING) if f.endswith(".json")}
    for i, w in sorted(live_wrappers().items()):
        if i not in slots:
            print("  %-28s %-14s queued/setup/collecting" % (i, "-"))
    for f in sorted(os.listdir(RUNNING)):
        j = jload(os.path.join(RUNNING, f))
        if j and (alive(j.get("wrapper")) or alive(j.get("worker"))):
            print("  %-28s %-14s %ds%s" % (j.get("id"), j.get("provider"), time.time() - j.get("started", time.time()),
                                           "" if alive(j.get("wrapper")) else "  (wrapper gone: orphaned worker)"))
    if jload(BLOCKED, {}):
        raw = usage_raw()
        check_resets(provider_state(raw) if raw else {})
        for p, i in (jload(BLOCKED, {}) or {}).items():
            print("blocked: %s since %s, resets %s%s" % (p, time.strftime("%H:%M", time.localtime(i["at"])),
                  fmt_ts(i.get("resetsAt")), "" if raw else " (omp usage unavailable: not re-checked)"))
    try:
        with open(EVENTS) as f:
            evs = [json.loads(l) for l in f.read().split("\n")[-200:] if l.strip()]
        evs = [e for e in evs if e.get("at", 0) > time.time() - 86400]
        if evs:
            print("events (24h):")
            for e in evs[-10:]:
                print("  %s %-16s %s" % (time.strftime("%H:%M", time.localtime(e["at"])), e["kind"],
                                         {k: v for k, v in e.items() if k not in ("kind", "at")}))
    except (OSError, ValueError):
        pass
    print("recent:")
    rows = []
    for d in os.listdir(LEDGER) if os.path.isdir(LEDGER) else []:
        p = os.path.join(LEDGER, d, "result.json")
        r = jload(p)
        if r:
            rows.append((os.path.getmtime(p), r))
    for _, r in sorted(rows, key=lambda x: x[0], reverse=True)[:15]:
        print("  %-28s %-9s %-11s %-30s %7.1fs tokens=%s%s%s" % (
            r.get("id"), r.get("role"), "%s%s" % (r.get("status", "?"), "/" + r["kind"] if r.get("kind") and r.get("status") != "ok" else ""),
            ",".join(r.get("resolved_models") or [])[:30], r.get("duration_s") or 0, sum((r.get("usage") or {}).values()),
            "  flags=" + ",".join(f["kind"] for f in r["flags"]) if r.get("flags") else "",
            "  kept" if r.get("worktree") else ""))


def iso(t):
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(t))


def parse_iso(s):
    """ISO 8601 -> epoch seconds; a timestamp without an offset is UTC."""
    try:
        d = datetime.datetime.fromisoformat(s.strip().replace("Z", "+00:00"))
    except ValueError:
        sys.exit("--since: not an ISO 8601 timestamp: %r" % s)
    return (d if d.tzinfo else d.replace(tzinfo=datetime.timezone.utc)).timestamp()


EVENT_KINDS = ("quota_", "policy_switch", "switch_exhausted")


def status_json(a):
    """Everything `status` shows, as one JSON object. Strictly read-only: no run slot, no lock (every state
    file is replaced atomically, so a plain read is a consistent snapshot), no `omp usage` call, and
    blocked.json is never rewritten: a block whose reset time has passed is only reported as expired
    (plain `status` / `run` re-check and clear it)."""
    since = parse_iso(a.since) if a.since else None
    now = time.time()
    wr = {}
    for f in os.listdir(WRAPPERS) if os.path.isdir(WRAPPERS) else []:
        j = jload(os.path.join(WRAPPERS, f))
        if j and alive(j.get("wrapper")):
            wr[j["id"]] = j
    running, slots = [], set()
    for f in sorted(os.listdir(RUNNING)) if os.path.isdir(RUNNING) else []:
        j = jload(os.path.join(RUNNING, f))
        if not (j and (alive(j.get("wrapper")) or alive(j.get("worker")))):
            continue
        i, w = j.get("id"), wr.get(j.get("id")) or {}
        slots.add(i)
        started = j.get("started") or now
        running.append({"id": i, "role": w.get("role"), "provider": j.get("provider"), "model": j.get("model"),
                        "pid": ((j.get("worker") or {}).get("pid")) or (j.get("wrapper") or {}).get("pid"),
                        "wrapper_pid": (j.get("wrapper") or {}).get("pid"), "repo": w.get("repo"),
                        "started_at": iso(started), "elapsed_s": round(now - started, 1),
                        "orphaned": not alive(j.get("wrapper"))})
    queued = [{"id": i, "role": w.get("role"), "repo": w.get("repo"),
               "started_at": iso(w["started"]) if w.get("started") else None,
               "elapsed_s": round(now - w["started"], 1) if w.get("started") else None}
              for i, w in sorted(wr.items()) if i not in slots]   # reserved, no slot yet: queued/setup/collecting
    blocked = []
    for p, i in sorted((jload(BLOCKED, {}) or {}).items()):
        ra = i.get("resetsAt")
        blocked.append({"provider": p, "since": iso(i["at"]) if i.get("at") else None, "task": i.get("task"),
                        "resets_at": iso(ra / 1000) if ra else None,
                        "expired": bool(ra) and ra / 1000 <= now})   # reset time passed; not yet re-checked/cleared
    events = []
    try:
        with open(EVENTS) as f:
            lines = f.read().splitlines()
    except OSError:
        lines = []
    for l in lines:
        try:
            e = json.loads(l)
            at = float(e["at"])
        except (ValueError, KeyError, TypeError):
            continue
        k = str(e.get("kind", ""))
        if not k.startswith(EVENT_KINDS) or (at < since if since is not None else at < now - 86400):
            continue
        events.append(dict({"at": iso(at), "kind": k.upper()}, **{x: y for x, y in e.items() if x not in ("kind", "at")}))
    if since is None:
        events = events[-50:]
    rows = []                              # (mtime, effective completion time, record)
    for d in os.listdir(LEDGER) if os.path.isdir(LEDGER) else []:
        p = os.path.join(LEDGER, d, "result.json")
        r = jload(p)
        if r:
            mt = os.path.getmtime(p)
            fin = r.get("finished_at")
            rows.append((mt, fin if isinstance(fin, (int, float)) and not isinstance(fin, bool) else mt, r))
    if since is None:                      # same selection and order as plain `status`: newest 15 by file mtime
        rows.sort(key=lambda x: x[0], reverse=True)
        rows = rows[:15]
    else:                                  # a --since window is complete, filtered and ordered by effective completion time
        rows = sorted((x for x in rows if x[1] >= since), key=lambda x: x[1], reverse=True)
    recent = [{"id": r.get("id"), "role": r.get("role"), "status": r.get("status"), "kind": r.get("kind"),
               "model": r.get("final_model") or (r.get("resolved_models") or [None])[-1] or r.get("model_used"),
               "duration_s": r.get("duration_s"), "flags": [f.get("kind") for f in r.get("flags") or []],
               "finished_at": iso(t), "kept": bool(r.get("worktree"))}
              for _, t, r in rows]
    print(json.dumps({"generated_at": iso(now), "limits": dict(LIMITS), "running": running, "queued": queued,
                      "recent": recent, "blocked": blocked, "events": events}, indent=2))


def main():
    ap = argparse.ArgumentParser()
    sp = ap.add_subparsers(dest="cmd", required=True)
    r = sp.add_parser("run")
    r.add_argument("--id", required=True); r.add_argument("--role", required=True)
    r.add_argument("--repo", required=True); r.add_argument("--task", required=True)
    r.add_argument("--model")
    r.add_argument("--base", help="default: the --against task's base, else the --resume-from task's base, else HEAD")
    r.add_argument("--max-time", default=POLICY.get("worker_timeout", "30m"))
    r.add_argument("--max-cost", type=float, default=POLICY.get("worker_max_cost_usd"))
    r.add_argument("--readonly", action="store_true"); r.add_argument("--no-observe", action="store_true")
    r.add_argument("--against", action="append", default=[],
                   help="implementer task id(s): forces a different provider; with --readonly their diff.patch is applied")
    r.add_argument("--allow-empty-review", action="store_true",
                   help="with --readonly --against: review even if the implementer left no change to apply")
    r.add_argument("--resume-from", help="continue a killed/timed-out/interrupted task in its kept worktree")
    r.add_argument("--no-switch", action="store_true", help="do not switch provider on a usage limit")
    r.add_argument("--expect", help="regex the final text must match (e.g. 'ACCEPT|SEND BACK'), else status failed/incomplete")
    r.add_argument("--flag", action="append", default=[])
    r.set_defaults(fn=cmd_run)
    p = sp.add_parser("apply")
    p.add_argument("--id", required=True); p.add_argument("--to", required=True)
    p.add_argument("--check", action="store_true"); p.add_argument("--three-way", action="store_true")
    p.set_defaults(fn=cmd_apply)
    k = sp.add_parser("cancel")
    k.add_argument("--id", required=True); k.add_argument("--wait", type=float, default=30)
    k.set_defaults(fn=cmd_cancel)
    c = sp.add_parser("clean")
    c.add_argument("--id", required=True); c.add_argument("--force", action="store_true")
    c.set_defaults(fn=cmd_clean)
    g = sp.add_parser("gc"); g.add_argument("--apply", action="store_true"); g.set_defaults(fn=cmd_gc)
    j = sp.add_parser("judge")
    j.add_argument("--questions", required=True, help="JSON object or path to a JSON file")
    j.add_argument("--state", help="JSON context for the decision")
    j.add_argument("--model", default="jev-latest"); j.add_argument("--timeout", type=float, default=10)
    j.set_defaults(fn=cmd_judge)
    t = sp.add_parser("status")
    t.add_argument("--json", action="store_true", help="one machine-readable object instead of the text report")
    t.add_argument("--since", help="with --json: keep only recent runs and events at or after this ISO 8601 time")
    t.set_defaults(fn=cmd_status)
    u = sp.add_parser("usage"); u.add_argument("--json", action="store_true"); u.set_defaults(fn=cmd_usage)
    a = ap.parse_args()
    if getattr(a, "max_time", None):
        try:
            parse_duration(a.max_time)
        except ValueError as e:
            sys.exit(str(e))
    a.fn(a)


if __name__ == "__main__":
    os.makedirs(HOME, exist_ok=True)
    main()
