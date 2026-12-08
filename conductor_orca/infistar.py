"""Infistar, the last tier after native and Devin (item 237, owner e5021): same model only, `personal` only.

There is no spending cap and no broker: the owner uses Infistar like Devin (about 200 CNY of credit a month; that is
a plan figure, not a measured balance). What this module owns:

* the model map (`config/infistar-models.json`, empty by default, so the route parks);
* the isolated OMP agent directory of one attempt (never the global ~/.omp config), including an in-process guard
  that sends each request once, hides what Infistar answers on failure and applies the dispatch's write scope;
* park (402) and task hold (any other failed or unfinished request), read from what the guard leaves behind;
* the usage rows for the ledger and OTel (`unknown` when Infistar reports none).

The API key is never read here. OMP runs `KEY_COMMAND` itself, from the macOS Keychain.
"""
import argparse
import fcntl
import hashlib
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
LATCH = "infistar-latch.json"                            # a request failed: this attempt sends nothing more
INFLIGHT = "infistar-inflight.json"                      # a request is out and its outcome is not known yet
SERVED = "infistar-served.jsonl"                         # the model each answer says it came from
GUARD = "infistar-guard.ts"
TOOLS = "read,glob,grep,todo,write,edit,bash"            # no eval, subagents, LSP or other writers
CLAUDE_GUARD = Path(__file__).resolve().parents[1] / "hooks" / "claude-code" / "conductor_guard.py"
CHECK = Path(__file__).resolve().parents[1] / "bin" / "infistar-check"   # the guard asks `held` before every request
MODEL_ID = r"[A-Za-z0-9._:/-]{1,128}"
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
    a cached old reading or a weekly window already past its reset prove nothing, and neither does a limitReached
    without a weekly number beside any window that has reset since. (parse_usage drops a reset 5h window itself.)"""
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
            if not weekly and ((report.get("metadata") or {}).get("limitReached") is not True or any(
                    ((l.get("window") or {}).get("resetsAt") or float("inf")) / 1000.0 <= now
                    for l in report.get("limits") or ())):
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
             "edit": {"mode": "replace"}, "task": {"completionProbe": False}, "title": {"refreshOnReplan": False}, "dev": {"autoqa": False}}
    if key in mapping:
        value["modelRoles"] = {role: "%s/%s" % (PROVIDER, mapping[key]["id"]) for role in ROLES}
    return value


def guard_source(config):
    """The in-process extension of one attempt, verified on OMP 19.4.7 (whose transport otherwise re-sends 408/429/5xx,
    slow and empty answers, and logs what a gateway repeats back, the key included).

    Requests: one at a time, each body once. Anything but a complete answer (any HTTP error, an error inside the
    stream, abort, timeout, network failure, cut or empty stream) latches the attempt; OMP only ever sees a fixed 422,
    which it does not re-send. Before every request the guard runs `infistar-check held`, i.e. `blocked()` below, the
    same park/hold state the dispatch reads (latches, unfinished requests and transcript errors of every attempt);
    anything but a clear answer from it sends nothing.
    Tools: only TOOLS, and every write goes through the same rules as the Claude lane's hooks."""
    return GUARD_TEMPLATE.replace("__CONFIG__", json.dumps(config))


GUARD_TEMPLATE = r"""import { appendFileSync, existsSync, lstatSync, readdirSync, readFileSync, realpathSync, statSync, unlinkSync, writeFileSync } from "node:fs";
import { spawnSync } from "node:child_process";
import { createHash } from "node:crypto";
import { homedir } from "node:os";
import { basename, dirname, join, resolve } from "node:path";

const CFG = __CONFIG__;
const LATCH = join(CFG.agent, "infistar-latch.json");
const INFLIGHT = join(CFG.agent, "infistar-inflight.json");
const SERVED = join(CFG.agent, "infistar-served.jsonl");
const SENT = join(CFG.agent, "infistar-sent");
const FINISHED = ["stop", "length", "tool_calls", "function_call"];
const READ_ONLY = ["read", "glob", "grep", "todo"];

const readJson = (path: string) => JSON.parse(readFileSync(path, "utf8"));

function latch(status: number | string) {
  try {
    writeFileSync(LATCH, JSON.stringify({ schema_version: 1, status, ts: Date.now() / 1000 }), { flag: "wx", mode: 0o600 });
  } catch {}
}

// One fixed text: nothing the gateway said, no status OMP could read as a reason to try again.
const refuse = () =>
  new Response(JSON.stringify({ error: { message: "infistar_latched: not replaying a request that may be charged", type: "infistar_latched" } }),
    { status: 422, headers: { "content-type": "application/json" } });

// The park and hold state is decided in one place, conductor_orca.infistar.blocked(), the function the dispatch uses:
// the guard asks it before every request and sends nothing unless it answers "clear".
function held(): boolean {
  if (existsSync(LATCH) || existsSync(INFLIGHT)) return true;
  const args = ["-I", "-B", CFG.check, "held", "--state", CFG.state];
  if (CFG.task !== null && CFG.task !== undefined) args.push("--task", String(CFG.task));
  const result = spawnSync(CFG.python, args, { encoding: "utf8", timeout: 20000, stdio: ["ignore", "pipe", "pipe"] });
  return result.error !== undefined || result.status !== 0 || result.stdout.trim() !== "clear";
}

let queue: Promise<void> = Promise.resolve();

async function turn(signal?: AbortSignal): Promise<() => void> {
  let release!: () => void;
  const mine = new Promise<void>(done => (release = done));
  const previous = queue;
  queue = previous.then(() => mine);
  try {
    signal?.throwIfAborted();
    await (signal ? Promise.race([previous, new Promise<void>((_, reject) =>
      signal.addEventListener("abort", () => reject(signal.reason), { once: true }))]) : previous);
    signal?.throwIfAborted();
  } catch (error) {
    release();          // never sent: nothing to hold
    throw error;
  }
  return release;
}

async function send(original: typeof fetch, input: any, init: any): Promise<Response> {
  const signal: AbortSignal | undefined = init?.signal ?? input?.signal;
  const url = typeof input === "string" ? input : input instanceof URL ? input.href : input.url;
  const raw = init?.body ?? (input instanceof Request ? await input.clone().text() : "");
  const hash = createHash("sha256").update(url + "\n").update(typeof raw === "string" ? raw : new Uint8Array(await new Response(raw).arrayBuffer())).digest("hex");
  const key = (new Headers(init?.headers ?? input?.headers).get("authorization") ?? "").replace(/^Bearer\s+/i, "");
  const redact = (text: string) => (key ? text.split(key).join("[redacted]") : text);
  const release = await turn(signal);
  let open = true;
  const abort = () => settle("aborted");
  function settle(failure?: number | string) {
    if (failure !== undefined) latch(failure);
    if (!open) return;
    open = false;
    try { unlinkSync(INFLIGHT); } catch {}
    signal?.removeEventListener("abort", abort);
    release();
  }
  let response: Response;
  try {
    if (held()) { open = false; release(); return refuse(); }
    const sent = existsSync(SENT) ? readFileSync(SENT, "utf8").split("\n") : [];
    if (sent.includes(hash)) { open = false; latch("replay"); release(); return refuse(); }
    writeFileSync(INFLIGHT, JSON.stringify({ pid: process.pid, ts: Date.now() / 1000 }), { flag: "wx", mode: 0o600 });
    appendFileSync(SENT, hash + "\n", { mode: 0o600 });
  } catch {
    open = false;
    release();          // the marker could not be written: send nothing
    return refuse();
  }
  signal?.addEventListener("abort", abort, { once: true });
  try {
    response = await original(input, { ...init, redirect: "error" });
  } catch (error) {
    settle(signal?.aborted ? "aborted" : "network");
    if (signal?.aborted) throw error;
    return refuse();
  }
  if (!response.ok || !response.body || !/text\/event-stream/i.test(response.headers.get("content-type") ?? "")) {
    settle(response.ok ? "not_a_stream" : response.status);      // the body and headers are never read or passed on
    response.body?.cancel().catch(() => {});
    return refuse();
  }

  const reader = response.body.getReader();
  const decoder = new TextDecoder();
  const encoder = new TextEncoder();
  let buffer = "", event = "", content = false, finished = false, failed = false, named = false;
  let frame: Record<string, unknown> = {};      // id/object/created/model of the last chunk, for a flushed tail

  // OMP joins the deltas of a text field into one answer, so the key can arrive spelt over several chunks. Every
  // streamed text field is filtered as one string: a full key becomes [redacted], and a tail that could still begin
  // the key is held back until the next delta of that field, its choice's finish_reason, or [DONE].
  const TEXT = ["content", "refusal", "reasoning_content", "reasoning", "reasoning_text"];
  const carry = new Map<string, string>();
  const scrub = (id: string, text: string, last: boolean): string => {
    const whole = redact((carry.get(id) ?? "") + text);
    let keep = 0;
    if (!last) for (let n = Math.min(key.length - 1, whole.length); n > 0; n--)
      if (key.startsWith(whole.slice(whole.length - n))) { keep = n; break; }
    if (keep) carry.set(id, whole.slice(whole.length - keep)); else carry.delete(id);
    return whole.slice(0, whole.length - keep);
  };
  // Tool-call arguments are a JSON text that OMP decodes before the tool runs, so a JSON escape (f is "f") can
  // spell the key in a text that never contains it. Every tool call is therefore held back whole until its choice
  // finishes (or [DONE]): its arguments are decoded, every decoded string (keys too) filtered, and the call is passed
  // on once, complete, in a fresh encoding. Arguments that do not decode as JSON are passed on only when they hold no
  // escape at all (then they read the same however OMP parses them); otherwise the stream fails as unchecked_arguments.
  const calls = new Map<string, { index: number, id?: string, type?: string, name: string, arguments: string }>();
  let unchecked = false;
  const clean = (value: any): any =>
    typeof value === "string" ? redact(value)
    : Array.isArray(value) ? value.map(clean)
    : value && typeof value === "object"
      ? Object.fromEntries(Object.entries(value).map(([name, inner]) => [redact(name), clean(inner)])) : value;
  const decoded = (text: string): string | null => {
    let value: any;
    try { value = JSON.parse(text); } catch { return text.includes("\\") ? null : redact(text); }
    return JSON.stringify(clean(value));
  };
  const hold = (id: string, index: number, part: any) => {
    const held = calls.get(id) ?? { index, name: "", arguments: "" };
    if (typeof part?.id === "string") held.id = part.id;
    if (typeof part?.type === "string") held.type = part.type;
    const fn = part?.function ?? part;
    if (typeof fn?.name === "string") held.name += fn.name;
    if (typeof fn?.arguments === "string") held.arguments += fn.arguments;
    calls.set(id, held);
  };
  // The held-back text tails and tool calls of one choice, put back into a delta (or all choices, into one extra chunk).
  const restore = (choice: string, delta: any) => {
    for (const [id, text] of [...carry]) {
      const [owner, kind] = id.split("/");
      if (owner !== choice) continue;
      carry.delete(id);
      delta[kind] = (typeof delta[kind] === "string" ? delta[kind] : "") + text;
    }
    const tools: any[] = [];
    for (const [id, held] of [...calls].sort((a, b) => a[1].index - b[1].index)) {
      const [owner, kind] = id.split("/");
      if (owner !== choice) continue;
      calls.delete(id);
      const args = decoded(held.arguments);
      if (args === null) { unchecked = true; continue; }
      if (kind === "function_call") { delta.function_call = { name: redact(held.name), arguments: args }; continue; }
      tools.push({ index: held.index, ...(held.id === undefined ? {} : { id: redact(held.id) }),
                   type: held.type ?? "function", function: { name: redact(held.name), arguments: args } });
    }
    if (tools.length) delta.tool_calls = tools;
  };
  const tail = (): string => {
    if (!carry.size && !calls.size) return "";
    const choices = [...new Set([...carry.keys(), ...calls.keys()].map(id => id.split("/")[0]))].map(index => {
      const delta = {};
      restore(index, delta);
      return { index: Number(index), delta, finish_reason: null };
    });
    return "data: " + redact(JSON.stringify({ ...frame, choices })) + "\n\n";
  };
  const filter = (value: any) => {
    if (!key) return;
    for (const [position, choice] of (Array.isArray(value?.choices) ? value.choices : []).entries()) {
      if (!choice || typeof choice !== "object") continue;
      const index = String(Number.isInteger(choice.index) ? choice.index : position);
      const last = Boolean(choice.finish_reason);
      const delta = choice.delta && typeof choice.delta === "object" ? choice.delta : null;
      if (delta) {
        for (const name of TEXT)
          if (typeof delta[name] === "string") delta[name] = scrub(index + "/" + name, delta[name], last);
        if (Array.isArray(delta.tool_calls)) {
          for (const [number, call] of delta.tool_calls.entries()) {
            const at = Number.isInteger(call?.index) ? call.index : number;
            hold(index + "/tool/" + at, at, call);
          }
          delete delta.tool_calls;
        }
        if (delta.function_call && typeof delta.function_call === "object") {
          hold(index + "/function_call", 0, delta.function_call);
          delete delta.function_call;
        }
      }
      if (last) restore(index, (choice.delta = delta ?? {}));
    }
  };

  const fail = (status: number | string) => {
    failed = true;
    settle(status);
    return 'data: {"error":{"message":"infistar_stream_error: the answer failed inside the stream","type":"infistar_stream_error"}}\n';
  };
  const finish = (reason?: string) => {
    if (finished) return;
    finished = true;
    settle(!content ? "empty" : reason && !FINISHED.includes(reason) ? "finish_reason" : undefined);
  };
  // One SSE line, read by structure: text that merely contains "[DONE]" or "finish_reason" proves nothing.
  const line = (text: string): string => {
    const field = text.replace(/\r$/, "");
    if (!field) { event = ""; return text; }
    if (field.startsWith("event:")) event = field.slice(6).trim();
    if (/^(:|event:|id:|retry:)/.test(field)) return redact(text);
    if (!field.startsWith("data:")) return fail("malformed");
    const data = field.slice(5).trim();
    if (data === "[DONE]") {
      const rest = tail();
      if (unchecked) return fail("unchecked_arguments");
      finish();
      return rest + text;
    }
    let value: any;
    try { value = JSON.parse(data); } catch { return fail("malformed"); }
    if (value?.error || value?.type === "error" || event === "error") {
      const code = Number(value?.error?.code ?? value?.error?.status ?? value?.code ?? value?.status);
      return fail(Number.isInteger(code) && code >= 100 && code < 600 ? code : "stream_error");
    }
    if (!named && typeof value?.id === "string" && typeof value?.model === "string" && /^__MODEL_ID__$/.test(value.model)
        && redact(value.model) === value.model && redact(value.id) === value.id) {
      named = true;
      try { appendFileSync(SERVED, JSON.stringify({ id: value.id, model: value.model }) + "\n", { mode: 0o600 }); } catch {}
    }
    for (const choice of value?.choices ?? []) {
      const delta = choice?.delta ?? choice?.message ?? {};
      if ((typeof delta.content === "string" && delta.content.trim()) || (Array.isArray(delta.content) && delta.content.length)
          || delta.tool_calls?.length || delta.function_call || delta.refusal) content = true;
      if (choice?.finish_reason) finish(String(choice.finish_reason));
    }
    for (const name of ["id", "object", "created", "model"]) if (value && name in value) frame[name] = value[name];
    filter(value);
    if (unchecked) return fail("unchecked_arguments");
    return "data: " + redact(JSON.stringify(value));
  };

  const body = new ReadableStream({
    async pull(controller) {
      try {
        for (;;) {
          const { done, value } = await reader.read();
          buffer += done ? decoder.decode() : decoder.decode(value, { stream: true });
          const lines = buffer.split("\n");
          buffer = done ? "" : lines.pop()!;
          if (done && lines[lines.length - 1] === "") lines.pop();
          let out = "";
          for (const one of lines) {
            out += line(one) + "\n";
            if (failed) break;
          }
          if (done && !finished && !failed) settle("truncated");
          if (out) controller.enqueue(encoder.encode(out));
          if (done || failed) {
            controller.close();
            if (!done) reader.cancel().catch(() => {});
            return;
          }
          if (out) return;
        }
      } catch {
        if (!finished) settle(signal?.aborted ? "aborted" : "network");
        controller.error(new Error("infistar_stream_error: the stream broke"));
      }
    },
    cancel(reason) {
      if (!finished && !failed) settle("cancelled");
      return reader.cancel(reason);
    },
  });
  return new Response(body, { status: 200, headers: { "content-type": "text/event-stream" } });
}

// ---- tools: the Claude lane's guard decides writes and shell commands ----
function claudeGuard(mode: "pre" | "post", payload: object): { reason?: string } {
  const env: Record<string, string> = {};
  for (const [name, value] of Object.entries(process.env)) if (!name.startsWith("CONDUCTOR_") && value !== undefined) env[name] = value;
  const result = spawnSync(CFG.python, ["-I", "-B", CFG.claude_guard, mode],
    { input: JSON.stringify(payload), env: { ...env, ...CFG.scope.env }, encoding: "utf8", timeout: 20000 });
  if (result.error || result.status !== 0) return { reason: "BLOCKED: the scope guard could not check this call" };
  if (!result.stdout.trim()) return {};
  const value = JSON.parse(result.stdout);
  return { reason: value.hookSpecificOutput?.permissionDecisionReason ?? value.reason ?? "BLOCKED by the scope guard" };
}

function asClaude(event: any): [string, any] | null {
  const input = event.input ?? {};
  if (event.toolName === "bash" && typeof input.command === "string") return ["Bash", { command: input.command }];
  if (event.toolName === "write" && typeof input.path === "string") return ["Write", { file_path: input.path, content: input.content }];
  if (event.toolName === "edit" && typeof input.path === "string" && typeof input.old_string === "string")
    return ["Edit", { file_path: input.path, old_string: input.old_string, new_string: input.new_string }];
  return null;
}

const payload = (kind: string, event: any, tool: [string, any]) => ({
  hook_event_name: kind, tool_name: tool[0], tool_input: tool[1], tool_use_id: event.toolCallId,
  session_id: CFG.session, cwd: process.cwd(),
});

function isCheckpoint(path: string): boolean {
  const target = resolve(process.cwd(), path.replace(/^~(?=\/)/, homedir()));
  try {
    if (join(realpathSync(dirname(target)), basename(target)) !== CFG.scope.checkpoint) return false;
  } catch { return false; }
  try { return !lstatSync(target).isSymbolicLink(); } catch { return true; }
}

export default function (pi: any) {
  pi.on("tool_call", async (event: any) => {
    if (READ_ONLY.includes(event.toolName)) return;
    const tool = asClaude(event);
    if (!tool || !CFG.scope) return { block: true, reason: "BLOCKED: this tool cannot write on the Infistar lane" };
    // the key and the park belong to a person
    if (tool[0] === "Bash" && /find-generic-password|conductor-infistar|infistar-check|\.conductor\/infistar/.test(tool[1].command))
      return { block: true, reason: "BLOCKED: the Infistar key and state are not the worker's to touch" };
    if (tool[0] !== "Bash" && isCheckpoint(tool[1].file_path)) return;
    const { reason } = claudeGuard("pre", payload("PreToolUse", event, tool));
    if (reason) return { block: true, reason };
  });
  pi.on("tool_result", async (event: any) => {
    const tool = CFG.scope && asClaude(event);
    if (!tool || (tool[0] !== "Bash" && isCheckpoint(tool[1].file_path))) return;
    const { reason } = claudeGuard("post", payload("PostToolUse", event, tool));
    if (reason) return { content: [...(event.content ?? []), { type: "text", text: reason }], isError: true };
  });

  const shared = globalThis as any;
  if (shared.__infistarGuard) return;
  shared.__infistarGuard = true;
  const original = globalThis.fetch;
  globalThis.fetch = Object.assign(async function (input: any, init?: any) {
    const url = typeof input === "string" ? input : input instanceof URL ? input.href : input.url;
    if (!url.startsWith(CFG.base + "/")) return original(input, init);
    if (String(init?.method ?? input?.method ?? "GET").toUpperCase() === "POST") return send(original, input, init);
    const response = await original(input, { ...init, redirect: "error" });
    return response.ok ? response : new Response("{}", { status: response.status });
  }, original);
}
""".replace("__MODEL_ID__", MODEL_ID.replace("/", "\\/"))


def render(directory, key, mapping, meta, *, base_url=BASE_URL, key_command=KEY_COMMAND, scope=None):
    """Create <directory>/agent (0700) and <directory>/meta.json. No secret is written. The owner's standing
    instructions and rules are linked read-only; global models, config, credentials and extensions are not.
    scope: {worktree, files, checkpoint, task, dispatch}; without it the attempt can write nothing at all."""
    if key not in mapping:
        raise InfistarError(f"no Infistar model is mapped for {key}")
    directory = Path(directory)
    agent = directory / "agent"
    directory.mkdir(mode=0o700, parents=True)
    agent.mkdir(mode=0o700)
    config = {"base": base_url, "agent": str(agent), "state": str(state_directory()), "task": meta.get("task"),
              "check": str(CHECK), "session": "infistar-" + directory.name,
              "python": sys.executable, "claude_guard": str(CLAUDE_GUARD), "scope": None}
    if scope is not None:
        config["scope"] = _prepare_scope(directory, scope)
        meta = dict(meta, worktree=os.path.realpath(scope["worktree"]))    # see used_in
    _write(agent / "models.yml", json.dumps(models_config(key, mapping, base_url, key_command), indent=1) + "\n")
    _write(agent / "config.yml", json.dumps(omp_config(key, mapping), indent=1) + "\n")
    _write(agent / GUARD, guard_source(config))
    for name in ("APPEND_SYSTEM.md", "rules"):
        source = Path(common.HOME) / ".omp" / "agent" / name
        if source.exists():
            os.symlink(source, agent / name)
    _write(directory / "meta.json", json.dumps(dict(meta, schema_version=1, model=mapping[key]["id"])) + "\n")
    return agent


def _prepare_scope(directory, scope):
    """The Claude lane's guard contract for this attempt: an exact file list outside the worktree, a private scratch
    directory, and the one checkpoint file the task must be able to write."""
    worktree, directory = Path(scope["worktree"]).resolve(), directory.resolve()
    if directory.is_relative_to(worktree):
        raise InfistarError("Infistar state must be outside the worker worktree")
    checkpoint = Path(scope["checkpoint"]).resolve()
    checkpoint.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    scratch, listed = directory / "scratch", directory / "scope.json"
    scratch.mkdir(mode=0o700)
    _write(listed, json.dumps({"schema_version": 1, "files_in_scope": scope["files"]}) + "\n")
    return {"checkpoint": str(checkpoint), "env": {
        "CONDUCTOR_WORKTREE": str(worktree), "CONDUCTOR_SCOPE_FILE": str(listed), "CONDUCTOR_SCOPE_MODE": "exact",
        "CONDUCTOR_SCOPE_REQUIRED": "1", "CONDUCTOR_SCRATCH_DIR": str(scratch),
        "CONDUCTOR_SCOPE_EXTRA_ROOTS": str(checkpoint), "CONDUCTOR_TASK_ID": str(scope["task"]),
        "CONDUCTOR_DISPATCH_ID": str(scope["dispatch"]),
        "CONDUCTOR_HOOK_FLAGS": str(Path(common.HOME) / ".conductor" / "hook-flags.jsonl")}}


def used_in(worktree):
    """Whether an Infistar writer was ever started in this worktree: then any launch there waits until Orca lists no
    open agent. An attempt whose meta cannot be read, or a path that is not absolute, counts as used."""
    if not os.path.isabs(str(worktree)):
        return True
    target, root = os.path.realpath(worktree), state_directory() / "dispatch"
    for directory in sorted(root.iterdir()) if root.is_dir() else ():
        meta = _meta(directory)
        if not meta or meta.get("worktree") == target:
            return True
    return False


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
            "--config", str(Path(agent) / "config.yml"), "--tools", TOOLS, "--no-lsp", "--no-extensions",
            "-e", str(Path(agent) / GUARD)]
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


def _served(directory):
    """{response id: the model name that answer carried}, as the guard saw it on the wire."""
    try:
        with open(directory / "agent" / SERVED, encoding="utf-8", errors="replace") as handle:
            return {row["id"]: row["model"] for row in ledger.jsonl_records(handle)
                    if isinstance(row.get("id"), str) and isinstance(row.get("model"), str)}
    except OSError:
        return {}


def _answers(directory):
    """Every model answer OMP recorded, once: (row, epoch seconds, stable id). Conversation turns (subagents
    included) and side requests. A resumed or forked session repeats rows, and the guard's own refusals never left
    this machine, so neither counts."""
    seen, root = set(), directory / "agent" / "sessions"
    for path in sorted(root.rglob("*.jsonl")):
        with open(path, encoding="utf-8", errors="replace") as handle:
            for number, row in enumerate(ledger.jsonl_records(handle)):
                message = row.get("message")
                if row.get("type") == "model_usage":
                    value, stamp = row, row.get("timestamp")
                elif row.get("type") == "message" and isinstance(message, dict) and message.get("role") == "assistant":
                    value, stamp = message, message.get("timestamp") or row.get("timestamp")
                else:
                    continue
                if "infistar_latched" in str(value.get("errorMessage")):
                    continue
                name = value.get("responseId") or row.get("id")
                identity = ([str(path.relative_to(root)), number] if name is None and stamp is None
                            else [name, stamp, value.get("usage")])
                ident = hashlib.sha256(json.dumps(identity, sort_keys=True).encode()).hexdigest()[:20]
                if ident not in seen:
                    seen.add(ident)
                    yield value, _stamp(stamp, path), ident


def _alive(pid):
    try:
        os.kill(pid, 0)
    except (OSError, TypeError, ValueError, OverflowError):
        return False
    return True


def failures(directory, in_flight=True):
    """[(status, epoch seconds)] of one attempt: the guard's latch, a request whose outcome nobody recorded, and
    transcript errors in case the guard never loaded. in_flight=False leaves out a request a live OMP is still on."""
    directory, out = Path(directory), []
    latch = directory / "agent" / LATCH
    if os.path.lexists(latch):
        try:
            value = common.load_json(latch)
            out.append((value["status"], float(value["ts"])))
        except (OSError, ValueError, KeyError, TypeError):
            out.append(("unreadable", os.lstat(latch).st_mtime))      # fail closed until a release
    marker = directory / "agent" / INFLIGHT
    try:
        written = os.lstat(marker).st_mtime
    except FileNotFoundError:
        pass
    else:
        try:
            pid = common.load_json(marker)["pid"]
        except (OSError, ValueError, KeyError, TypeError):
            pid = None
        if in_flight or not (type(pid) is int and pid > 0 and _alive(pid)):
            out.append(("unfinished", written))
    for message, ts, _ in _answers(directory):
        status = message.get("errorStatus")
        if type(status) is int and (status in (402, 429) or status >= 500):
            out.append((status, ts))
    return out


def _releases(state=None):
    try:
        value = common.load_json(Path(state or state_directory()) / "releases.json")
        return {"park": float(value["park"]), "tasks": dict(value["tasks"])}
    except (OSError, ValueError, KeyError, TypeError):
        return {"park": 0.0, "tasks": {}}


def blocked(task=None, state=None):
    """None, 'infistar_parked' (402 or an unreadable latch: every task) or 'infistar_task_hold' (this task had a 429,
    5xx or network failure: its request may have been charged, so nothing replays it until a person releases it).
    The one park/hold decision: the dispatch calls it, and so does every attempt's guard before each request."""
    released, held = _releases(state), None
    root = Path(state or state_directory()) / "dispatch"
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


TOKEN_KEYS = ("input", "output", "cacheRead", "cacheWrite", "totalTokens")


def _total(answers):
    """Token totals, or 'unknown' if there is no answer or any came without usage (OMP records zeros then)."""
    totals, unknown = dict.fromkeys(TOKEN_KEYS, 0), not answers
    for message in answers:
        usage = message.get("usage")
        numbers = {k: usage.get(k) for k in totals} if isinstance(usage, dict) else {}
        if not all(type(v) is int and v >= 0 for v in numbers.values()) or not numbers.get("totalTokens"):
            unknown = True
            continue
        for key, value in numbers.items():
            totals[key] += value
    return "unknown" if unknown else totals


def usage_of(directory):
    """(requests, token totals or 'unknown') of one attempt."""
    answers = [m for m, _, _ in _answers(Path(directory)) if m.get("provider") == PROVIDER]
    return len(answers), _total(answers)


def _actual_model(message, served):
    """The model with evidence behind it: the model field the guard saw on the wire for this answer, else the
    `responseModel` OMP copied from a response, else unknown. Never `message.model`: OMP 19.4.7 fills that with the
    model it asked for, also when the answer named none."""
    name = served.get(message.get("responseId"))
    if name is None and not message.get("errorStatus") and message.get("stopReason") not in ("error", "aborted"):
        name = message.get("responseModel")
    return name if isinstance(name, str) and re.fullmatch(MODEL_ID, name) else "unknown"


def settle(directory):
    """Append what the attempt used since it was last settled, and one span per appended row. The ledger itself says
    what is already counted, so repeating or settling a running attempt never counts a request twice. -> new rows."""
    directory = Path(directory)
    meta = _meta(directory)
    with open(directory / "settle.lock", "a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        counted, reported = set(), set()
        try:
            with open(common.ledger_path(), encoding="utf-8", errors="replace") as handle:
                for row in ledger.jsonl_records(handle):
                    if row.get("provider") == PROVIDER and row.get("infistar_attempt") == directory.name:
                        counted.update(row.get("answers") or ())
                        reported.update(row.get("flags") or ())
        except FileNotFoundError:
            pass
        served, groups = _served(directory), {}
        for message, _, ident in _answers(directory):
            if message.get("provider") == PROVIDER and ident not in counted:
                groups.setdefault(_actual_model(message, served), []).append((ident, message))
        flags = sorted({"infistar_%s" % status for status, _ in failures(directory, in_flight=False)} - reported)
        if flags and not groups:
            groups["unknown"] = []          # a failed request without an answer may still have been charged
        rows = []
        for number, (model, answers) in enumerate(sorted(groups.items())):
            row = _usage_row(directory, meta, model, answers, flags if number == 0 else [])
            try:
                ledger.append_record(row)
            except ledger.DuplicateRunError:
                continue
            _span(meta, row)
            rows.append(row)
        return rows


def _usage_row(directory, meta, model, answers, flags):
    idents = [ident for ident, _ in answers]
    usage = _total([message for _, message in answers])
    known = isinstance(usage, dict)
    if model != "unknown" and routing.model_name(model) != routing.model_name(meta.get("model") or ""):
        flags = sorted(flags + ["infistar_model_mismatch"])
    return dict(event_type="update", ts=datetime.now(timezone.utc).isoformat(), company=PROFILE,
                run_id=str(uuid.uuid5(uuid.NAMESPACE_URL, json.dumps([directory.name, model, idents, flags]))),
                dispatch=meta.get("dispatch"), item=meta.get("item"), task=str(meta.get("task") or "unknown"),
                role=meta.get("role") or "unknown", provider=PROVIDER, attempt=meta.get("attempt") or 1,
                model_requested=meta.get("requested") or "unknown", model_actual=model,
                infistar_attempt=directory.name, answers=idents, tokens=usage if known else None,
                usage="reported" if known else "unknown", requests=len(answers),
                outcome="failed" if any(f != "infistar_model_mismatch" for f in flags) else "pending", flags=flags)


def _span(meta, row):
    usage = row["tokens"]
    attributes = {"gen_ai.provider.name": PROVIDER, "gen_ai.request.model": meta.get("model"),
                  "conductor.task": meta.get("task"), "conductor.dispatch": meta.get("dispatch"),
                  "conductor.ledger.status": "usage_reported" if usage else "usage_unknown",
                  "conductor.requests": row["requests"]}
    if row["model_actual"] != "unknown":
        attributes["gen_ai.response.model"] = row["model_actual"]
    if usage:
        attributes.update({"gen_ai.usage.input_tokens": usage["input"], "gen_ai.usage.output_tokens": usage["output"],
                           "gen_ai.usage.cache_read.input_tokens": usage["cacheRead"],
                           "gen_ai.usage.cache_write.input_tokens": usage["cacheWrite"]})
    otel.emit_span("conductor.ledger", attributes, profile=PROFILE, status="error" if row["outcome"] == "failed" else "ok")


# ---------------------------------------------------------------- CLI

def main(argv=None):
    from . import quota
    parser = argparse.ArgumentParser(prog="infistar-check", description="Local checks for the Infistar tier. "
                                     "No command here contacts Infistar or reads the key.")
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("status", help="mapped models, key item, omp version, park and held tasks")
    one = sub.add_parser("settle", help="write ledger/OTel usage not yet recorded for each attempt")
    one.add_argument("--dispatch", help="only the attempts of this Orca dispatch id")
    free = sub.add_parser("release", help="a person's decision: unpark, or allow one held task again")
    free.add_argument("--task")
    ask = sub.add_parser("held", help="what an attempt's guard asks before each request: prints clear (exit 0), "
                         "else infistar_parked or infistar_task_hold (exit 1)")
    ask.add_argument("--task")
    ask.add_argument("--state", help="the Infistar state directory (default ~/.conductor/infistar)")
    args = parser.parse_args(argv)
    if args.command == "held":
        try:
            reason = blocked(args.task, args.state)
        except (OSError, ValueError) as exc:          # cannot tell: held
            print(f"infistar-check: {exc}", file=sys.stderr)
            return 1
        print(reason or "clear")
        return 1 if reason else 0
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
                for row in settle(directory):
                    print(json.dumps(row, ensure_ascii=False))
            except (OSError, ValueError, ledger.LedgerError) as exc:
                print(f"infistar-check: {directory.name}: {exc}", file=sys.stderr)
                return 2
        return 0
    release(args.task)
    print(json.dumps({"released": args.task or "park"}))
    return 0
