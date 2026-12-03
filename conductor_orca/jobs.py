"""Authority and target binding for explicitly granted implementation jobs."""
import hashlib
import hmac
import json
import os
import re
import stat
import subprocess
from datetime import datetime, timezone

from .common import _unique_object
from .job_paths import canonical, check_outside_temp, contains, coordinator_identity, identify, overlaps, worktree_identity
from .schema import validate

PROVIDER = "openai-codex"
LAUNCH = "native-codex-stdio"
AUTHENTICATED_REQUEST_UNAVAILABLE = "authenticated_orca_request_unavailable"
ORCA_TRUST_UNAVAILABLE = "trusted_orca_runtime_unavailable"
GIT_LOCATION_OVERRIDES = {"GIT_DIR", "GIT_WORK_TREE", "GIT_COMMON_DIR", "GIT_OBJECT_DIRECTORY",
                          "GIT_ALTERNATE_OBJECT_DIRECTORIES", "GIT_INDEX_FILE", "GIT_NAMESPACE", "GIT_CONFIG"}
GIT_CONFIG_FILES = {"GIT_CONFIG_GLOBAL", "GIT_CONFIG_SYSTEM", "GIT_CONFIG_NOSYSTEM"}


class JobError(Exception):
    pass


class OrcaTrustError(JobError):
    pass


def load_metadata_fixture(reference, coordinator):
    try:
        identity = identify(reference["path"])
        check_outside_temp(identity)
        if (not contains(coordinator, identity) or not stat.S_ISREG(identity.stat.st_mode)
                or identity.stat.st_uid != os.getuid() or identity.stat.st_mode & 0o022
                or identity.stat.st_nlink != 1):
            raise JobError("metadata fixture must be a protected file inside coordinator storage")
        def open_fixture(path, flags):
            return os.open(path, flags | os.O_NOFOLLOW | os.O_NONBLOCK)

        with open(identity.path, "rb", opener=open_fixture) as source:
            opened = os.fstat(source.fileno())
            if ((opened.st_dev, opened.st_ino) != identity.key or not stat.S_ISREG(opened.st_mode)
                    or opened.st_uid != os.getuid() or opened.st_mode & 0o022 or opened.st_nlink != 1):
                raise JobError("metadata fixture identity changed before read")
            data = source.read()
        if not hmac.compare_digest(hashlib.sha256(data).hexdigest(), reference["sha256"]):
            raise JobError("metadata fixture digest did not match")
        fixture = json.loads(data, object_pairs_hook=_unique_object)
    except (OSError, ValueError) as exc:
        raise JobError("metadata fixture unavailable or invalid") from exc
    if (not isinstance(fixture, dict) or fixture.get("kind") != "synthetic_metadata"
            or any(not isinstance(fixture.get(key), dict)
                   for key in ("items", "worktrees", "worker_pages", "conductor", "quota"))):
        raise JobError("only synthetic metadata fixtures are supported")
    return fixture


def _canonical_author(author):
    return (author["name"] == author["name"].strip() and "\n" not in author["name"]
            and author["email"] == author["email"].strip())


def _author_slots(document, profiles, ordinary_emails):
    slots = document.get("author_slots", {})
    by_email = {}
    for slot in slots.values():
        author = slot["git_author"]
        email = author["email"].casefold()
        if not _canonical_author(author) or email in ordinary_emails or email in by_email:
            raise JobError("shared Git author conflicts with an ordinary profile or another author slot")
        if any(not isinstance(profiles.get(name), dict) or profiles[name].get("company") != slot["company"]
               for name in slot["profiles"]):
            raise JobError("shared Git author requires explicit same-company profiles")
        by_email[email] = slot
    return slots


def validate_jobs(policy):
    """Validate grants against the versioned profiles, never client company strings."""
    document = policy["jobs"]
    if validate(document, "jobs"):
        raise JobError("jobs.json does not match its versioned schema")
    version = document["schema_version"]
    profiles = policy["profiles"]
    aliases = policy["aliases"].get("profiles") or {}
    providers = policy["providers"].get("providers") or {}
    has_authority = bool(document["jobs"] or document.get("author_slots"))
    coordinator = fixture = None
    if has_authority:
        try:
            coordinator = coordinator_identity(document.get("coordinator_root"))
            policy_path = identify(os.path.abspath(policy["dir"]))
        except ValueError as exc:
            raise JobError(str(exc)) from exc
        if version != 2 or not contains(coordinator, policy_path):
            raise JobError("job authority requires version 2 and a private coordinator policy root")
        reference = document.get("metadata_fixture")
        if "orca_runtime" in document or not reference:
            raise OrcaTrustError("trusted Orca runtime chain unavailable; live metadata verification is disabled")
        fixture = load_metadata_fixture(reference, coordinator)
    if has_authority and (validate(policy["aliases"], "aliases") or validate(policy["providers"], "providers")):
        raise JobError("job authority requires valid alias and provider policies")
    ordinary_emails = ({value.casefold() for row in aliases.values() for value in row.get("git_emails") or []}
                       if has_authority else set())
    if "global" in ordinary_emails:
        result = subprocess.run(["git", "config", "--global", "user.email"], capture_output=True, text=True)
        if result.returncode == 0:
            ordinary_emails.add(result.stdout.strip().casefold())
    slots = _author_slots(document, profiles, ordinary_emails)
    item_uids = set()
    worktrees, gitdirs = set(), set()
    covered = set()
    resolved = {}
    for item, job in document["jobs"].items():
        grants = job["grants"]
        item_ref = job["item_ref"]
        slot = slots.get(job["author_slot"])
        if (not re.fullmatch(r"[1-9][0-9]*", item) or len(grants) != 1 or not slot
                or not grants.keys() <= set(slot["profiles"]) or item_ref["uid"] in item_uids):
            raise JobError("an Orca item job requires one distinct item and one explicitly approved profile")
        item_uids.add(item_ref["uid"])
        author = slot["git_author"]
        if (not re.fullmatch(r"openai-codex/[A-Za-z0-9][A-Za-z0-9._-]*", job["selector"])
                or not _canonical_author(author)):
            raise JobError("job requires one native selector and a canonical Git name")
        if "implement" not in (providers.get(PROVIDER, {}).get("allowed_roles") or []):
            raise JobError("native Codex is not allowed to implement by provider policy")
        for name, grant in grants.items():
            profile, alias = profiles.get(name), aliases.get(name)
            if (not profile or not alias or validate(profile, "profile")
                    or profile.get("status") != "active" or alias.get("status") != "active"
                    or profile.get("implement_job_required") is not True
                    or not profile.get("providers_allowed") or PROVIDER not in profile["providers_allowed"]
                    or any(alias.get(key) is None for key in ("git_emails", "ssh_aliases", "remote_prefixes"))
                    or profile["bot"] != grant["bot"] or alias.get("bot") != grant["bot"]):
                raise JobError("job grant requires an active, independently authorized profile and bot")
            if grant["sender"] != "orca_session_id:" + item_ref["chat_id"]:
                raise JobError("job sender claim must match the pinned Orca item chat")
            covered.add(name)
            repo = [repo for repo in profile["repos"] if repo["name"] == grant["repo"]]
            if len(repo) != 1 or grant["orca_worktree"] != repo[0]["orca_repo"] + "::" + grant["worktree"]:
                raise JobError("job grant requires a canonical worktree and Git binding for a declared profile repo")
            try:
                worktree = worktree_identity(grant["worktree"], coordinator)
                workspace = identify(profile["workspace_root"])
                git_dir, common_dir = (identify(grant[key]) for key in ("git_dir", "git_common_dir"))
                for directory in (git_dir, common_dir):
                    check_outside_temp(directory)
                    if not stat.S_ISDIR(directory.stat.st_mode) or overlaps(coordinator, directory):
                        raise ValueError("job Git metadata overlaps coordinator authority or is not a directory")
                if not contains(workspace, worktree):
                    raise ValueError("job worktree is outside the profile workspace")
            except ValueError as exc:
                raise JobError(str(exc)) from exc
            if any(overlaps(worktree, other) for other in worktrees) or git_dir.key in gitdirs:
                raise JobError("Orca item jobs require separate worktree scopes and Git directories")
            worktrees.add(worktree)
            gitdirs.add(git_dir.key)
        resolved[item] = dict(job, git_author=author, metadata_fixture=fixture)
    if any(p.get("implement_job_required") is True and name not in covered for name, p in profiles.items()):
        raise JobError("job-required implement profile has no grant")
    return resolved


def compare_orca_worktree(grant, fixture):
    wt = fixture["worktrees"].get(grant["orca_worktree"])
    repo_id = grant["orca_worktree"][3:].split("::", 1)[0]
    if not isinstance(wt, dict):
        raise JobError("Orca worktree or repository did not match the grant")
    environment = wt.get("environment")
    if (wt.get("id") != grant["orca_worktree"][3:]
            or wt.get("repoId") != repo_id or wt.get("path") != grant["worktree"]
            or not isinstance(environment, dict) or environment.get("id") != "local" or wt.get("isBare") is not False):
        raise JobError("Orca worktree or repository did not match the grant")


def _compare_orca_item(item, item_ref, grant, fixture):
    row = fixture["items"].get(item_ref["uid"])
    if not isinstance(row, dict):
        raise JobError("Orca item, owner or chat did not match the grant")
    owner, chat = row.get("owner"), row.get("chat")
    if (row.get("uid") != item_ref["uid"] or str(row.get("number")) != item
            or not isinstance(owner, dict) or owner.get("botId") != item_ref["bot_id"]
            or owner.get("name") != grant["bot"]
            or not isinstance(chat, dict) or chat.get("id") != item_ref["chat_id"]):
        raise JobError("Orca item, owner or chat did not match the grant")


def _pointer(path, base, prefix):
    if not canonical(path) or not os.path.isfile(path):
        raise JobError("Git metadata pointer is missing or non-canonical")
    with open(path, encoding="utf-8") as pointer:
        value = pointer.read(4097).rstrip("\r\n")
    if not value.startswith(prefix) or len(value) > 4096 or "\n" in value or "\x00" in value:
        raise JobError("Git metadata pointer has unexpected content")
    return os.path.abspath(os.path.join(base, value[len(prefix):]))


def _legacy_remotes(git_dirs):
    for directory in git_dirs:
        for name in ("remotes", "branches"):
            path = os.path.join(directory, name)
            if not os.path.lexists(path):
                continue
            if not canonical(path) or not os.path.isdir(path) or os.listdir(path):
                return True
    return False


def compare_job(policy, profile, item, bot, sender, worktree):
    job = validate_jobs(policy).get(item)
    grant = job and job["grants"].get(profile)
    if not grant or bot != grant["bot"] or sender != grant["sender"]:
        raise JobError("no matching item, profile, bot and sender grant")
    if worktree != grant["worktree"] or not canonical(worktree):
        raise JobError("worktree does not match the canonical job grant")

    # Do not let caller-controlled git location/config variables redirect the lookup.
    if any(key in GIT_LOCATION_OVERRIDES or
           (key.startswith(("GIT_CONFIG_", "GIT_TRACE")) and key not in GIT_CONFIG_FILES) for key in os.environ):
        raise JobError("Git location or command config override refused")
    # Check the pointer chain before calling Git, so a stale .git cannot send Git into a sibling.
    dotgit = os.path.join(worktree, ".git")
    git_dir = dotgit if canonical(dotgit) and os.path.isdir(dotgit) else _pointer(dotgit, worktree, "gitdir: ")
    if git_dir != grant["git_dir"] or not os.path.isdir(git_dir):
        raise JobError("Git directory does not match the job grant")
    common_pointer = os.path.join(git_dir, "commondir")
    common_dir = _pointer(common_pointer, git_dir, "") if os.path.lexists(common_pointer) else git_dir
    if common_dir != grant["git_common_dir"] or not os.path.isdir(common_dir):
        raise JobError("Git common directory does not match the job grant")
    result = subprocess.run(["git", "rev-parse", "--path-format=absolute", "--show-toplevel",
                             "--absolute-git-dir", "--git-common-dir"],
                            cwd=worktree, capture_output=True, text=True)
    expected = [worktree, grant["git_dir"], grant["git_common_dir"]]
    if result.returncode or result.stdout.splitlines() != expected:
        raise JobError("Git worktree, gitdir or common directory does not match the job grant")
    if grant.get("local_only"):
        result = subprocess.run(["git", "remote"], cwd=worktree, capture_output=True, text=True)
        if result.returncode or result.stdout.strip() or _legacy_remotes({git_dir, common_dir}):
            raise JobError("local-only job requires zero remotes")
    else:
        result = subprocess.run(["git", "remote", "get-url", "--all", "origin"], cwd=worktree,
                                capture_output=True, text=True)
        if result.returncode or result.stdout.splitlines() != [grant["origin"]]:
            raise JobError("origin does not match the job grant")
    _compare_orca_item(item, job["item_ref"], grant, job["metadata_fixture"])
    compare_orca_worktree(grant, job["metadata_fixture"])
    return job, grant


def metadata_receipt(item, job, grant):
    target = json.dumps([grant[key] for key in ("orca_worktree", "worktree", "git_dir", "git_common_dir")])
    return {"evidence_kind": "synthetic_metadata_comparison", "authenticated": False,
            "job": item, "selector": job["selector"],
            "target_sha256": hashlib.sha256(target.encode()).hexdigest(),
            "observed_at": datetime.now(timezone.utc).isoformat()}


def add_arguments(parser, *, worktree=False):
    parser.add_argument("--job", help="coordinator-authorized job/item key")
    parser.add_argument("--bot", help="requested bot to compare with policy")
    parser.add_argument("--sender", help="requested chat to compare with policy")
    if worktree:
        parser.add_argument("--worktree", help="canonical job worktree")
