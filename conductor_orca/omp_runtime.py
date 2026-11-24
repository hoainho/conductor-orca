"""What OMP will actually read for a worker: the effective settings at the launch target, not the toolkit's OMP_CONFIG.

Installed OMP (checked read-only against `omp config list --json` / `--scope project`) layers a project file at
`<cwd>/.omp/config.yml` over the global `<agent dir>/config.yml`: only the exact launch directory counts, a parent or
child directory does not, and `--config`/`--profile` cannot be passed through `orca worker-start`. So the one supported,
scoped, per-target source is that project file, provisioned from the version-pinned staged policy file
`omp-scope.json`. A role listed in `enforce_roles` is admitted only when OMP itself reports the staged values at the
target. A target that does not exist yet (`new-child`/`new-top-level`) can only be governed by the global layer, and is
refused when the repository tracks its own `.omp/config.yml` (it would override unseen)."""
import hashlib
import json
import os
import re
import subprocess
import tempfile

from .common import selectors_of

SCOPE_FILE = "omp-scope.json"
_VERSION = re.compile(r"omp/(\d+\.\d+\.\d+\S*)")


class OmpRuntimeError(Exception):
    def __init__(self, code, message, **detail):
        super().__init__(message)
        self.code, self.message, self.detail = code, message, detail


def omp_bin():
    return os.environ.get("OMP", "omp")


def _run(args, cwd=None):
    try:
        done = subprocess.run([omp_bin()] + args, cwd=cwd, capture_output=True, text=True, timeout=60)
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise OmpRuntimeError("omp_runtime_unprovable", "omp %s failed: %s" % (" ".join(args), exc))
    if done.returncode:
        raise OmpRuntimeError("omp_runtime_unprovable", "omp %s exited %d: %s" % (" ".join(args), done.returncode, (done.stderr or done.stdout).strip()[:200]))
    return done.stdout


def version():
    found = _VERSION.search(_run(["--version"]))
    if not found:
        raise OmpRuntimeError("omp_runtime_unprovable", "omp --version did not report omp/<semver>")
    return found.group(1)


def _values(text, what):
    try:
        data = json.loads(text)
    except ValueError as exc:
        raise OmpRuntimeError("omp_runtime_unprovable", "%s returned invalid JSON: %s" % (what, exc))
    if not isinstance(data, dict):
        raise OmpRuntimeError("omp_runtime_unprovable", "%s did not return an object" % what)
    return {key: item.get("value") for key, item in data.items() if isinstance(item, dict) and "value" in item}


def effective(cwd):
    """{dotted key: value} OMP reports as in force for a session started in `cwd` (all layers merged)."""
    return _values(_run(["config", "list", "--json"], cwd), "omp config list")


def project_layer(cwd):
    """The keys only the project layer (`<cwd>/.omp`) sets, as written."""
    return _values(_run(["config", "list", "--scope", "project", "--json"], cwd), "omp config list --scope project")


def nested(flat):
    """Flat dotted keys -> the nested dict shape the picker and policy code read."""
    out = {}
    for key, value in flat.items():
        node = out
        parts = key.split(".")
        for part in parts[:-1]:
            node = node.setdefault(part, {})
        node[parts[-1]] = value
    return out


def flatten(overlay):
    """The overlay as the flat keys OMP reports; a record (modelRoles) is one key, nested sections are dotted."""
    out = {}
    for key, value in overlay.items():
        if key == "modelRoles" or not isinstance(value, dict):
            out[key] = value
        else:
            for sub, item in value.items():
                out["%s.%s" % (key, sub)] = item
    return out


def load_scope(policy_directory):
    """The staged scope file, or None when policy has none. Raises OmpRuntimeError when it is malformed."""
    path = os.path.join(policy_directory, SCOPE_FILE)
    if not os.path.isfile(path):
        return None
    try:
        with open(path, "rb") as f:
            raw = f.read()
        data = json.loads(raw)
    except (OSError, ValueError) as exc:
        raise OmpRuntimeError("policy_invalid", "%s cannot be read: %s" % (SCOPE_FILE, exc))
    roles = data.get("enforce_roles") if isinstance(data, dict) else None
    overlay = data.get("overlay") if isinstance(data, dict) else None
    if (not isinstance(data, dict) or data.get("schema_version") != 1 or not isinstance(data.get("omp_version"), str)
            or not isinstance(roles, list) or not roles or not all(isinstance(r, str) for r in roles)
            or not isinstance(overlay, dict) or not isinstance((overlay.get("modelRoles")), dict)):
        raise OmpRuntimeError("policy_invalid", "%s must carry schema_version 1, omp_version, enforce_roles and overlay.modelRoles" % SCOPE_FILE)
    for role in roles:
        if role not in overlay["modelRoles"] or len(selectors_of(overlay["modelRoles"][role])) != 1:
            raise OmpRuntimeError("policy_invalid", "%s: enforced role %s needs exactly one selector in overlay.modelRoles" % (SCOPE_FILE, role))
    retry = overlay.get("retry") or {}
    if any(retry.get(k) is not False for k in ("modelFallback", "usageAwareFallback", "rateLimitWalksChain")):
        raise OmpRuntimeError("policy_invalid", "%s: overlay.retry must switch modelFallback, usageAwareFallback and rateLimitWalksChain off" % SCOPE_FILE)
    return dict(data, sha256=hashlib.sha256(raw).hexdigest())


def render(scope):
    import yaml
    return yaml.safe_dump(scope["overlay"], sort_keys=True, default_flow_style=False)


def provision(scope, worktree, replace=False):
    """Write the staged overlay as the target's project file. Refuses to overwrite a different file unless `replace`."""
    path = os.path.join(worktree, ".omp", "config.yml")
    text = render(scope)
    if os.path.exists(path):
        with open(path) as f:
            if f.read() == text:
                return {"path": path, "written": False}
        if not replace:
            raise OmpRuntimeError("omp_scope_mismatch", "%s already exists and differs from the staged overlay; pass --replace after reading it" % path)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    fd, temporary = tempfile.mkstemp(prefix=".config-", dir=os.path.dirname(path), text=True)
    with os.fdopen(fd, "w") as f:
        f.write(text)
    os.replace(temporary, path)
    return {"path": path, "written": True}


def tracked_project_config(repo, ref):
    """Does the repository commit its own project OMP config at `ref`? Then a new worktree would carry it unseen."""
    done = subprocess.run(["git", "-C", repo, "cat-file", "-e", "%s:.omp/config.yml" % (ref or "HEAD")], capture_output=True, text=True)
    return done.returncode == 0


def resolve(role, policy_directory, kind, path, repo=None, ref=None):
    """Effective OMP settings for a launch, with the proof that goes in the receipt.

    kind 'existing': `path` is the worktree OMP will start in. kind 'new': the worktree does not exist yet, so only
    the global layer can be read, and a committed project config in `repo` makes the answer unprovable.
    Returns {'config': nested dict, 'evidence': dict}. Raises OmpRuntimeError (code is the refusal code)."""
    scope = load_scope(policy_directory)
    enforced = bool(scope) and role in scope["enforce_roles"]
    if kind == "new":
        if repo and tracked_project_config(repo, ref):
            raise OmpRuntimeError("omp_runtime_unprovable", "repository tracks .omp/config.yml; a new worktree would carry it, and it cannot be read before the worktree exists")
        if enforced:
            raise OmpRuntimeError("omp_runtime_unprovable", "role %s is pinned to a scoped runtime profile, which exists only in a provisioned existing worktree: create the worktree, run `bin/admit omp-scope provision`, then dispatch with --worktree path:<it>" % role)
        with tempfile.TemporaryDirectory() as empty:
            flat = effective(empty)
        layer, source = {}, "global"
    else:
        flat, layer = effective(path), project_layer(path)
        source = "project-layer" if layer else "global"
        if scope and layer:
            want = flatten(scope["overlay"])
            differ = sorted(k for k in set(layer) | set(want) if layer.get(k) != want.get(k))
            if differ:
                raise OmpRuntimeError("omp_scope_mismatch", "the project layer at %s is not the staged overlay (differs: %s)" % (path, differ))
            if version() != scope["omp_version"]:
                raise OmpRuntimeError("omp_version_mismatch", "staged overlay is pinned to omp %s; installed is %s" % (scope["omp_version"], version()))
        if enforced:
            want = flatten(scope["overlay"])
            roles = flat.get("modelRoles") if isinstance(flat.get("modelRoles"), dict) else {}
            bad = sorted(k for k in want if (k != "modelRoles" and flat.get(k) != want[k])
                         or (k == "modelRoles" and any(roles.get(r) != v for r, v in want[k].items())))
            if bad or not layer:
                raise OmpRuntimeError("omp_scope_unproven", "role %s requires the staged scoped profile at the launch worktree; OMP reports otherwise for %s (not provisioned or overridden)" % (role, bad or sorted(want)))
    evidence = {"cwd": path if kind == "existing" else None, "source": source, "layers": "project .omp/config.yml over global agent config.yml",
                "omp_version": version(), "project_layer_keys": sorted(layer),
                "project_layer_sha256": hashlib.sha256(json.dumps(layer, sort_keys=True).encode()).hexdigest() if layer else None,
                "staged_scope_sha256": scope["sha256"] if scope else None,
                "role_route": flat.get("modelRoles", {}).get(role) if isinstance(flat.get("modelRoles"), dict) else None,
                "fallback_flags": {k: flat.get("retry." + k) for k in ("modelFallback", "usageAwareFallback", "rateLimitWalksChain")}}
    return {"config": nested(flat), "evidence": evidence}
