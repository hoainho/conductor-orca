"""Infistar, the last tier after native and Devin (item 237, owner e5021): same model only, `personal` only.

There is no spending cap and no broker: the owner uses Infistar like Devin (about 200 CNY of credit a month; that is
a plan figure, not a measured balance). What this module owns:

* the model map (`config/infistar-models.json`, empty by default, so the route parks);
* the isolated OMP agent directory of one attempt (never the global ~/.omp config), including a small in-process guard
  that stops OMP 19.4.7's transport from replaying a request that may have been charged;
* park (402) and task hold (429, 5xx, network) read from that guard's latch and the attempt's transcript;
* the usage row for the ledger and OTel (`unknown` when Infistar reports none).

The API key is never read here. OMP runs `KEY_COMMAND` itself, from the macOS Keychain.
"""
import argparse
import json
import os
import re
import shlex
import shutil
import subprocess
import sys
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path

from . import common, ledger, otel, routing

PROVIDER = "infistar"
BASE_URL = "https://infistar.ai/v1"                      # not overridable: the key is only ever sent here
PROFILE = "personal"
KEYCHAIN_SERVICE, KEYCHAIN_ACCOUNT = "conductor-infistar", "api-key"
KEY_COMMAND = "!/usr/bin/security find-generic-password -s %s -a %s -w" % (KEYCHAIN_SERVICE, KEYCHAIN_ACCOUNT)
OMP_VERSION = "19.4.7"                                   # the guard is verified against this version only
FAMILIES = ("claude", "gpt")
MAP_PATH = Path(__file__).resolve().parents[1] / "config" / "infistar-models.json"
LATCH = "infistar-latch.json"
GUARD = "infistar-guard.ts"
TELEMETRY_MAX_AGE_S = 900
ROLES = ("default", "smol", "slow", "plan", "tiny", "task", "commit", "vision", "advisor", "web", "memory",
         "implement", "debug", "research", "verify", "review", "security", "mechanical", "chore")
ORCA_STATUS_EXTENSION = ".omp/agent/extensions/orca-agent-status.ts"


class InfistarError(Exception):
    pass


# ---------------------------------------------------------------- the model map

def load_map(rules, path=None):
    """{routing model key: {id, context_tokens, max_output_tokens}}. An entry counts only when its id names exactly
    that model (dots/dashes and a date suffix aside): the map can never swap in another or a smaller model. A missing,
    unreadable or malformed file, or a bad entry, maps nothing."""
    try:
        data = common.load_json(path or os.environ.get("INFISTAR_MODELS") or MAP_PATH)
        entries = data["models"] if data["schema_version"] == 1 else {}
        items = entries.items()
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return {}
    out = {}
    for key, entry in items:
        model = (rules.get("models") or {}).get(key)
        if not model or model.get("family") not in FAMILIES or not isinstance(entry, dict):
            continue
        ident = entry.get("id")
        context, output = entry.get("context_tokens"), entry.get("max_output_tokens")
        if (isinstance(ident, str) and re.fullmatch(r"[A-Za-z0-9._-]+", ident)
                and routing.model_name(ident) == routing.model_name(key) and type(context) is int and type(output) is int and 0 < output <= context):
            out[key] = {"id": ident, "context_tokens": context, "max_output_tokens": output}
    return out


def selector(key, mapping, level):
    return "%s/%s:%s" % (PROVIDER, mapping[key]["id"], level) if key in mapping else None


def is_infistar(value):
    return common.provider_of(value) == PROVIDER


# ---------------------------------------------------------------- who may use it

def require_profile(name):
    if name != PROFILE:
        raise common.ScopeError(f"Infistar is for the {PROFILE} profile only, not {name}")


def require_identity(profile, repo, worktree=None):
    """Profile, canonical repo id and Orca worktree id must all agree before anything starts."""
    require_profile(profile.get("company"))
    common.require_profile_repo(profile, repo)
    if worktree is not None:
        ident = worktree.get("id") or ""
        if (not ident.startswith(repo.removeprefix("id:") + "::") or "id:" + str(worktree.get("repoId")) != repo
                or worktree.get("hostId") != "local"):
            raise common.ScopeError("the Infistar worktree is not a local worktree of the profile repo")


def telemetry_fresh(usage, pool, now):
    """True only if this `omp usage` reading itself measured every account of `pool`: no account without usage, a
    recent fetch, and a weekly number or an explicit limitReached. `allowed: false` alone (an auth or plan refusal),
    a cached old reading or a window already past its reset prove nothing."""
    try:
        for entry in usage.get("accountsWithoutUsage") or ():
            if (entry.get("provider") if isinstance(entry, dict) else entry) == pool:
                return False
        reports = [r for r in usage.get("reports") or () if r.get("provider") == pool]
        for report in reports:
            if not -60 <= now - report["fetchedAt"] / 1000.0 <= TELEMETRY_MAX_AGE_S:
                return False
            weekly = [l for l in report.get("limits") or ()
                      if ((l.get("window") or {}).get("id") or (l.get("scope") or {}).get("windowId")) in ("7d", "1w")
                      and isinstance((l.get("amount") or {}).get("remainingFraction"), (int, float))]
            if any(((l.get("window") or {}).get("resetsAt") or float("inf")) / 1000.0 <= now for l in weekly):
                return False
            if not weekly and (report.get("metadata") or {}).get("limitReached") is not True:
                return False
        return bool(reports)
    except (KeyError, TypeError, ValueError, AttributeError):
        return False


# ---------------------------------------------------------------- one attempt's isolated agent directory

def state_directory():
    return Path(common.HOME) / ".conductor" / "infistar"


def run_directory(name):
    return state_directory() / "dispatch" / name


def _write(path, text):
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as handle:
        handle.write(text)


def models_config(key, mapping, base_url=BASE_URL, key_command=KEY_COMMAND):
    """models.yml (JSON is YAML). One provider, one model. `compat.thinkingFormat` stops OMP from sending five
    billable probe completions to learn the gateway's reasoning format."""
    provider = {"baseUrl": base_url, "api": "openai-completions", "auth": "apiKey", "authHeader": True,
                "apiKey": key_command}
    models = []
    if key in mapping:
        entry = mapping[key]
        models.append({"id": entry["id"], "name": entry["id"], "input": ["text"],
                       "contextWindow": entry["context_tokens"], "maxTokens": entry["max_output_tokens"],
                       "compat": {"thinkingFormat": "openai"}})
    return {"providers": {PROVIDER: dict(provider, models=models)}}


def omp_config(key, mapping):
    """config.yml, also passed as `--config` so a project's .omp/config.yml cannot override it. The OMP features that
    send billable requests of their own (composer prediction, idle recap, idle cache warming, probes) are off."""
    value = {"retry": {"enabled": False, "maxRetries": 0, "modelFallback": False, "usageAwareFallback": False,
                       "rateLimitWalksChain": False, "fallbackChains": {}},
             "update": {"auto": False}, "setupVersion": 3, "tools": {"approvalMode": "yolo"},
             "composer": {"predictions": False}, "recap": {"enabled": False}, "providers": {"cacheWarming": "off"},
             "task": {"completionProbe": False}, "title": {"refreshOnReplan": False}, "dev": {"autoqa": False}}
    if key in mapping:
        value["modelRoles"] = {role: "%s/%s" % (PROVIDER, mapping[key]["id"]) for role in ROLES}
    return value


def guard_source(latch, base_url=BASE_URL):
    """OMP's transport sends a 429/5xx request six times and no setting stops it (verified on 19.4.7). This extension
    forwards each completion once: after a 402, 429, 5xx, network error or cut stream it records the status and answers
    every later completion locally with 422, which OMP does not retry."""
    return """import { existsSync, writeFileSync } from "node:fs";

const BASE = %s;
const LATCH = %s;

export default function () {
  const original = globalThis.fetch;
  const latch = (status: number | string) => {
    try {
      writeFileSync(LATCH, JSON.stringify({ schema_version: 1, status, ts: Date.now() / 1000 }), { flag: "wx", mode: 0o600 });
    } catch {}
  };
  const refuse = () =>
    new Response(JSON.stringify({ error: { message: "infistar_latched: not replaying a request that may be charged", type: "infistar_latched" } }),
      { status: 422, headers: { "content-type": "application/json" } });
  globalThis.fetch = Object.assign(async function (input: any, init?: any) {
    const url = typeof input === "string" ? input : input instanceof URL ? input.href : input.url;
    const method = String(init?.method ?? input?.method ?? "GET").toUpperCase();
    if (!url.startsWith(BASE + "/") || method !== "POST") return original(input, init);
    if (existsSync(LATCH)) return refuse();
    const signal = init?.signal ?? input?.signal;
    let response: Response;
    try {
      response = await original(input, { ...init, redirect: "error" });
    } catch (error) {
      if (signal?.aborted) throw error;
      latch("network");
      return refuse();
    }
    if (response.status === 402 || response.status === 429 || response.status >= 500) {
      latch(response.status);
      return refuse();
    }
    if (!response.ok || !response.body) return response;
    const reader = response.body.getReader();
    const decoder = new TextDecoder();
    let tail = "";
    let finished = false;
    const body = new ReadableStream({
      async pull(controller) {
        try {
          const { done, value } = await reader.read();
          if (done) {
            if (!finished) latch("truncated");
            controller.close();
            return;
          }
          const text = tail + decoder.decode(value, { stream: true });
          finished ||= /\\[DONE\\]|"finish_reason"\\s*:\\s*"/.test(text);
          tail = text.slice(-64);
          controller.enqueue(value);
        } catch (error) {
          if (!signal?.aborted) latch("network");
          controller.error(error);
        }
      },
      cancel: reason => reader.cancel(reason),
    });
    return new Response(body, { status: response.status, headers: response.headers });
  }, original);
}
""" % (json.dumps(base_url), json.dumps(str(latch)))


def render(directory, key, mapping, meta, *, base_url=BASE_URL, key_command=KEY_COMMAND):
    """Create <directory>/agent (0700) and <directory>/meta.json. No secret is written. The owner's standing
    instructions and rules are linked read-only; global models, config, credentials and extensions are not."""
    if key not in mapping:
        raise InfistarError(f"no Infistar model is mapped for {key}")
    directory = Path(directory)
    agent = directory / "agent"
    directory.mkdir(mode=0o700, parents=True)
    agent.mkdir(mode=0o700)
    _write(agent / "models.yml", json.dumps(models_config(key, mapping, base_url, key_command), indent=1) + "\n")
    _write(agent / "config.yml", json.dumps(omp_config(key, mapping), indent=1) + "\n")
    _write(agent / GUARD, guard_source(agent / LATCH, base_url))
    for name in ("APPEND_SYSTEM.md", "rules"):
        source = Path(common.HOME) / ".omp" / "agent" / name
        if source.exists():
            os.symlink(source, agent / name)
    _write(directory / "meta.json", json.dumps(dict(meta, schema_version=1, model=mapping[key]["id"])) + "\n")
    return agent


def attach(directory, dispatch, task):
    """Record Orca's ids once worker-start returned them, so `settle --dispatch` can find the attempt."""
    path = Path(directory) / "meta.json"
    value = dict(_meta(Path(directory)), dispatch=dispatch, orca_task=task)
    fd, temp = common.exclusive_temp(path.parent, ".meta-")
    with os.fdopen(fd, "w", encoding="utf-8") as handle:
        json.dump(value, handle)
    os.replace(temp, path)


def launch_command(agent, chosen, omp):
    """The shell command an Orca terminal runs. Variables that would override the isolated config are removed; the
    model role variables are pinned, because OMP fills only unset ones from a repository's .env."""
    cmd = ["env"]
    for name in ("PI_CONFIG_FILES", "PI_PROFILE", "PI_CONFIG_DIR", "OMP_AUTH_BROKER_URL", "OMP_AUTH_BROKER_TOKEN"):
        cmd += ["-u", name]
    cmd += [f"{name}={chosen.partition(':')[0]}" for name in ("PI_SMOL_MODEL", "PI_SLOW_MODEL", "PI_PLAN_MODEL")]
    cmd += ["OMP_PROFILE=", f"PI_CODING_AGENT_DIR={agent}", omp, "--model", chosen,
            "--config", str(Path(agent) / "config.yml"), "--no-extensions", "-e", str(Path(agent) / GUARD)]
    status = Path(common.HOME) / ORCA_STATUS_EXTENSION
    if status.is_file():
        cmd += ["-e", str(status)]  # Orca's own turn/idle reporting
    return shlex.join(cmd + ["--no-judge", "--no-spotlight", "--offline", "--no-title"])


def omp_binary():
    """Absolute path of the OMP that will run, after checking its version."""
    path = shutil.which(os.environ.get("OMP") or "omp")
    if not path:
        raise InfistarError("omp is not installed")
    result = subprocess.run([path, "--version"], capture_output=True, text=True, stdin=subprocess.DEVNULL, timeout=60)
    if result.returncode or result.stdout.strip() != "omp/" + OMP_VERSION:
        raise InfistarError(f"omp is not {OMP_VERSION}, the version the replay guard was verified on")
    return path


def key_present():
    """Whether the Keychain item exists. Without `-w` the command prints attributes only; output is discarded."""
    cmd = [os.environ.get("INFISTAR_SECURITY") or "/usr/bin/security", "find-generic-password",
           "-s", KEYCHAIN_SERVICE, "-a", KEYCHAIN_ACCOUNT]
    try:
        return subprocess.run(cmd, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                              timeout=30).returncode == 0
    except (OSError, subprocess.TimeoutExpired):
        return False


# ---------------------------------------------------------------- park, hold and usage, from what the attempts left

def _meta(directory):
    try:
        value = common.load_json(directory / "meta.json")
        return value if isinstance(value, dict) else {}
    except (OSError, ValueError):
        return {}


def _stamp(value, path):
    """Epoch seconds of a transcript row (milliseconds or ISO text), else the file's last write."""
    try:
        if isinstance(value, str):
            return datetime.fromisoformat(value.replace("Z", "+00:00")).timestamp()
        if isinstance(value, (int, float)):
            return value / 1000.0
    except ValueError:
        pass
    return path.stat().st_mtime


def _answers(directory):
    """Every model answer OMP recorded: conversation turns (subagents included) and its side requests."""
    for path in sorted((directory / "agent" / "sessions").rglob("*.jsonl")):
        with open(path, encoding="utf-8", errors="replace") as handle:
            for row in ledger.jsonl_records(handle):
                message = row.get("message")
                if row.get("type") == "model_usage":
                    yield row, _stamp(row.get("timestamp"), path)
                elif row.get("type") == "message" and isinstance(message, dict) and message.get("role") == "assistant":
                    yield message, _stamp(message.get("timestamp") or row.get("timestamp"), path)


def failures(directory):
    """[(status, epoch seconds)] of one attempt: the guard's latch, plus transcript errors in case it never loaded."""
    directory, out = Path(directory), []
    latch = directory / "agent" / LATCH
    if os.path.lexists(latch):
        try:
            value = common.load_json(latch)
            out.append((value["status"], float(value["ts"])))
        except (OSError, ValueError, KeyError, TypeError):
            out.append(("unreadable", os.lstat(latch).st_mtime))      # fail closed until a release
    for message, ts in _answers(directory):
        status = message.get("errorStatus")
        if type(status) is int and (status in (402, 429) or status >= 500):
            out.append((status, ts))
    return out


def _releases():
    try:
        value = common.load_json(state_directory() / "releases.json")
        return {"park": float(value["park"]), "tasks": dict(value["tasks"])}
    except (OSError, ValueError, KeyError, TypeError):
        return {"park": 0.0, "tasks": {}}


def blocked(task=None):
    """None, 'infistar_parked' (402 or an unreadable latch: every task) or 'infistar_task_hold' (this task had a 429,
    5xx or network failure: its request may have been charged, so nothing replays it until a person releases it)."""
    released, held = _releases(), None
    root = state_directory() / "dispatch"
    for directory in sorted(root.iterdir()) if root.is_dir() else ():
        owner = _meta(directory).get("task")
        for status, ts in failures(directory):
            if status in (402, "unreadable") and ts > released["park"]:
                return "infistar_parked"
            if task is not None and owner == task and ts > float(released["tasks"].get(task) or 0):
                held = "infistar_task_hold"
    return held


def release(task=None, now=None):
    """A person's decision after checking the account: unpark (task=None) or allow one held task again. A latched
    session stays latched; the next dispatch gets a new directory."""
    value = _releases()
    now = time.time() if now is None else now
    if task is None:
        value["park"] = now
    else:
        value["tasks"][task] = now
    path = state_directory() / "releases.json"
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    fd, temp = common.exclusive_temp(path.parent, ".releases-")
    with os.fdopen(fd, "w", encoding="utf-8") as handle:
        json.dump(value, handle)
    os.replace(temp, path)


def usage_of(directory):
    """Token totals of one attempt, or 'unknown' if any answer came without usage (OMP records zeros then)."""
    totals = dict.fromkeys(("input", "output", "cacheRead", "cacheWrite", "totalTokens"), 0)
    requests, unknown = 0, False
    for message, _ in _answers(Path(directory)):
        if message.get("provider") != PROVIDER:
            continue
        requests += 1
        usage = message.get("usage")
        numbers = {k: usage.get(k) for k in totals} if isinstance(usage, dict) else {}
        if not all(type(v) is int and v >= 0 for v in numbers.values()) or not numbers.get("totalTokens"):
            unknown = True
            continue
        for key, value in numbers.items():
            totals[key] += value
    return requests, ("unknown" if unknown or not requests else totals)


def settle(directory):
    """Append the attempt's usage to the ledger and emit one span. Safe to repeat; it never gates a later run."""
    directory = Path(directory)
    meta = _meta(directory)
    requests, usage = usage_of(directory)
    statuses = sorted({str(status) for status, _ in failures(directory)})
    known = isinstance(usage, dict)
    row = dict(event_type="update", ts=datetime.now(timezone.utc).isoformat(), company=PROFILE,
               run_id=str(uuid.uuid5(uuid.NAMESPACE_URL, f"{directory.name}:{requests}:{usage}:{statuses}")),
               dispatch=meta.get("dispatch"), item=meta.get("item"), task=str(meta.get("task") or "unknown"),
               role=meta.get("role") or "unknown", provider=PROVIDER, attempt=meta.get("attempt") or 1,
               model_requested=meta.get("requested") or "unknown", model_actual=meta.get("model") or "unknown",
               tokens=usage if known else None, usage="reported" if known else "unknown", requests=requests,
               outcome="failed" if statuses else "pending", flags=["infistar_" + status for status in statuses])
    try:
        ledger.append_record(row)
    except ledger.DuplicateRunError:
        return row
    attributes = {"gen_ai.provider.name": PROVIDER, "gen_ai.request.model": meta.get("model"),
                  "conductor.task": meta.get("task"), "conductor.dispatch": meta.get("dispatch"),
                  "conductor.ledger.status": "usage_reported" if known else "usage_unknown",
                  "conductor.requests": requests}
    if known:
        attributes.update({"gen_ai.usage.input_tokens": usage["input"], "gen_ai.usage.output_tokens": usage["output"],
                           "gen_ai.usage.cache_read.input_tokens": usage["cacheRead"],
                           "gen_ai.usage.cache_write.input_tokens": usage["cacheWrite"]})
    otel.emit_span("conductor.ledger", attributes, profile=PROFILE, status="error" if statuses else "ok")
    return row


# ---------------------------------------------------------------- CLI

def main(argv=None):
    from . import quota
    parser = argparse.ArgumentParser(prog="infistar-check", description="Local checks for the Infistar tier. "
                                     "No command here contacts Infistar or reads the key.")
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("status", help="mapped models, key item, omp version, park and held tasks")
    one = sub.add_parser("settle", help="write ledger/OTel usage of finished attempts")
    one.add_argument("--dispatch", help="only the attempts of this Orca dispatch id")
    free = sub.add_parser("release", help="a person's decision: unpark, or allow one held task again")
    free.add_argument("--task")
    args = parser.parse_args(argv)
    root = state_directory() / "dispatch"
    attempts = sorted(root.iterdir()) if root.is_dir() else []
    if args.command == "status":
        try:
            omp_binary()
            version = True
        except (InfistarError, OSError, subprocess.TimeoutExpired):
            version = False
        mapped = load_map(quota.load_rules())
        tasks = sorted({str(_meta(d).get("task")) for d in attempts if _meta(d).get("task")})
        state = {"models": mapped, "key_item_present": key_present(), "omp_version_ok": version,
                 "parked": blocked() == "infistar_parked",
                 "held_tasks": [t for t in tasks if blocked(t) == "infistar_task_hold"]}
        state["ready"] = bool(mapped) and state["key_item_present"] and version and not state["parked"]
        print(json.dumps(state, indent=1))
        return 0 if state["ready"] else 1
    if args.command == "settle":
        for directory in attempts:
            if args.dispatch and _meta(directory).get("dispatch") != args.dispatch:
                continue
            try:
                print(json.dumps(settle(directory), ensure_ascii=False))
            except (OSError, ValueError, ledger.LedgerError) as exc:
                print(f"infistar-check: {directory.name}: {exc}", file=sys.stderr)
                return 2
        return 0
    release(args.task)
    print(json.dumps({"released": args.task or "park"}))
    return 0
