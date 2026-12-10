"""Read local protection sources without reporting their prompt or config contents."""
from collections import defaultdict
import json
import os
from pathlib import Path
import re
import stat
from urllib.parse import unquote
from unicodedata import normalize


class Unverified(Exception):
    """A required observation was unavailable; it cannot authorize removal."""


HOME_PREFIX = re.compile(r"^(?:~|\$HOME|\$\{HOME\})(?=/|$)")
PATH_START = r"(?:~|\$HOME|\$\{HOME\})?/"
PATHS = re.compile(
    r"(?P<quote>['\"`])(?P<path>" + PATH_START + r"[^'\"`\r\n]*)(?P=quote)"
    r"|(?<![\w./-])" + PATH_START + r"(?:\\ |[^\s'\"`,;:\[\]{}()<>|&\\])+"
)
CASEFOLD = os.uname().sysname == "Darwin"
MAX_SOURCE = 8_000_000


class References:
    def __init__(self, home):
        self.home = home
        self.errors = []
        self.unresolved = set()
        self.sources = defaultdict(set)

    def add(self, path, source):
        self.sources[path].add(source)
        for parent in path.parents:
            self.sources[parent].add(source)

    def path(self, value, source):
        path = Path(HOME_PREFIX.sub(lambda _: str(self.home), value))
        try:
            if not path.is_absolute():
                raise ValueError("expected an absolute path")
            # A symlink inside a worktree is itself a dependency.
            literal = self.key(Path(os.path.normpath(path)))
            self.add(literal, source)
            try:
                resolved = path.resolve(strict=True)
            except (FileNotFoundError, NotADirectoryError):
                # A referenced path need not exist yet. Its existing symlink prefix still matters.
                resolved = path.resolve()
            target = self.key(resolved)
            if target != literal:
                self.add(target, source)
        except (OSError, RuntimeError, ValueError) as exc:
            self.unresolved.add(f"{source}: reference-path-unresolved ({type(exc).__name__})")
            return False
        return True

    @staticmethod
    def key(path):
        # Case and Unicode aliases on macOS must not turn an actual reference into a miss.
        return Path(normalize("NFD", str(path)).casefold()) if CASEFOLD else path

    def matches(self, path):
        return self.sources.get(self.key(path), ())

    def text(self, text, source):
        text = unquote(text).replace("file://localhost/", "/").replace("file:///", "/")
        for home in ("$HOME", "${HOME}", "~"):
            text = text.replace(f'"{home}"/', home + "/").replace(f"'{home}'/", home + "/")
        for match in PATHS.finditer(text):
            quoted = match["path"]
            path = (quoted if quoted is not None else match[0].rstrip(".!?")).replace(r"\ ", " ")
            if path and (quoted is not None or not path.startswith("//")):
                self.path(path, source)

    def data(self, value, source):
        if isinstance(value, str):
            self.text(value, source)
        elif isinstance(value, dict):
            for key, item in value.items():
                self.text(key, source)
                self.data(item, source)
        elif isinstance(value, list):
            for item in value:
                self.data(item, source)


def reference_file(refs, path, source, *, structured=False):
    with path.open("rb") as handle:
        header = handle.read(4096)
        if b"\0" in header and not structured and not header.startswith((b"\xff\xfe", b"\xfe\xff")):
            return  # Binary asset, not a prompt, config, or script.
        raw = header + handle.read(MAX_SOURCE + 1 - len(header))
    if len(raw) > MAX_SOURCE:
        raise Unverified("reference file exceeds the scan limit")
    if raw.startswith((b"\xff\xfe", b"\xfe\xff")):
        text = raw.decode("utf-16")
    else:
        text = raw.decode("utf-8-sig", errors="strict" if structured else "surrogateescape")
    if structured:
        doc = json.loads(text)
        if not isinstance(doc, dict):
            raise ValueError("expected a JSON object")
        refs.data(doc, source)
    else:
        refs.text(text, source)


def file_tree(refs, path, *, markdown_policy=False):
    """Include external symlink targets, but never recurse through symlink loops."""
    seen = set()
    todo = [path]
    while todo:
        entry = todo.pop()
        info = entry.lstat()
        if stat.S_ISLNK(info.st_mode):
            if not refs.path(str(entry), str(entry)):
                continue
            try:
                info = entry.stat()
            except FileNotFoundError:
                continue  # The dangling link's path was already recorded.
        if stat.S_ISDIR(info.st_mode):
            key = info.st_dev, info.st_ino
            if key not in seen:
                seen.add(key)
                todo.extend(p for p in entry.iterdir() if p.name != ".git")
        elif stat.S_ISREG(info.st_mode):
            if not markdown_policy or entry.suffix == ".md" or "profiles" in entry.relative_to(path).parts:
                reference_file(refs, entry, str(entry))
        else:
            raise Unverified(f"not a regular reference file: {entry}")


def automations(local, refs):
    result = local.orca("automations", "list")
    rows = result.get("automations")
    if not isinstance(rows, list) or result.get("truncated") is True:
        raise Unverified("incomplete automation inventory")
    for row in rows:
        if not isinstance(row, dict) or not isinstance(row.get("id"), str) or not isinstance(row.get("prompt"), str):
            raise Unverified("automation prompt or identity unavailable")
        refs.data(row, "Orca automation " + row["id"])
    # A visible entry can have an orphaned execution target; it is not safe to infer a missing prompt.
    if "items" in result and (not isinstance(result["items"], list) or len(result["items"]) != len(rows)):
        raise Unverified("automation inventory and prompt list disagree")


def docker_mounts(local, refs):
    host = local.env.get("DOCKER_HOST")
    context = json.loads(local.run("docker", "context", "inspect", "--format", "{{json .Endpoints.docker.Host}}"))
    if (not isinstance(context, str) or not context.startswith("unix://")
            or (host and not host.startswith("unix://"))):
        raise Unverified("Docker context is not a local Unix socket")
    ids = local.run("docker", "ps", "-aq", "--no-trunc").decode("ascii").split()
    if not ids:
        return
    if len(set(ids)) != len(ids) or any(not re.fullmatch(r"[0-9a-f]{64}", i) for i in ids):
        raise Unverified("unexpected Docker container IDs")
    mounts = local.run("docker", "inspect", "--type", "container", "--format", "{{json .Mounts}}", *ids).splitlines()
    if len(mounts) != len(ids):
        raise Unverified("incomplete Docker mount inventory")
    for container_id, line in zip(ids, mounts):
        values = json.loads(line)
        if not isinstance(values, list):
            raise Unverified("invalid Docker mount list")
        for mount in values:
            if not isinstance(mount, dict) or not isinstance(mount.get("Source"), str):
                raise Unverified("invalid Docker mount source")
            source = mount["Source"]
            if not source and mount.get("Type") == "tmpfs":
                continue
            for prefix in ("/host_mnt/", "/run/desktop/mnt/host/"):
                if source.startswith(prefix):
                    source = source[len(prefix) - 1:]
                    break
            refs.path(source, "Docker container " + container_id[:12] + " mount")


def allowlist(refs, path):
    # Entries are literal, one per line. No shell evaluation, wildcard or inline comment.
    with path.open(encoding="utf-8") as handle:
        for line in handle:
            entry = line.strip()
            if entry and not entry.startswith("#"):
                refs.path(entry, str(path))


def protection_sources(local, inventory):
    refs = References(local.home)

    def scan(label, read):
        try:
            read()
        except (OSError, RuntimeError, ValueError, Unverified) as exc:
            refs.errors.append(f"{label}: {type(exc).__name__}: {exc}" if isinstance(exc, Unverified)
                               else f"{label}: {type(exc).__name__}")

    def files(path, *, policy=False, structured=False, directory=False):
        def read():
            try:
                path.lstat()
            except FileNotFoundError:
                return
            if not refs.path(str(path), str(path)):
                return
            if directory:
                file_tree(refs, path, markdown_policy=policy)
            else:
                if not path.is_file():
                    raise Unverified("not a regular reference file")
                reference_file(refs, path, str(path), structured=structured)
        scan(str(path), read)

    refs.path(str(Path(__file__)), "running disk-gc")
    cwd = Path.cwd()
    if cwd.is_relative_to(local.home / "orca" / "workspaces"):
        refs.path(str(cwd), "current directory")
    default_list = Path(__file__).resolve().parents[1] / "config" / "protected-worktrees.txt"
    owner_list = local.home / ".conductor" / "protected-worktrees.txt"
    scan(str(default_list), lambda: allowlist(refs, default_list))
    scan(str(owner_list), lambda: allowlist(refs, owner_list))
    scan("Orca automations", lambda: automations(local, refs))
    scan("Docker mounts", lambda: docker_mounts(local, refs))
    files(local.home / ".claude" / "settings.json", structured=True)
    files(local.home / ".omp" / "agent" / "config.yml")

    homes = {path for path, group in inventory.items() if any(row.get("botHome") is True for row in group)}
    bots = local.home / ".orca" / "bots"
    def bot_directories():
        try:
            homes.update(path for path in bots.iterdir() if path.is_dir())
        except FileNotFoundError:
            pass
    scan(str(bots), bot_directories)
    for home in sorted(homes):
        files(home / "policy", policy=True, directory=True)
        for name in ("profiles", "ops", "skills"):
            files(home / name, directory=True)
    return refs
