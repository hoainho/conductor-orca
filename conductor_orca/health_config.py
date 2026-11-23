"""Health thresholds: defaults in config/health.json, overridable by HEALTH_CONFIG (deep merge)."""
import copy
import json
import os

DEFAULT_PATH = os.path.join(os.path.dirname(os.path.dirname(os.path.realpath(__file__))), "config", "health.json")


def _merge(base, over):
    for key, value in over.items():
        if isinstance(value, dict) and isinstance(base.get(key), dict):
            _merge(base[key], value)
        else:
            base[key] = value
    return base


def load_config(path=None):
    with open(DEFAULT_PATH) as handle:
        cfg = json.load(handle)
    extra = path or os.environ.get("HEALTH_CONFIG")
    if extra:
        with open(extra) as handle:
            _merge(cfg, json.load(handle))
    cfg.pop("_comment", None)
    return copy.deepcopy(cfg)
