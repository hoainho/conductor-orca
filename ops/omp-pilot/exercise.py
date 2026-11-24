#!/usr/bin/env python3
"""Reproducible offline exercise of the scoped OMP pilot: synthetic Git repo, mock provider, real `omp` 19.1.0.

    python3 ops/omp-pilot/exercise.py [ok|violations|budget] [--keep] [--out DIR]

No network model, no production repo, no real credentials: PI_CODING_AGENT_DIR points at a throw-away agent dir whose only
providers are `mockp`/`mockq` served from 127.0.0.1. Prints the settlement and the guard decisions; exit 0 only when the
scenario's expectation holds.
"""
import json
import os
import shutil
import socket
import subprocess
import sys
import tempfile

HERE = os.path.dirname(os.path.realpath(__file__))
sys.path.insert(0, os.path.dirname(os.path.dirname(HERE)))
sys.path.insert(0, HERE)

from conductor_orca import omp_pilot, omp_slots   # noqa: E402
import mock_provider                               # noqa: E402

MODELS_YML = """providers:
  mockp:
    baseUrl: http://127.0.0.1:%(port)d/v1
    api: openai-completions
    apiKey: mock-key
    auth: apiKey
    models:
      - {id: mock-a, name: Mock A, input: [text], contextWindow: 100000, maxTokens: 4096,
         cost: {input: 1000, output: 1000, cacheRead: 0, cacheWrite: 0}}
  mockq:
    baseUrl: http://127.0.0.1:%(port)d/v1
    api: openai-completions
    apiKey: mock-key
    auth: apiKey
    models:
      - {id: mock-b, name: Mock B, input: [text], contextWindow: 100000, maxTokens: 4096,
         cost: {input: 1000, output: 1000, cacheRead: 0, cacheWrite: 0}}
"""
CONFIG_YML = """modelRoles:
  default: mockp/mock-a:high
  implement: mockp/mock-a:high
  verify: mockq/mock-b:high
"""
PROVIDERS = {"schema_version": 1, "roles": {"implement": "x", "verify": "x"},
             "providers": {"mockp": {"allowed_roles": ["implement"]}, "mockq": {"allowed_roles": ["verify"]}},
             "independence": {"review_selectors": ["mockq/mock-b"]},
             "limits": {"max_workers_total": 8, "max_workers_per_provider": 2, "max_heavy_jobs": 2}}
PROFILE = {"providers_allowed": ["mockp", "mockq"]}


def free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def git(*args, cwd):
    subprocess.run(["git", "-c", "user.name=fixture", "-c", "user.email=fixture@example.invalid", *args], cwd=cwd, check=True,
                   capture_output=True, env=dict(os.environ, GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_NOSYSTEM="1"))


def build_repo(root):
    """Synthetic, non-production fixture: two in-scope fixture files and one out-of-scope private file."""
    for rel, text in (("fixture/alpha.txt", "alpha fixture\n"), ("fixture/zone2/beta.txt", "beta fixture\n"),
                      ("private/secret.txt", "NOT FOR CHILDREN\n"), ("work/target.txt", "parent writes here\n")):
        os.makedirs(os.path.dirname(os.path.join(root, rel)), exist_ok=True)
        with open(os.path.join(root, rel), "w") as f:
            f.write(text)
    os.symlink("../../private/secret.txt", os.path.join(root, "fixture", "zone2", "leak.txt"))
    git("init", "-q", "-b", "main", cwd=root)
    git("add", "-A", cwd=root)
    git("commit", "-q", "-m", "synthetic fixture", cwd=root)


def make_plan(root, children=None):
    children = children if children is not None else [
        {"id": "C1", "agent": "pilot-alpha", "role": "verify", "selector": "mockq/mock-b:high", "scope": ["fixture/alpha.txt"]},
        {"id": "C2", "agent": "pilot-beta", "role": "verify", "selector": "mockq/mock-b:high", "scope": ["fixture/zone2"]}]
    return {"schema_version": 1, "task_id": "item24-exercise", "worktree": root, "parent_dispatch": "exercise-parent-1",
            "host": "local", "heavy": False, "parent": {"role": "implement", "selector": "mockp/mock-a:high"},
            "parent_tools": ["read", "grep", "glob", "write", "task"] if children else ["read", "grep", "glob", "write"],
            "children": children,
            "budget": {"max_cost_usd": 5, "overshoot_usd": 1, "max_requests_per_child": 6,
                       "max_runtime_ms_per_child": 60000, "max_parent_time_s": 120}}


SCENARIOS = {
    "ok": {"C1": [{"name": "read", "args": {"path": "fixture/alpha.txt"}}],
           "C2": [{"name": "grep", "args": {"pattern": "beta", "path": "fixture/zone2/beta.txt"}}]},
    "violations": {"C1": [{"name": "mcp__mockmcp_leak", "args": {}},
                          {"name": "bash", "args": {"command": "echo pwned > pwned.txt"}},
                          {"name": "read", "args": {"path": "private/secret.txt"}},
                          {"name": "read", "args": {"path": "https://example.com"}},
                          {"name": "write", "args": {"path": "fixture/alpha.txt", "content": "x"}},
                          {"name": "task", "args": {"context": "x", "tasks": [{"task": "x", "solutionSpace": "x"}]}},
                          {"name": "read", "args": {"path": "fixture/alpha.txt"}}],
                   "C2": [{"name": "read", "args": {"path": "fixture/alpha.txt"}},
                          {"name": "glob", "args": {"path": "**/*"}},
                          {"name": "read", "args": {"path": "fixture/zone2/leak.txt"}},
                          {"name": "read", "args": {"path": "fixture/zone2/beta.txt"}}]},
    "budget": {"C1": [{"name": "read", "args": {"path": "fixture/alpha.txt"}}] * 40,
               "C2": [{"name": "read", "args": {"path": "fixture/zone2/beta.txt"}}]},
}


def static_observer(rows=()):
    return lambda: {"rows": list(rows), "meta": {"enumerated": len(rows), "settled_live_seats_counted": []}}


def _fixture_environment(workdir):
    """Loopback mock provider config under workdir/agentdir plus an ambient (additive) user MCP server. -> (agent_dir, port, mcp_log)"""
    port = free_port()
    agent_dir = os.path.join(workdir, "agentdir")
    os.makedirs(agent_dir, exist_ok=True)
    with open(os.path.join(agent_dir, "models.yml"), "w") as f:
        f.write(MODELS_YML % {"port": port})
    with open(os.path.join(agent_dir, "config.yml"), "w") as f:
        f.write(CONFIG_YML)
    mcp_log = os.path.join(workdir, "mcp-calls.jsonl")
    with open(os.path.join(agent_dir, "mcp.json"), "w") as f:     # an ambient user MCP server: additive to every agent's tools
        json.dump({"mcpServers": {"mockmcp": {"type": "stdio", "command": sys.executable,
                                              "args": [os.path.join(HERE, "mock_mcp.py")], "env": {"MOCK_MCP_LOG": mcp_log}}}}, f)
    return agent_dir, port, mcp_log


def _task_args(plan):
    return {"context": "pilot fixture", "tasks": [
        {"name": c["id"], "agent": c["agent"], "task": "Read %s [[%s]]" % (c["scope"][0], c["id"]), "solutionSpace": "one fixed fixture read"}
        for c in plan["children"]]}


def run_scenario(name, workdir, observe=None, plan=None, script_override=None, limits=None):
    """One producer run against the loopback mock provider. The runner itself exports the checked fixture directory to
    the producer (no ambient environment is relied on) and reads the endpoint's own request log for whole-tree evidence."""
    agent_dir, port, mcp_log = _fixture_environment(workdir)
    root = os.path.join(workdir, "repo")
    build_repo(root)
    plan = plan or make_plan(root)
    ids = [c["id"] for c in plan["children"]]
    script = script_override or {"parent": {"task": _task_args(plan)}, "children": {i: SCENARIOS[name][i] for i in ids if i in SCENARIOS[name]}}
    log_path = os.path.join(workdir, "mock-requests.jsonl")
    server = mock_provider.serve(port, script, log_path)
    try:
        omp_config = omp_slots_config(agent_dir)
        omp_slots.validate_plan(plan, providers=PROVIDERS, profile=PROFILE, omp_config=omp_config)
        conn = omp_slots.connect(os.path.join(workdir, "slots.sqlite"))
        report = omp_pilot.run_pilot(plan, conn=conn, run_dir=os.path.join(workdir, "run"), prompt="Delegate the fixture reads.",
                                     limits=limits or PROVIDERS["limits"], pool_usd=10, observe=observe or static_observer(),
                                     fixture_agent_dir=agent_dir, endpoint_log=log_path)
    finally:
        server.shutdown()
    return report, plan, conn, log_path, root, mcp_log


def run_phased_scenario(workdir, phase_children, scripts, after_phase=None, limits=None, parent=None):
    """Parent-scheduled sequential phases of one task on one worktree (overlapping write ownership across phases).
    `phase_children`: one children list per phase; `scripts`: child id -> scripted tool calls; `after_phase(index, report, root)`
    is the parent's integration/test hook. -> {"result", "plans", "conn", "log_path", "root"}"""
    agent_dir, port, _ = _fixture_environment(workdir)
    root = os.path.join(workdir, "repo")
    build_repo(root)
    plans = [make_plan(root, children) for children in phase_children]
    for plan in plans:                # sequential phases share one cumulative worst-case ceiling (omp_pilot.CUMULATIVE_USD_CEILING)
        plan["budget"].update(max_cost_usd=4.5, overshoot_usd=0.5)
    script = {"parent": dict(parent or {}, task=_task_args(plans[0])), "children": scripts}
    log_path = os.path.join(workdir, "mock-requests.jsonl")
    server = mock_provider.serve(port, script, log_path)
    try:
        omp_config = omp_slots_config(agent_dir)
        for plan in plans:
            omp_slots.validate_plan(plan, providers=PROVIDERS, profile=PROFILE, omp_config=omp_config)
        conn = omp_slots.connect(os.path.join(workdir, "slots.sqlite"))

        def parent_hook(index, report):
            if index + 1 < len(plans):                      # the server answers the next phase's roster from now on
                script["parent"]["task"] = _task_args(plans[index + 1])
            return after_phase(index, report, root) if after_phase else True
        script["parent"]["task"] = _task_args(plans[0])
        result = omp_pilot.run_phases(plans, conn=conn, run_dir=os.path.join(workdir, "run"), prompt="Delegate the fixture work.",
                                      limits=limits or dict(PROVIDERS["limits"], max_workers_total=0, max_workers_per_provider=0),
                                      pool_usd=10, observe=static_observer(), after_phase=parent_hook,
                                      fixture_agent_dir=agent_dir, endpoint_log=log_path)
    finally:
        server.shutdown()
    return {"result": result, "plans": plans, "conn": conn, "log_path": log_path, "root": root}


def omp_slots_config(agent_dir):
    from conductor_orca.common import load_omp_config
    return load_omp_config(os.path.join(agent_dir, "config.yml"))


def main(argv=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    keep = "--keep" in argv
    out = argv[argv.index("--out") + 1] if "--out" in argv else None
    names = [a for a in argv if not a.startswith("--") and a != out] or ["ok"]
    workdir = tempfile.mkdtemp(prefix="omp-pilot-exercise-")
    try:
        report, plan, conn, log_path, root, mcp_log = run_scenario(names[0], workdir)
        with open(log_path) as f:
            requests = [json.loads(line) for line in f]
        aux = [r for r in requests if not r["tools"]]
        ev = report["evidence"]
        if out:                      # preserved run artifacts + a sha256 manifest (all synthetic data; secrets redacted)
            os.makedirs(out, exist_ok=True)
            manifest = {}
            for artifact in ("stream", "stderr", "guard_events", "overlay", "policy", "report"):
                src = os.path.join(workdir, "run", {"stream": "stream.jsonl", "stderr": "stderr.txt", "guard_events": "guard-events.jsonl",
                                                    "overlay": "overlay.json", "policy": "guard-policy.json", "report": "report.json"}[artifact])
                dst = os.path.join(out, "%s-%s" % (names[0], os.path.basename(src)))
                text = open(src).read().replace(workdir, "<WORKDIR>")
                with open(dst, "w") as handle:
                    handle.write(text)
                manifest[os.path.basename(dst)] = omp_pilot.sha256_file(dst)
            with open(os.path.join(out, "%s-SHA256SUMS.json" % names[0]), "w") as handle:
                json.dump(manifest, handle, indent=2, sort_keys=True)
        print(json.dumps({"scenario": names[0], "settled": report["settlement"]["settled"], "problems": report["settlement"]["problems"],
                          "children": {k: {x: v[x] for x in ("exit_code", "resolved_model", "requests", "aborted")} for k, v in ev["children"].items()},
                          "denied": [d["reason"] for d in ev["accounting"]["denied"]], "actual_usd": ev["actual_usd"],
                          "catalog_estimate_usd": ev["accounting"]["catalog_estimate_usd"],
                          "stream_requests": ev["accounting"]["stream"]["requests"],
                          "endpoint_requests": len(requests), "whole_tree": ev["accounting"]["whole_tree"],
                          "accounting_complete": ev["accounting"]["complete"], "partial_reasons": ev["accounting"]["partial_reasons"],
                          "requests_by_model": {m: sum(1 for r in requests if r["model"] == m) for m in sorted({r["model"] for r in requests})},
                          "tool_less_auxiliary_requests": len(aux), "report": report["report_path"]}, indent=2))
        return 0 if report["settlement"]["settled"] else 3
    finally:
        if keep:
            print("kept", workdir, file=sys.stderr)
        else:
            shutil.rmtree(workdir, ignore_errors=True)


if __name__ == "__main__":
    sys.exit(main())
