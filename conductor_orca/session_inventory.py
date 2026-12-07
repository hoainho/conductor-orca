"""Read-only inventory of primary harness sessions; never opens transcripts."""
import re
import stat
from pathlib import Path
from typing import NamedTuple
from uuid import UUID


class Session(NamedTuple):
    harness: str
    bot: str
    mtime_ns: int


def _cwd_keys(harness, path, home):
    if harness == "claude":
        return (re.sub(r"[^a-zA-Z0-9-]", "-", str(path)),)
    absolute = str(path).replace("/", "-")
    if path.is_relative_to(home):
        return (absolute, ("/" + str(path.relative_to(home))).replace("/", "-"))
    return (absolute,)


def _bot_map(harness, overrides, home):
    directory = home / ".orca/bots"
    roots = {}
    if directory.is_dir():
        roots.update((path, path.name) for path in directory.iterdir()
                     if path.is_dir() and re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._:-]{0,63}", path.name))
    roots.update(overrides)
    owners = {}
    for path, bot in roots.items():
        for key in _cwd_keys(harness, path, home):
            if owners.setdefault(key, bot) != bot:
                owners[key] = "unknown"  # flattened path collision: don't guess which bot owns it
    return owners


def discover(roots, overrides, start_ns, end_ns):
    """Distinct primary session UUIDs modified in [start_ns, end_ns); sidecars excluded."""
    home = Path.home()
    sessions = {}
    for harness, root in roots.items():
        owners = _bot_map(harness, overrides, home)
        for path in root.glob("*/*.jsonl"):
            stem = path.stem.rsplit("_", 1)[-1] if harness == "omp" else path.stem
            try:
                if str(UUID(stem)) != stem:
                    continue
            except ValueError:
                continue
            try:
                info = path.stat(follow_symlinks=False)
            except FileNotFoundError:
                continue  # session disappeared during inventory
            if not stat.S_ISREG(info.st_mode) or not start_ns <= info.st_mtime_ns < end_ns:
                continue
            session = Session(harness, owners.get(path.parent.name, "unknown"), info.st_mtime_ns)
            previous = sessions.get(stem)
            if previous is None or session.mtime_ns > previous.mtime_ns:
                sessions[stem] = session
    return sessions
