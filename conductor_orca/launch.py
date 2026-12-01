"""Launcher behind the installed wrappers (stdlib only).

The wrappers in `<project>/.conductor-orca/bin/` are fixed text with no embedded paths. They run this file through
the `<project>/.conductor-orca/toolkit` link. Input locations are read here, as data, from
`<project>/.conductor-orca/config.json`; a caller's environment variable always wins over the stored default.
Nothing in the config is ever interpreted by a shell.
"""
import json
import os
import runpy
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.realpath(__file__)))
CONFIG = "config.json"
CONFIG_VERSION = 1
# Gates and logs only. install-pre-push (writes hooks), new-profile (writes policy) and ledger-span (telemetry
# ingestion) stay explicit, separately approved actions and get no wrapper.
TOOLS = ("policy-check", "pick", "alias-guard", "report-check", "context-pack", "jev-ask", "ledger-append")


class ConfigError(Exception):
    pass


def load_config(here):
    """Validated {'policy_dir', 'omp_config'} from <here>/config.json, else ConfigError."""
    path = os.path.join(here, CONFIG)
    try:
        with open(path, encoding="utf-8") as f:
            data = json.load(f)
    except (OSError, ValueError) as exc:
        raise ConfigError("cannot read %s: %s" % (path, exc))
    if not isinstance(data, dict) or data.get("schema_version") != CONFIG_VERSION:
        raise ConfigError("%s is not a version %d config" % (path, CONFIG_VERSION))
    for key in ("policy_dir", "omp_config"):
        value = data.get(key)
        if not isinstance(value, str) or not os.path.isabs(value) or "\0" in value:
            raise ConfigError("%s: %s must be an absolute path" % (path, key))
    return data


def ensure_state(here):
    """Absolute path of `<here>/state`, created 0700 if absent. A symlink or non-directory there would redirect every
    ledger and log write out of the install, so it is refused before any gate runs."""
    state = os.path.join(here, "state")
    if os.path.islink(state) or (os.path.lexists(state) and not os.path.isdir(state)):
        raise ConfigError("%s is a symlink or not a directory; gate writes would leave the install" % state)
    os.makedirs(state, mode=0o700, exist_ok=True)
    if os.path.islink(state):  # raced between the check and the create
        raise ConfigError("%s became a symlink" % state)
    return state


def defaults(here, config):
    policy = os.environ.get("POLICY_DIR") or config["policy_dir"]
    state = os.path.join(here, "state")
    return {"POLICY_DIR": config["policy_dir"], "ALIASES_JSON": os.path.join(policy, "aliases.json"),
            "OMP_CONFIG": config["omp_config"], "ORCA_LEDGER": os.path.join(state, "orca-ledger.jsonl"),
            "JEV_LOG": os.path.join(state, "judge.log"), "CONDUCTOR_OTEL_LOG": os.path.join(state, "otel.log"),
            "PYTHONDONTWRITEBYTECODE": "1"}


def main(argv=None):
    argv = sys.argv if argv is None else argv
    if len(argv) < 3 or argv[2] not in TOOLS:
        sys.stderr.write("usage: launch.py <install-dir> <%s> [args...]\n" % "|".join(TOOLS))
        return 64
    here, tool, rest = argv[1], argv[2], argv[3:]
    try:
        config = load_config(here)
    except ConfigError as exc:
        sys.stderr.write("conductor-orca: %s\nconductor-orca: the install is incomplete; run conductor-install verify\n" % exc)
        return 3
    try:
        ensure_state(here)
    except (ConfigError, OSError) as exc:
        sys.stderr.write("conductor-orca: state directory refused: %s\n" % exc)
        return 3
    for key, value in defaults(here, config).items():
        if not os.environ.get(key):
            os.environ[key] = value
    sys.dont_write_bytecode = True
    script = os.path.join(ROOT, "bin", tool)
    sys.argv = [script] + rest
    runpy.run_path(script, run_name="__main__")  # the gate's own sys.exit() carries its exit code
    return 0


if __name__ == "__main__":
    sys.exit(main())
