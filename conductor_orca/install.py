"""Project-local installer and readiness detector (stdlib only).

Writes only inside one git work-tree root chosen by the caller: `<target>/.conductor-orca/` (wrappers + manifest)
and, with --with-omp-rules, symlinks under `<target>/.omp/rules/`. It never touches HOME, policy, omp config, git
config/hooks, accounts, PATH or telemetry settings. Every path it owns is recorded in the manifest
(schemas/install-manifest.schema.json); uninstall removes only entries that still match what was written.

Exit codes: 0 ok, 1 verification/--require failed, 2 refused (unsafe target or conflict, nothing written),
3 missing prerequisite or unreadable input, 4 partial uninstall (modified entries kept), 64 usage error.
"""
import argparse
import hashlib
import json
import os
import pwd
import shlex
import shutil
import subprocess
import sys
import tempfile
import urllib.request

from .common import load_omp_config, omp_config_path, policy_dir
from .policy import check_policy
from .schema import SCHEMA_VERSION, validate

ROOT = os.path.dirname(os.path.dirname(os.path.realpath(__file__)))
MARK = ".conductor-orca"
MANIFEST = MARK + "/manifest.json"
# Gates and logs only. install-pre-push (writes hooks), new-profile (writes policy) and ledger-span (telemetry
# ingestion) stay explicit, separately approved actions and get no wrapper.
TOOLS = ("policy-check", "pick", "alias-guard", "report-check", "context-pack", "jev-ask", "ledger-append")
PROTECTED_HOME_DIRS = (".ssh", ".gnupg", ".aws", ".omp", ".orca", ".claude", ".codex", ".conductor",
                       ".nano-brain", ".config", ".local", ".cache", "Library")
PROTECTED_ABS = ("/System", "/usr", "/bin", "/sbin", "/etc", "/private/etc", "/Library", "/Applications", "/opt")
LEVELS = ("available", "configured", "usable", "proven")
PHOENIX = "http://127.0.0.1:6006"


class Refused(Exception):
    exit_code = 2


class Missing(Exception):
    exit_code = 3


class Usage(argparse.ArgumentParser):
    def error(self, message):
        self.print_usage(sys.stderr)
        sys.stderr.write("%s: error: %s\n" % (self.prog, message))
        sys.exit(64)


# ---------------------------------------------------------------- helpers

def _run(cmd, cwd=None, env=None, timeout=20):
    try:
        r = subprocess.run(cmd, cwd=cwd, env=env, capture_output=True, text=True, timeout=timeout)
    except (OSError, subprocess.TimeoutExpired) as exc:
        return None, str(exc)
    return r.returncode, (r.stdout or "") + (r.stderr or "")


def _json(text):
    try:
        return json.loads(text)
    except ValueError:
        return None


def _within(path, base):
    return path == base or path.startswith(base.rstrip(os.sep) + os.sep)


def _sha(data):
    return hashlib.sha256(data).hexdigest()


def _homes():
    homes = {os.path.realpath(os.path.expanduser("~"))}
    try:
        homes.add(os.path.realpath(pwd.getpwuid(os.getuid()).pw_dir))
    except KeyError:
        pass
    return homes


def _toolkit():
    rc, head = _run(["git", "-C", ROOT, "rev-parse", "HEAD"])
    if rc != 0:
        raise Missing("toolkit at %s is not a git checkout; cannot record its commit" % ROOT)
    rc, status = _run(["git", "-C", ROOT, "status", "--porcelain"])
    return {"root": ROOT, "commit": head.strip(), "dirty": bool(status.strip())}


def _inputs(args):
    return {"policy_dir": os.path.abspath(args.policy_dir or policy_dir()),
            "omp_config": os.path.abspath(args.omp_config or omp_config_path())}


# ---------------------------------------------------------------- prerequisites and target safety

def check_prerequisites(inputs):
    """Raise Missing naming every unmet prerequisite; read-only."""
    problems = []
    if sys.version_info < (3, 8):
        problems.append("python >= 3.8 required (tested on 3.12), found %s" % sys.version.split()[0])
    try:
        import yaml  # noqa: F401
        have_yaml = True
    except ImportError:
        have_yaml = False
        problems.append("PyYAML is not importable (pip install pyyaml, in a venv you own)")
    if shutil.which("git") is None:
        problems.append("git is not on PATH")
    for name in ("providers.json", "aliases.json"):
        path = os.path.join(inputs["policy_dir"], name)
        if not os.path.isfile(path):
            problems.append("policy input missing: %s (set --policy-dir or POLICY_DIR)" % path)
    if not os.path.isfile(inputs["omp_config"]):
        problems.append("omp config missing: %s (set --omp-config or OMP_CONFIG)" % inputs["omp_config"])
    elif have_yaml:
        try:
            if not isinstance(load_omp_config(inputs["omp_config"]).get("modelRoles"), dict):
                problems.append("omp config has no modelRoles object: %s" % inputs["omp_config"])
        except Exception as exc:  # unreadable YAML
            problems.append("omp config unreadable: %s" % exc)
    if problems:
        raise Missing("; ".join(problems))


def resolve_target(path, inputs):
    """Real path of a safe target (existing git work-tree root), else Refused. Never creates anything."""
    if not path or not os.path.isdir(path):
        raise Refused("target must be an existing directory: %r" % path)
    real = os.path.realpath(path)
    homes = _homes()
    if real == os.sep:
        raise Refused("target is the filesystem root")
    for home in homes:
        if real == home or _within(home, real):
            raise Refused("target is HOME or one of its ancestors: %s" % real)
        for d in PROTECTED_HOME_DIRS:
            if _within(real, os.path.join(home, d)):
                raise Refused("target is inside protected user directory ~/%s" % d)
    for base in PROTECTED_ABS:
        if _within(real, base):
            raise Refused("target is inside system directory %s" % base)
    if _within(real, ROOT) or _within(ROOT, real):
        raise Refused("target overlaps the toolkit checkout %s" % ROOT)
    for key in ("policy_dir", "omp_config"):
        owned = os.path.realpath(inputs[key])
        if _within(owned, real) or _within(real, owned):
            raise Refused("target overlaps input %s (%s); installs never write into inputs" % (key, owned))
    rc, top = _run(["git", "-C", real, "rev-parse", "--show-toplevel"])
    if rc != 0 or os.path.realpath(top.strip()) != real:
        raise Refused("target must be the top level of a git work tree (git init first): %s" % real)
    return real


def _safe_join(target, rel):
    """Absolute path for a manifest-relative path; Refused if it escapes target or crosses a symlink."""
    if os.path.isabs(rel) or ".." in rel.split("/"):
        raise Refused("unsafe manifest path: %r" % rel)
    cur = target
    parts = rel.split("/")
    for i, part in enumerate(parts):
        cur = os.path.join(cur, part)
        if i < len(parts) - 1 and os.path.islink(cur):
            raise Refused("path crosses a symlink: %s" % os.path.relpath(cur, target))
    return os.path.join(target, *parts)


# ---------------------------------------------------------------- desired state

def _wrapper(tool, inputs):
    return ("#!/bin/sh\n"
            "# conductor-orca project-local wrapper; generated by bin/conductor-install. Do not edit.\n"
            'HERE=$(cd "$(dirname "$0")/.." && pwd -P)\n'
            ': "${POLICY_DIR:=%s}"\n'
            ': "${ALIASES_JSON:=$POLICY_DIR/aliases.json}"\n'
            ': "${OMP_CONFIG:=%s}"\n'
            ': "${ORCA_LEDGER:=$HERE/state/orca-ledger.jsonl}"\n'
            ': "${JEV_LOG:=$HERE/state/judge.log}"\n'
            ': "${CONDUCTOR_OTEL_LOG:=$HERE/state/otel.log}"\n'
            "export POLICY_DIR ALIASES_JSON OMP_CONFIG ORCA_LEDGER JEV_LOG CONDUCTOR_OTEL_LOG\n"
            "export PYTHONDONTWRITEBYTECODE=1\n"
            'exec %s "$@"\n') % (shlex.quote(inputs["policy_dir"]), shlex.quote(inputs["omp_config"]),
                                  shlex.quote(os.path.join(ROOT, "bin", tool)))


def desired_entries(inputs, with_omp_rules):
    ents = [{"path": MARK, "kind": "dir"}, {"path": MARK + "/bin", "kind": "dir"}]
    for tool in TOOLS:
        data = _wrapper(tool, inputs).encode()
        ents.append({"path": "%s/bin/%s" % (MARK, tool), "kind": "file", "sha256": _sha(data), "data": data})
    if with_omp_rules:
        ents += [{"path": ".omp", "kind": "dir"}, {"path": ".omp/rules", "kind": "dir"}]
        rules = os.path.join(ROOT, "rules", "ttsr")
        for name in sorted(os.listdir(rules)):
            if name.endswith(".md"):
                ents.append({"path": ".omp/rules/" + name, "kind": "symlink", "target": os.path.join(rules, name)})
    return ents


def _read_manifest(target):
    path = os.path.join(target, MANIFEST)
    if os.path.islink(path):
        raise Refused("manifest path is a symlink")
    if not os.path.exists(path):
        return None
    try:
        with open(path, encoding="utf-8") as f:
            value = json.load(f)
    except (OSError, ValueError) as exc:
        raise Refused("manifest unreadable (%s); inspect %s by hand" % (exc, path))
    errors = validate(value, "install-manifest")
    if errors:
        raise Refused("manifest invalid: %s" % "; ".join(errors[:3]))
    if os.path.realpath(value["target"]) != target:
        raise Refused("manifest belongs to %s, not %s" % (value["target"], target))
    for ent in value["entries"]:
        _safe_join(target, ent["path"])
    return value


def _write_manifest(target, manifest):
    path = os.path.join(target, MANIFEST)
    fd, tmp = tempfile.mkstemp(prefix=".manifest-", dir=os.path.dirname(path), text=True)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(manifest, f, indent=2, sort_keys=True)
            f.write("\n")
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, path)
    except BaseException:
        if os.path.exists(tmp):
            os.unlink(tmp)
        raise


def _state(path, kind):
    """(exists, matches-descriptor-fields) for one on-disk path."""
    if not os.path.lexists(path):
        return None
    if os.path.islink(path):
        return {"kind": "symlink", "target": os.readlink(path)}
    if os.path.isdir(path):
        return {"kind": "dir"}
    with open(path, "rb") as f:
        return {"kind": "file", "sha256": _sha(f.read())}


def _same(have, ent):
    return have is not None and have["kind"] == ent["kind"] and \
        all(have.get(k) == ent.get(k) for k in ("sha256", "target") if k in ent)


def plan_actions(target, desired, old):
    """[(entry, action)] with action in create|ok|update; raises Refused listing every conflict."""
    recorded = {e["path"]: e for e in (old or {}).get("entries", [])}
    actions, conflicts = [], []
    for ent in desired:
        path = _safe_join(target, ent["path"])
        have = _state(path, ent["kind"])
        prior = recorded.get(ent["path"])
        if have is None:
            actions.append((ent, "create"))
        elif ent["kind"] == "dir":
            if have["kind"] != "dir":
                conflicts.append("%s exists and is not a directory" % ent["path"])
            else:
                actions.append((ent, "ok"))
        elif prior is None:
            conflicts.append("%s exists and was not written by conductor-install" % ent["path"])
        elif not _same(have, prior):
            conflicts.append("%s was modified since install" % ent["path"])
        else:
            actions.append((ent, "ok" if _same(have, ent) else "update"))
    if conflicts:
        raise Refused("; ".join(conflicts))
    return actions


def _public(ent, created):
    out = {k: v for k, v in ent.items() if k != "data"}
    out["created"] = created
    return out


def _materialize(target, ent):
    path = _safe_join(target, ent["path"])
    if ent["kind"] == "dir":
        os.makedirs(path, exist_ok=True)
        return
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = os.path.join(os.path.dirname(path), ".tmp-%d-%s" % (os.getpid(), os.path.basename(path)))
    try:
        if ent["kind"] == "symlink":
            os.symlink(ent["target"], tmp)
        else:
            with open(tmp, "wb") as f:
                f.write(ent["data"])
            os.chmod(tmp, 0o755)
        os.replace(tmp, path)
    except BaseException:
        if os.path.lexists(tmp):
            os.unlink(tmp)
        raise


# ---------------------------------------------------------------- commands

def cmd_install(args, dry_run):
    inputs = _inputs(args)
    check_prerequisites(inputs)
    target = resolve_target(args.target, inputs)
    toolkit = _toolkit()
    old = _read_manifest(target)
    with_rules = args.with_omp_rules or bool(old and old["options"]["with_omp_rules"])
    desired = desired_entries(inputs, with_rules)
    actions = plan_actions(target, desired, old)
    old_created = {e["path"]: e.get("created", False) for e in (old or {}).get("entries", [])}
    wanted = {e["path"] for e, _ in actions}
    entries = [_public(e, old_created.get(e["path"], a == "create")) for e, a in actions]
    entries += [e for e in (old or {}).get("entries", []) if e["path"] not in wanted]  # options are additive
    manifest = {"schema_version": SCHEMA_VERSION, "status": "complete", "toolkit": toolkit, "target": target,
                "inputs": inputs, "options": {"with_omp_rules": with_rules}, "entries": entries}
    changed = any(a != "ok" for _, a in actions) or old is None or old["status"] != "complete" or \
        {k: old[k] for k in manifest} != manifest
    report = {"schema_version": 1, "command": "plan" if dry_run else "install", "target": target,
              "actions": [{"path": e["path"], "kind": e["kind"], "action": a} for e, a in actions],
              "manifest": os.path.join(target, MANIFEST)}
    if dry_run:
        report["verdict"] = "planned" if changed else "unchanged"
    elif not changed:
        report["verdict"] = "unchanged"
    else:
        _write_manifest_first(target, dict(manifest, status="pending"))
        for ent, action in actions:
            if action != "ok":
                _materialize(target, ent)
        _write_manifest(target, manifest)
        report["verdict"] = "installed"
    return report, 0


def _write_manifest_first(target, manifest):
    os.makedirs(os.path.join(target, MARK), exist_ok=True)
    _write_manifest(target, manifest)


def cmd_uninstall(args):
    inputs = _inputs(args)
    target = resolve_target(args.target, inputs)
    manifest = _read_manifest(target)
    report = {"schema_version": 1, "command": "uninstall", "target": target, "removed": [], "kept": []}
    if manifest is None:
        report["verdict"] = "not_installed"
        return report, 0
    entries = manifest["entries"]
    modified = []
    for ent in reversed([e for e in entries if e["kind"] != "dir"]):
        path = _safe_join(target, ent["path"])
        have = _state(path, ent["kind"])
        if have is None:
            report["removed"].append(ent["path"] + " (already absent)")
        elif _same(have, ent):
            os.unlink(path)
            report["removed"].append(ent["path"])
        else:
            modified.append(ent)
            report["kept"].append({"path": ent["path"], "reason": "modified since install"})
    if not modified:
        os.unlink(os.path.join(target, MANIFEST))
    for ent in sorted((e for e in entries if e["kind"] == "dir"), key=lambda e: -e["path"].count("/")):
        path = _safe_join(target, ent["path"])
        if not ent.get("created") or not os.path.isdir(path):
            continue
        try:
            os.rmdir(path)
            report["removed"].append(ent["path"] + "/")
        except OSError:
            report["kept"].append({"path": ent["path"] + "/", "reason": "not empty (user or state files)"})
    if modified:
        keep = modified + [e for e in entries if e["kind"] == "dir" and os.path.isdir(_safe_join(target, e["path"]))]
        _write_manifest(target, dict(manifest, entries=keep))
        report["verdict"] = "partial"
        return report, 4
    report["verdict"] = "uninstalled"
    return report, 0


def integrity(target):
    """[(name, ok, detail)] comparing disk with the manifest; read-only."""
    manifest = _read_manifest(target)
    if manifest is None:
        return None, [("manifest", False, "no %s" % MANIFEST)]
    out = [("manifest", manifest["status"] == "complete", "status=%s" % manifest["status"])]
    bad = []
    for ent in manifest["entries"]:
        have = _state(_safe_join(target, ent["path"]), ent["kind"])
        if not _same(have, ent):
            bad.append(ent["path"])
        elif ent["kind"] == "symlink" and not os.path.exists(os.path.join(target, ent["path"])):
            bad.append(ent["path"] + " (dangling)")
    out.append(("entries", not bad, "%d recorded, %s" % (len(manifest["entries"]), "all intact" if not bad else "bad: " + ", ".join(bad))))
    cur = _toolkit()
    out.append(("toolkit_commit", cur["commit"] == manifest["toolkit"]["commit"],
                "installed %s, checkout %s%s" % (manifest["toolkit"]["commit"][:12], cur["commit"][:12], " (dirty)" if cur["dirty"] else "")))
    return manifest, out


def smoke(bin_dir):
    """Run installed (or checkout) gates against bundled synthetic fixtures. Hermetic: temp state, no network."""
    fx = os.path.join(ROOT, "tests", "fixtures")
    tmp = tempfile.mkdtemp(prefix="conductor-orca-smoke-")
    pol = os.path.join(fx, "policy")
    env = dict(os.environ, POLICY_DIR=pol, ALIASES_JSON=os.path.join(pol, "aliases.json"),
               OMP_CONFIG=os.path.join(fx, "omp.yml"), CONDUCTOR=os.path.join(fx, "bin", "fake-conductor"),
               ORCA=os.path.join(fx, "bin", "fake-orca"), OMP=os.path.join(fx, "bin", "fake-omp"),
               ORCA_LEDGER=os.path.join(tmp, "ledger.jsonl"), JEV_LOG=os.path.join(tmp, "judge.log"),
               CONDUCTOR_OTEL_LOG=os.path.join(tmp, "otel.log"), PYTHONDONTWRITEBYTECODE="1")
    cases = [
        ("policy-check", ["--json"], 0, lambda j: j.get("verdict") == "pass", "fixture policy validates"),
        ("pick", ["personal", "implement", "--json"], 0,
         lambda j: j.get("selector") == "anthropic/claude-sonnet-5-5:high", "selects the best-quota allowed selector"),
        ("pick", ["personal", "review", "--json"], 2, None, "fails closed without --against"),
        ("report-check", [os.path.join(fx, "worker-report.json"), os.path.join(fx, "task-spec.yaml")], 0,
         lambda j: j.get("verdict") == "pass", "fixture report passes the evidence gate"),
        ("ledger-append", [os.path.join(fx, "ledger-record.json")], 0, None, "stamps and appends to a temp ledger"),
    ]
    out = []
    try:
        for tool, argv, want, check, what in cases:
            rc, text = _run([os.path.join(bin_dir, tool)] + argv, env=env)
            ok = rc == want and (check is None or bool(check(_json(text) or {})))
            out.append(("smoke:%s" % tool, ok, "%s (exit %s, want %s)" % (what, rc, want)))
        ledger = os.path.join(tmp, "ledger.jsonl")
        n = len(open(ledger).read().splitlines()) if os.path.exists(ledger) else 0
        out.append(("smoke:ledger-line", n == 1, "temp ledger has %d line(s)" % n))
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    return out


def cmd_verify(args):
    inputs = _inputs(args)
    target = resolve_target(args.target, inputs)
    manifest, checks = integrity(target)
    bin_dir = os.path.join(target, MARK, "bin") if manifest else os.path.join(ROOT, "bin")
    checks += smoke(bin_dir)
    if args.live:
        rc, text = _run([os.path.join(bin_dir, "policy-check"), "--json"])
        checks.append(("live:policy-check", rc == 0, "exit %s on %s" % (rc, inputs["policy_dir"])))
        if args.profile:
            rc, _ = _run([os.path.join(bin_dir, "pick"), args.profile, "implement", "--json"])
            checks.append(("live:pick", rc == 0, "exit %s for profile %s" % (rc, args.profile)))
            rc, _ = _run([os.path.join(bin_dir, "alias-guard"), args.profile, target])
            checks.append(("live:alias-guard", rc == 0, "exit %s for %s" % (rc, target)))
    if manifest and manifest["options"]["with_omp_rules"] and args.omp:
        rc, text = _run(["omp", "ttsr", "list", "--json"], cwd=target)
        names = {r.get("name"): r.get("path") for r in (_json(text) or []) if isinstance(r, dict)}
        want = [e["path"] for e in manifest["entries"] if e["path"].startswith(".omp/rules/")]
        got = [p for p in want if names.get(os.path.basename(p)[:-3]) and
               os.path.realpath(names[os.path.basename(p)[:-3]]) == os.path.realpath(os.path.join(ROOT, "rules", "ttsr", os.path.basename(p)))]
        checks.append(("omp:rules", rc == 0 and len(got) == len(want) > 0, "%d/%d project rules discovered by omp" % (len(got), len(want))))
    ok = all(c[1] for c in checks)
    report = {"schema_version": 1, "command": "verify", "target": target, "verdict": "pass" if ok else "fail",
              "checks": [{"name": n, "ok": o, "detail": d} for n, o, d in checks]}
    return report, 0 if ok else 1


# ---------------------------------------------------------------- detect

def _get(url):
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    try:
        with opener.open(url, timeout=2) as r:
            return r.status, r.read(2_000_000).decode("utf-8", "replace")
    except Exception as exc:
        return None, str(exc)


def _port_open(port):
    import socket
    try:
        with socket.create_connection(("127.0.0.1", port), timeout=1):
            return True
    except OSError:
        return False


def _dispatch(dispatch):
    if not dispatch:
        return None
    rc, text = _run(["orca", "orchestration", "worker-show", "--dispatch", dispatch, "--json", "--full"])
    return _json(text) if rc == 0 else None


def detect(args):
    inputs = _inputs(args)
    probe = args.probe
    target = os.path.realpath(args.target) if args.target else None
    skip = "skipped: needs --probe"
    comps = {}

    def comp(name, steps):
        """steps: {level: [(check, ok|None, detail)]}; level = highest with all checks ok and all lower complete."""
        reached, rows, blocked = "absent", [], False
        for level in LEVELS:
            for check, ok, detail in steps.get(level, []):
                rows.append({"level": level, "check": check, "ok": ok, "detail": detail})
                if ok is not True:
                    blocked = True
            if steps.get(level) and not blocked:
                reached = level
        comps[name] = {"level": reached, "checks": rows}

    # toolkit
    manifest, integ = (None, [("manifest", False, "no --target")]) if not target else integrity(target)
    try:
        tk = _toolkit()
        tk_av = [("checkout", True, "%s%s" % (tk["commit"][:12], " (dirty)" if tk["dirty"] else ""))]
    except Missing as exc:
        tk_av = [("checkout", False, str(exc))]
    try:
        check_prerequisites(inputs)
        tk_av.append(("prerequisites", True, "python, PyYAML, git, policy and omp config inputs present"))
    except Missing as exc:
        tk_av.append(("prerequisites", False, str(exc)))
    bindir = os.path.join(target, MARK, "bin") if manifest else os.path.join(ROOT, "bin")
    tk_use = [(n, o, d) for n, o, d in smoke(bindir)] if all(c[1] for c in tk_av) else [("smoke", None, "skipped: prerequisites unmet")]
    tk_proven = [("live:policy-check", None, skip)]
    if probe and manifest:
        rc, _ = _run([os.path.join(bindir, "policy-check"), "--json"])
        tk_proven = [("live:policy-check", rc == 0, "exit %s on %s" % (rc, inputs["policy_dir"]))]
    elif probe:
        tk_proven = [("live:policy-check", None, "skipped: not installed")]
    comp("toolkit", {"available": tk_av, "configured": [(n, o, d) for n, o, d in integ], "usable": tk_use, "proven": tk_proven})

    # policy (source of truth; no runtime to prove)
    pol_files = [os.path.isfile(os.path.join(inputs["policy_dir"], n)) for n in ("providers.json", "aliases.json")]
    pol = {"available": [("files", all(pol_files), inputs["policy_dir"])]}
    if all(pol_files) and os.path.isfile(inputs["omp_config"]):
        try:
            res = check_policy(inputs["policy_dir"], load_omp_config(inputs["omp_config"]))
            pol["configured"] = [("policy-check", res["verdict"] == "pass", "; ".join(e["message"] for e in res["errors"][:3]) or "pass")]
        except Exception as exc:
            pol["configured"] = [("policy-check", False, str(exc))]
    if args.profile and target:
        rc, _ = _run([os.path.join(bindir, "alias-guard"), args.profile, target]) if probe else (None, "")
        pol["usable"] = [("alias-guard", (rc == 0) if probe else None, ("exit %s for profile %s" % (rc, args.profile)) if probe else skip)]
    comp("policy", pol)

    # orca
    orca_bin = shutil.which("orca")
    rc, ver = _run(["orca", "--version"]) if orca_bin else (None, "orca not on PATH")
    inside = bool(os.environ.get("ORCA_TERMINAL_HANDLE") or os.environ.get("ORCA_AGENT_SESSION_ID"))
    orca = {"available": [("cli", rc == 0, ver.strip()[:80]), ("inside_orca_env", True, "yes" if inside else "no (informational)")]}
    status = wt = wl = ds = None
    if probe and rc == 0:
        c, t = _run(["orca", "status", "--json"])
        status = _json(t) if c == 0 else None
        reach = bool(status and status.get("ok") and status["result"]["runtime"].get("reachable"))
        orca["configured"] = [("runtime_reachable", reach, "orca status")]
        if reach and target:
            c, t = _run(["orca", "worktree", "current", "--json"], cwd=target)
            wt = _json(t)
            c2, t2 = _run(["orca", "orchestration", "worker-list", "--limit", "1", "--json"])
            wl = _json(t2)
            orca["usable"] = [("worktree_registered", bool(wt and wt.get("ok")), "orca worktree current for target"),
                              ("worker_api", bool(wl and wl.get("ok")), "orchestration worker-list (read-only)")]
        if reach:
            ds = _dispatch(args.dispatch)
            orca["proven"] = [("dispatch_recorded", bool(ds and ds.get("ok")) if args.dispatch else None,
                               "worker-show --dispatch %s" % args.dispatch if args.dispatch else "skipped: needs --dispatch")]
    else:
        orca["configured"] = [("runtime_reachable", None, skip)]
    comp("orca", orca)

    # omp adapter
    omp_bin = shutil.which("omp")
    rc, ver = _run(["omp", "--version"]) if omp_bin else (None, "omp not on PATH")
    roles = {}
    if os.path.isfile(inputs["omp_config"]):
        try:
            roles = load_omp_config(inputs["omp_config"]).get("modelRoles") or {}
        except Exception:
            roles = {}
    omp = {"available": [("cli", rc == 0, ver.strip()[:80])],
           "configured": [("modelRoles", isinstance(roles, dict) and "implement" in roles, "implement role %s" % ("set" if "implement" in roles else "missing"))]}
    if probe and rc == 0:
        c, t = _run(["omp", "ttsr", "list", "--json"], cwd=target or ROOT)
        omp["usable"] = [("ttsr_list", c == 0, "omp loads its rule set")]
        if manifest and manifest["options"]["with_omp_rules"]:
            names = {r.get("name") for r in (_json(t) or []) if isinstance(r, dict)}
            have = [e["path"] for e in manifest["entries"] if e["path"].startswith(".omp/rules/")]
            omp["usable"].append(("project_rules", all(os.path.basename(p)[:-3] in names for p in have) and bool(have), "%d installed rules discovered" % len(have)))
        eff = (((ds or {}).get("result") or {}).get("worker") or {}).get("startOptions", {}).get("launch", {}).get("effective", {})
        omp["proven"] = [("dispatch_agent_is_omp", (eff.get("agent") == "omp") if args.dispatch and ds else None,
                          ("orca worker-show effective.agent=%r model=%r" % (eff.get("agent"), eff.get("model"))) if args.dispatch and ds else "skipped: needs --dispatch with reachable Orca")]
    else:
        omp["usable"] = [("ttsr_list", None, skip)]
    comp("omp_adapter", omp)

    # phoenix (optional)
    compose = os.path.join(ROOT, "ops", "observability", "docker-compose.yml")
    dk = shutil.which("docker")
    phx = {"available": [("docker", bool(dk), dk or "docker not on PATH"), ("compose_file", os.path.isfile(compose), compose)]}
    if probe and dk:
        c, t = _run(["docker", "compose", "-f", compose, "ps", "-q"])
        phx["configured"] = [("containers_running", c == 0 and len(t.split()) >= 2, "docker compose ps (read-only)")]
        st, _ = _get(PHOENIX + "/healthz")
        phx["usable"] = [("phoenix_healthz", st == 200, PHOENIX + "/healthz"), ("collector_4318", _port_open(4318), "127.0.0.1:4318")]
        st, body = _get(PHOENIX + "/v1/projects")
        names = {p.get("name") for p in ((_json(body) or {}).get("data") or [])} if st == 200 else set()
        want = "conductor-" + (args.profile or "personal")
        phx["proven"] = [("project_present", want in names, "Phoenix lists project %s: Collector-to-Phoenix ingestion happened at some past time; freshness is not checked" % want)]
    else:
        phx["configured"] = [("containers_running", None, skip)]
    comp("phoenix", phx)

    return {"schema_version": 1, "command": "detect", "target": target, "probe": probe, "components": comps}


def _unmet(report, requires):
    out = []
    for item in requires:
        name, _, level = item.partition(":")
        have = report["components"].get(name, {}).get("level", "absent")
        order = ("absent",) + LEVELS
        if level not in LEVELS or name not in report["components"]:
            out.append("%s: unknown requirement" % item)
        elif order.index(have) < order.index(level):
            out.append("%s: have %s" % (item, have))
    return out


# ---------------------------------------------------------------- CLI

def main(argv=None):
    p = Usage(prog="conductor-install", description="Project-local conductor-orca installer. See docs/install.md.")
    sub = p.add_subparsers(dest="cmd", required=True, parser_class=Usage)

    def common(sp, target_required=True):
        sp.add_argument("--target", required=target_required, help="git work-tree root to install into")
        sp.add_argument("--policy-dir", help="policy directory (default POLICY_DIR or ~/.orca/bots/nho/policy)")
        sp.add_argument("--omp-config", help="omp config.yml (default OMP_CONFIG or ~/.omp/agent/config.yml)")

    for name, help_ in (("plan", "dry run: list every write, change nothing"), ("install", "apply; idempotent")):
        sp = sub.add_parser(name, help=help_)
        common(sp)
        sp.add_argument("--with-omp-rules", action="store_true", help="symlink rules/ttsr/*.md into <target>/.omp/rules")
    common(sub.add_parser("uninstall", help="remove only unmodified entries listed in the manifest"))
    sp = sub.add_parser("verify", help="manifest integrity + synthetic gate smoke test")
    common(sp)
    sp.add_argument("--live", action="store_true", help="also run policy-check (and pick/alias-guard with --profile) on live inputs")
    sp.add_argument("--profile")
    sp.add_argument("--omp", action="store_true", help="also run `omp ttsr list` (omp may populate its own cache under HOME)")
    sp = sub.add_parser("detect", help="available/configured/usable/proven per component")
    common(sp, target_required=False)
    sp.add_argument("--probe", action="store_true", help="run read-only probes (omp ttsr list, orca status/worktree/worker-list, docker ps, loopback GETs)")
    sp.add_argument("--profile", help="profile for alias-guard and Phoenix project name (default personal)")
    sp.add_argument("--dispatch", help="Orca dispatch id whose worker-show evidence proves the omp adapter")
    sp.add_argument("--require", action="append", default=[], metavar="COMPONENT:LEVEL")
    args = p.parse_args(argv)
    try:
        if args.cmd in ("plan", "install"):
            report, code = cmd_install(args, args.cmd == "plan")
        elif args.cmd == "uninstall":
            report, code = cmd_uninstall(args)
        elif args.cmd == "verify":
            report, code = cmd_verify(args)
        else:
            report = detect(args)
            unmet = _unmet(report, args.require)
            report["requirements_unmet"] = unmet
            code = 1 if unmet else 0
    except (Refused, Missing) as exc:
        report, code = {"schema_version": 1, "command": args.cmd, "verdict": "refused" if isinstance(exc, Refused) else "missing_prerequisite",
                        "error": str(exc)}, exc.exit_code
    print(json.dumps(report, indent=2))
    return code


if __name__ == "__main__":
    sys.exit(main())
