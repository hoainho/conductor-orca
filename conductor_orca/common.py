"""Shared paths and loaders. Everything is overridable by env so tests use fixtures, never live services."""
import json
import os
import re

HOME = os.path.expanduser("~")


def state_dir():
    """One host-local namespace per user for Nho and Nick: <home from the account database>/.conductor/orca-governed
    (leases, intents, acknowledgements, receipts, route signals). CONDUCTOR_ORCA_STATE_DIR exists for disposable tests."""
    import pwd
    return os.environ.get("CONDUCTOR_ORCA_STATE_DIR") or os.path.join(pwd.getpwuid(os.getuid()).pw_dir, ".conductor", "orca-governed")


def policy_dir():
    return os.environ.get("POLICY_DIR") or os.path.join(HOME, ".orca/bots/nho/policy")


def omp_config_path():
    return os.environ.get("OMP_CONFIG") or os.path.join(HOME, ".omp/agent/config.yml")


def conductor_path():
    return os.environ.get("CONDUCTOR") or os.path.join(HOME, "Document/Personal/conductor/scripts/conductor.py")


def ledger_path():
    return os.environ.get("ORCA_LEDGER") or os.path.join(HOME, ".conductor/orca-ledger.jsonl")


def load_json(path):
    with open(path) as f:
        return json.load(f)


def load_yaml(path):
    try:
        import yaml
    except ImportError:
        raise SystemExit("PyYAML is required to read %s (pip install pyyaml)" % path)
    with open(path) as f:
        return yaml.safe_load(f)


def load_omp_config(path=None):
    return load_yaml(path or omp_config_path()) or {}


def load_policy(pdir=None):
    """{'providers','aliases','profiles':{name:obj},'playbook':str|None} read from the policy directory."""
    pdir = pdir or policy_dir()
    out = {"dir": pdir, "providers": load_json(os.path.join(pdir, "providers.json")),
           "aliases": load_json(os.path.join(pdir, "aliases.json")), "profiles": {}, "playbook": None}
    prof_dir = os.path.join(pdir, "profiles")
    for f in sorted(os.listdir(prof_dir)) if os.path.isdir(prof_dir) else []:
        if f.endswith(".json"):
            out["profiles"][f[:-5]] = load_json(os.path.join(prof_dir, f))
    pb = os.path.join(pdir, "playbook.md")
    if os.path.isfile(pb):
        with open(pb) as f:
            out["playbook"] = f.read()
    return out


def provider_of(selector):
    """'devin/gpt-6-2-sol:high' -> 'devin'. For a comma chain the first entry decides."""
    return (selector or "").split(",")[0].split(":")[0].split("/")[0] or None


def selectors_of(selector):
    return [s.strip() for s in (selector or "").split(",") if s.strip()]


def model_of(selector):
    s = (selector or "").split(",")[0].split(":")[0]
    return s.split("/", 1)[1] if "/" in s else s


# Access provider is not the model vendor: devin and anthropic both serve claude-*, devin also serves gpt-*.
DEFAULT_VENDOR_RULES = [
    (r"^claude", "anthropic"), (r"^gpt", "openai"), (r"^o[0-9]", "openai"), (r"^grok", "xai"),
    (r"^swe-", "cognition"), (r"^minimax", "minimax"), (r"^jev", "typesafe"),
]


def vendor_of(selector, extra_rules=None):
    """Model vendor of 'provider/model[:thinking]'. Unknown models are their own vendor ('unknown:<provider>')."""
    model = model_of(selector).lower()
    rules = [(k, v) for k, v in (extra_rules or {}).items()] + DEFAULT_VENDOR_RULES
    for pat, vendor in rules:
        if re.search(pat, model):
            return vendor
    return "unknown:%s" % provider_of(selector)
