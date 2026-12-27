"""Deterministic identity, publication and destination checks."""
import json
import os
import re
import shlex
import subprocess
import sys
from dataclasses import dataclass
from urllib.parse import unquote

from .common import load_json, policy_dir
from .schema import validate

ZERO = "0" * 40
OID = re.compile(r"[0-9a-f]{40}")
SHARED_EMAIL = "nicknguyen@playpark.com"
SHARED_PROFILES = ("conductor", "playpark")


@dataclass(frozen=True)
class _PublishedBase:
    url: str
    ref: str
    sha: str


_CONDUCTOR_BASE = _PublishedBase(
    "https://github.com/hoainho/conductor-orca.git",
    "refs/heads/hoainho/conductor-v9",
    "496f672f49a5c36d78fcb5d941df43f65695aee8",
)
_ITEM_REPO = "minimac-monitoring/wip-azur-wordpress"
_ITEM_LOCAL_REPO = "id:75cbd68b-fad4-4b37-99f4-dda7296f76b3"
_ITEM_WORKTREE = "conductor-9add659c-e160-4e47-961f-2e197294ac1d"
_ITEM_BASE = _PublishedBase(
    "https://github.com/" + _ITEM_REPO + ".git",
    "refs/heads/branch/hoainho/" + _ITEM_WORKTREE,
    "f8212b5237cdb1032324faecc06fed526d34440a",
)
_ITEM_TARGET = "refs/heads/nick/azur-wp-472-fix1"
_ITEM_SCOPE = "zoey-feedback-1224/release-1226/"
_ITEM_URL_PATH = re.compile(r"[:/]" + re.escape(_ITEM_REPO) + r"(?:\.git)?/?\Z", re.IGNORECASE)


class ConfigError(Exception):
    pass


def aliases_path():
    return os.environ.get("ALIASES_JSON") or os.path.join(policy_dir(), "aliases.json")


def _read_command(args, cwd):
    try:
        r = subprocess.run(args, cwd=cwd, stdin=subprocess.DEVNULL, capture_output=True, timeout=15,
                           env=dict(os.environ, GIT_NO_REPLACE_OBJECTS="1",
                                    GIT_GRAFT_FILE=os.devnull, GIT_NO_LAZY_FETCH="1",
                                    GIT_TERMINAL_PROMPT="0", GH_PROMPT_DISABLED="1"))
    except (OSError, subprocess.TimeoutExpired):
        return 1, ""
    # Remove only the line terminator. Git's NUL-delimited records have no LF
    # terminator, and file/worktree names may contain whitespace or literal CRs.
    return r.returncode, os.fsdecode(r.stdout).removesuffix("\n")


def git(args, cwd=None):
    """Run a read-only git command; returns (rc, stdout)."""
    return _read_command(["git"] + args, cwd)


def _git_output(args, wt, error):
    rc, out = git(args, wt)
    if rc:
        raise ConfigError(error)
    return out


def load_aliases(path=None):
    path = path or aliases_path()
    try:
        return load_json(path)
    except (OSError, ValueError) as e:
        raise ConfigError("cannot read aliases.json (%s): %s" % (path, e)) from e


def global_email():
    rc, out = git(["config", "--global", "user.email"])
    return out if rc == 0 and out else None


def _alias_owners(data, effective_global):
    """Both runtime and policy-check use the same ownership rules."""
    profiles = data["profiles"]
    shared = "shared_git_emails" in data
    if shared:
        if any(profiles.get(p, {}).get("git_emails") != [SHARED_EMAIL] for p in SHARED_PROFILES):
            yield {"code": "invalid_shared_git_email",
                   "message": "shared_git_emails requires both profiles to list only " + SHARED_EMAIL}
        for name in SHARED_PROFILES:
            if set(profiles.get(name, {}).get("git_emails") or ()) - {SHARED_EMAIL}:
                yield {"code": "invalid_git_email", "message": name + " may use only " + SHARED_EMAIL}

    owners = {}
    for name, profile in profiles.items():
        for field in ("git_emails", "ssh_aliases", "remote_prefixes", "gh_account"):
            values = profile.get(field) or ()
            if isinstance(values, str):
                values = (values,)
            for raw in values:
                key = (field, raw.casefold())
                owners.setdefault(key, set()).add(name)
                if key == ("git_emails", "global") and effective_global:
                    owners.setdefault(("git_emails", effective_global.casefold()), set()).add(name)
    for (field, value), names in sorted(owners.items()):
        names = sorted(names)
        if len(names) < 2:
            continue
        if (shared and (field, value) == ("git_emails", SHARED_EMAIL)
                and tuple(names) == SHARED_PROFILES):
            continue
        yield {"code": "alias_multiple_owners", "alias_type": field, "alias": value, "owners": names,
               "message": "%s alias %r is owned by profiles %s" % (field, value, ", ".join(names))}
    for raw in data["unassigned_ssh_aliases"]:
        names = sorted(owners.get(("ssh_aliases", raw.casefold()), ()))
        if names:
            yield {"code": "alias_assigned_and_unassigned", "alias": raw, "owners": names,
                   "message": "ssh alias %r is both assigned and unassigned" % raw}


def _effective_global(data):
    if any("global" in (p.get("git_emails") or ()) for p in data["profiles"].values()):
        return global_email()
    return None


def _resolved_emails(profile, effective_global):
    return {e.casefold() for raw in profile.get("git_emails") or ()
            if (e := effective_global if raw == "global" else raw)}


def is_empty(profile):
    return profile.get("git_emails") is None or profile.get("ssh_aliases") is None or profile.get("remote_prefixes") is None


def parse_ssh_host(url):
    """Host of an ssh remote (scp-like or ssh://), else None."""
    m = re.match(r"^ssh://(?:[^@/]+@)?([^/:]+)", url)
    if m:
        return m.group(1)
    m = re.match(r"^(?:[^@/\s]+@)?([^/:\s]+):(?!//)", url)
    if m and "://" not in url:
        return m.group(1)
    return None


def url_owner(url, name, profile):
    """Does `profile` own this remote URL? Returns True/False."""
    for pre in profile.get("remote_prefixes") or []:
        if url.startswith(pre):
            return True
    host = parse_ssh_host(url)
    return bool(host and host in (profile.get("ssh_aliases") or []))


def other_owner_of_url(url, me, data):
    for name, p in data["profiles"].items():
        if name != me and url_owner(url, name, p):
            return name
    return None


def remotes(wt):
    rc, out = git(["remote"], wt)
    if rc != 0:
        raise ConfigError("not a git worktree: %s" % wt)
    urls = []
    for name in out.split():
        for flag in ([], ["--push"]):
            u = _git_output(["remote", "get-url", "--all"] + flag + ["--", name], wt,
                            "cannot read URLs for remote " + name)
            for line in u.splitlines():
                if (name, line) not in urls:
                    urls.append((name, line))
    return urls


def default_branch_ref(wt):
    rc, out = git(["symbolic-ref", "--quiet", "refs/remotes/origin/HEAD"], wt)
    cands = [out] if rc == 0 and out else []
    cands += ["refs/remotes/origin/main", "refs/remotes/origin/master", "refs/heads/main", "refs/heads/master"]
    for c in cands:
        if git(["rev-parse", "--verify", "--quiet", c], wt)[0] == 0:
            return c
    return None


def _ancestor(wt, base, tip):
    if git(["merge-base", "--is-ancestor", base, tip], wt)[0] != 0:
        raise ConfigError("cannot prove %s is an ancestor of %s" % (base, tip))


def _commit(wt, oid):
    if git(["cat-file", "-t", oid], wt) != (0, "commit"):
        raise ConfigError("not a local commit: " + oid)


def _commit_identities(wt, tip, base=None, pinned=False):
    revision = "%s..%s" % (base, tip) if base else tip
    raw = _git_output(["log", "-z", "--format=tformat:%H%x00%ae%x00%ce%x00%P", revision, "--"], wt,
                      "cannot read commit identities for " + revision)
    if not raw:
        return ()
    parts = raw.split("\0")
    if parts[-1] or len(parts) % 4 != 1:
        raise ConfigError("malformed commit identities for " + revision)
    if pinned and any(not parents for parents in parts[3::4]):
        raise ConfigError("unrelated root commit introduced after the pinned base")
    return zip(parts[0::4], parts[1::4], parts[2::4])


def _push_refs(wt, push_args, stdin_text):
    if len(push_args) != 2:
        raise ConfigError("pre-push requires the Git-supplied remote name and URL")
    rows = []
    for line in stdin_text.splitlines():
        parts = line.split()
        if (len(parts) != 4 or not all(OID.fullmatch(parts[i]) for i in (1, 3))
                or (parts[1] == ZERO) != (parts[0] == "(delete)")
                or not parts[2].startswith("refs/")
                or git(["check-ref-format", parts[2]], wt)[0]):
            raise ConfigError("invalid Git pre-push ref input")
        rows.append(parts)
    return rows


def _published_base(wt, pin, absent=None):
    # A tracking ref is a cache; even a matching local SHA does not prove publication.
    if git(["ls-remote", "--get-url", "--", pin.url], wt) != (0, pin.url):
        raise ConfigError("publication URL was rewritten or could not be resolved")
    _commit(wt, pin.sha)
    refs = [pin.ref, absent] if absent else [pin.ref]
    out = _git_output(["-c", "http.followRedirects=false", "ls-remote", "--exit-code", "--refs",
                       "--", pin.url] + refs, wt, "cannot verify published source " + pin.ref)
    if out != "%s\t%s" % (pin.sha, pin.ref):
        raise ConfigError("published source drifted, or create-only destination is already present")


def _item_policy_error(company, name):
    repos = [repo for repo in company.get("repos", []) if "_item_472_destination" in repo]
    if not repos:
        return "Playpark item 472 destination policy is missing"
    expected = {"worktree": _ITEM_WORKTREE, "private_repo": _ITEM_REPO, "read_only_base_ref": _ITEM_BASE.ref,
                "base_sha": _ITEM_BASE.sha, "create_only_ref": _ITEM_TARGET, "url": _ITEM_BASE.url,
                "path_prefix": _ITEM_SCOPE}
    if (name != "playpark" or company.get("company") != name or company.get("status") != "active"
            or len(repos) != 1 or repos[0].get("orca_repo") != _ITEM_LOCAL_REPO
            or not isinstance(repos[0]["_item_472_destination"], dict)
            or any(repos[0]["_item_472_destination"].get(k) != v for k, v in expected.items())):
        return "item 472 policy must match the exact approved Playpark repo, worktree, URL, refs, base and path"
    return None


def _require_item_policy(wt):
    try:
        company = load_json(os.path.join(policy_dir(), "profiles", "playpark.json"))
    except (OSError, ValueError) as e:
        raise ConfigError("cannot read Playpark item 472 destination policy") from e
    if not isinstance(company, dict) or company.get("schema_version") != 2:
        raise ConfigError("item 472 requires version 2 Playpark destination policy")
    errors = validate(company, "profile")
    if errors:
        raise ConfigError("malformed Playpark item 472 destination policy: " + errors[0])
    error = _item_policy_error(company, "playpark")
    if error:
        raise ConfigError(error)
    rc, raw = _read_command(["gh", "api", "--hostname", "github.com", "--method", "GET",
                             "repos/" + _ITEM_REPO], wt)
    try:
        proof = json.loads(raw) if rc == 0 else None
    except ValueError:
        proof = None
    if not isinstance(proof, dict) or proof.get("full_name") != _ITEM_REPO or proof.get("private") is not True:
        raise ConfigError("cannot prove exact Playpark destination is private")


def _require_item_worktree(wt, head):
    repo_id = _ITEM_LOCAL_REPO.removeprefix("id:")
    worktree_id = f"{repo_id}::{wt}"
    orca = os.environ.get("ORCA") or os.environ.get("ORCA_CLI_COMMAND") or "orca"
    rc, raw = _read_command([orca, "worktree", "show", "--environment", "local", "--worktree",
                             "id:" + worktree_id, "--json"], wt)
    try:
        reply = json.loads(raw) if rc == 0 else None
    except ValueError:
        reply = None
    result = reply.get("result") if isinstance(reply, dict) and reply.get("ok") is True else None
    proof = result.get("worktree") if isinstance(result, dict) else None
    expected = {"id": worktree_id, "repoId": repo_id, "path": wt, "head": head, "hostId": "local"}
    if (not isinstance(proof, dict) or proof.get("isBare") is not False
            or any(proof.get(key) != value for key, value in expected.items())):
        raise ConfigError("Orca could not prove the exact item 472 worktree and HEAD")


def _item_tip(wt, urls, push_args, rows, pre_push):
    if os.path.basename(wt) != _ITEM_WORKTREE or urls:
        raise ConfigError("item 472 requires its exact worktree with no configured remotes")
    head = _git_output(["rev-parse", "--verify", "HEAD"], wt, "cannot resolve item 472 HEAD")
    if pre_push and (tuple(push_args) != (_ITEM_BASE.url, _ITEM_BASE.url) or len(rows) != 1
                     or rows[0][1:] != [head, _ITEM_TARGET, ZERO]):
        raise ConfigError("item 472 permits only creation of its exact destination ref from HEAD")
    _require_item_worktree(wt, head)
    _require_item_policy(wt)
    _published_base(wt, _ITEM_BASE, _ITEM_TARGET)
    if head == _ITEM_BASE.sha and not pre_push:
        return head
    if git(["rev-list", "--parents", "-n", "1", head, "--"], wt) != (0, head + " " + _ITEM_BASE.sha):
        raise ConfigError("item 472 requires exactly one direct child of the published base")
    # Don't collapse a rename into its destination: both changed paths must be in scope.
    paths = _git_output(["diff-tree", "--no-commit-id", "--name-only", "--no-renames",
                         "--ignore-submodules=none", "-r", "-z", _ITEM_BASE.sha, head, "--"],
                        wt, "cannot read item 472 changed paths")
    if not paths.endswith("\0") or any(not path.startswith(_ITEM_SCOPE) for path in paths.split("\0")[:-1]):
        raise ConfigError("item 472 changes must be inside " + _ITEM_SCOPE)
    return head


def check(profile_name, wt, pre_push=False, push_args=(), stdin_text="", aliases=None):
    data = aliases if aliases is not None else load_aliases()
    errors = validate(data, "aliases")
    if errors:
        raise ConfigError(errors[0])
    effective_global = _effective_global(data)
    error = next(_alias_owners(data, effective_global), None)
    if error:
        raise ConfigError(error["message"])
    if profile_name not in data["profiles"]:
        raise ConfigError("unknown profile %r (known: %s)" % (profile_name, ", ".join(data["profiles"])))
    requested = os.path.realpath(wt)
    rc, top = git(["rev-parse", "--show-toplevel"], requested)
    if rc or not os.path.isabs(top):
        raise ConfigError("not a git worktree: %s" % requested)
    wt = os.path.realpath(top)
    if os.path.commonpath((wt, requested)) != wt:
        raise ConfigError("git worktree does not contain the requested path: %s" % requested)
    prof = data["profiles"][profile_name]
    violations = []
    result = {"profile": profile_name, "worktree": wt, "pre_push": pre_push, "checks": {}}

    def refuse(check_name, value, reason, owner=None):
        violations.append({"check": check_name, "value": value, "reason": reason, "owner": owner})

    if is_empty(prof):
        refuse("profile", profile_name, "profile %s has no identity configured (status %s); every alias is refused"
               % (profile_name, prof.get("status")))
        result.update(verdict="refused", violations=violations)
        return result

    if git(["rev-parse", "--is-shallow-repository"], wt) != (0, "false"):
        raise ConfigError("cannot verify commit history in a shallow or unreadable repository")
    allowed_emails = _resolved_emails(prof, effective_global)

    def email_owner(email):
        return next((name for name, p in data["profiles"].items() if name != profile_name
                     and email.casefold() in _resolved_emails(p, effective_global)), None)

    def check_email(key, email, subject):
        if email and email.casefold() in allowed_emails:
            return True
        owner = email_owner(email) if email else None
        reason = ("email belongs to profile %s, not %s" % (owner, profile_name) if owner
                  else "email is missing or not one of %s's git_emails" % profile_name)
        refuse(key, email, subject + reason, owner)
        return False

    rows = _push_refs(wt, push_args, stdin_text) if pre_push else []
    configured = remotes(wt)
    urls = configured
    if pre_push and tuple(push_args) not in configured:
        urls = configured + [tuple(push_args)]
    shared = "shared_git_emails" in data  # Schema and ownership checks above require an explicit, exact v2 grant.
    item = profile_name == "playpark" and (
        os.path.basename(wt) == _ITEM_WORKTREE
        or pre_push and push_args[1] == _ITEM_BASE.url)
    if item and requested != wt:
        raise ConfigError("item 472 requires the exact worktree root")
    if item and not shared:
        raise ConfigError("item 472 requires the explicit shared identity in aliases schema version 2")

    for name, url in urls:
        owner = other_owner_of_url(url, profile_name, data)
        host = parse_ssh_host(url)
        if owner:
            refuse("remote", url, "remote %s belongs to profile %s, not %s" % (name, owner, profile_name), owner)
        elif host in data["unassigned_ssh_aliases"]:
            refuse("remote", url, "ssh alias %s is unassigned (owned by no profile); not allowed for %s" % (host, profile_name))
        elif not (item and (name, url) == (_ITEM_BASE.url, _ITEM_BASE.url)) and (
                _ITEM_URL_PATH.search(unquote(url))
                or not url_owner(url, profile_name, prof)):
            refuse("remote", url, "remote %s is not permitted for %s" % (name, profile_name))
    result["checks"]["remotes"] = {"ok": not violations, "count": len(urls)}

    for role in ("author", "committer"):
        rc, ident = git(["var", "GIT_%s_IDENT" % role.upper()], wt)
        match = re.fullmatch(r".* <([^<>]+)> [0-9]+ [+-][0-9]{4}", ident) if rc == 0 else None
        email = match[1] if match else None
        key = role + "_email"
        ok = check_email(key, email, "effective %s: " % role)
        result["checks"][key] = {"ok": ok, "value": email}

    # Do not contact a remote at all after a local identity/remote refusal.
    if not violations:
        commits = {}
        if item:
            tip = _item_tip(wt, configured, push_args, rows, pre_push)
            base = _ITEM_BASE.sha
            commits.update((sha, (a, c)) for sha, a, c in _commit_identities(wt, tip, base))
        elif profile_name == "conductor" and shared:
            pin = _CONDUCTOR_BASE
            if ([url for name, url in configured if name == "origin"] != [pin.url]
                    or pre_push and tuple(push_args) != ("origin", pin.url)):
                raise ConfigError("Conductor publication requires the exact approved origin URL")
            if any(target == pin.ref for _, _, target, _ in rows):
                raise ConfigError("Conductor's pinned source ref is read-only")
            for _, tip, _, old in rows:
                if tip != ZERO and old != ZERO:
                    _ancestor(wt, old, tip)
            _published_base(wt, pin)
            base = pin.sha
            tips = [row[1] for row in rows if row[1] != ZERO] if pre_push else ["HEAD"]
            for tip in tips:
                if pre_push:
                    _commit(wt, tip)
                _ancestor(wt, base, tip)
                commits.update((sha, (a, c)) for sha, a, c in _commit_identities(wt, tip, base, pinned=True))
        elif pre_push:
            base = "pushed commits"
            for _, tip, _, old in rows:
                if tip == ZERO:
                    continue
                _commit(wt, tip)
                if old != ZERO:
                    _commit(wt, old)
                    _ancestor(wt, old, tip)
                commits.update((sha, (a, c)) for sha, a, c in _commit_identities(wt, tip, old if old != ZERO else None))
        else:
            base = default_branch_ref(wt)
            if not base:
                raise ConfigError("cannot determine default branch (no origin/HEAD, main or master)")
            merge_base = _git_output(["merge-base", "HEAD", base], wt, "no merge-base between HEAD and " + base)
            commits.update((sha, (a, c)) for sha, a, c in _commit_identities(wt, "HEAD", merge_base))

        for i, role in enumerate(("author", "committer")):
            seen = set()
            for sha, identities in commits.items():
                email = identities[i]
                if email.casefold() not in seen:
                    seen.add(email.casefold())
                    check_email("commit_" + role, email, "commit %s %s: " % (sha[:9], role))
            result["checks"]["commit_" + role + "s"] = {
                "ok": not any(v["check"] == "commit_" + role for v in violations),
                "commits": len(commits), "base": base,
            }

    result["verdict"] = "refused" if violations else "pass"
    result["violations"] = violations
    return result


def main(argv=None):
    import argparse
    p = argparse.ArgumentParser(prog="alias-guard", description="Check a worktree uses only its profile's identity. Exit 0 pass, 2 refused, 3 config error.")
    p.add_argument("profile")
    p.add_argument("worktree")
    p.add_argument("--pre-push", action="store_true", help="git pre-push mode: reads ref lines on stdin; extra args are remote name and URL")
    p.add_argument("push_args", nargs="*")
    a = p.parse_intermixed_args(argv)
    stdin_text = ""
    if a.pre_push and not sys.stdin.isatty():
        stdin_text = sys.stdin.read()
    try:
        res = check(a.profile, a.worktree, a.pre_push, a.push_args, stdin_text)
    except ConfigError as e:
        print(json.dumps({"verdict": "config_error", "error": str(e)}, indent=2))
        return 3
    print(json.dumps(res, indent=2))
    return 0 if res["verdict"] == "pass" else 2


HOOK = """#!/bin/sh
# installed by conductor-orca install-pre-push; do not edit
PROFILE_DEFAULT=%(profile)s
PROFILE="${CONDUCTOR_PROFILE:-$PROFILE_DEFAULT}"
if [ -z "$PROFILE" ]; then
  echo "pre-push: no CONDUCTOR_PROFILE set; refusing" >&2
  exit 3
fi
exec %(guard)s "$PROFILE" %(wt)s --pre-push "$@"
"""


def render_hook(profile, guard, worktree):
    """Hook text with each caller value quoted as one shell word. Profile, guard and worktree are data: quotes,
    spaces, `$(...)` or backticks in them must reach alias-guard unchanged and never run."""
    return HOOK % {"profile": shlex.quote(profile), "guard": shlex.quote(guard), "wt": shlex.quote(worktree)}


def install_main(argv=None):
    import argparse
    p = argparse.ArgumentParser(prog="install-pre-push", description="Write a pre-push hook that calls alias-guard.")
    p.add_argument("worktree")
    p.add_argument("--profile", default="", help="default profile baked into the hook (CONDUCTOR_PROFILE overrides)")
    p.add_argument("--force", action="store_true", help="overwrite an existing pre-push hook")
    a = p.parse_args(argv)
    wt = os.path.abspath(a.worktree)
    rc, path = git(["rev-parse", "--git-path", "hooks/pre-push"], wt)
    if rc != 0:
        print("install-pre-push: not a git worktree: %s" % wt, file=sys.stderr)
        return 3
    path = path if os.path.isabs(path) else os.path.join(wt, path)
    if os.path.exists(path) and not a.force:
        print("install-pre-push: %s exists; use --force to overwrite" % path, file=sys.stderr)
        return 2
    guard = os.path.join(os.path.dirname(os.path.dirname(os.path.realpath(__file__))), "bin", "alias-guard")
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w") as f:
        f.write(render_hook(a.profile, guard, wt))
    os.chmod(path, 0o755)
    print(path)
    return 0
