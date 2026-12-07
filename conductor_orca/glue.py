"""MiniMax-M4 report glue with a deterministic fact check (stub: tests first)."""
import sys

KINDS = ("worker_to_bot", "bot_to_bot", "notice", "doc")
MODEL = "minimax-code/MiniMax-M4:high"


class ModelError(Exception):
    def __init__(self, reason, detail=""):
        Exception.__init__(self, "%s %s" % (reason, detail))
        self.reason = reason
        self.detail = detail


def extract_facts(text):
    return []


def check_output(facts, source_text, output):
    return []


def flatten_input(raw):
    return raw


def build_prompt(kind, source_text, facts=None):
    return ""


def omp_model_call(prompt, **kw):
    raise ModelError("failed", "stub")


def run_glue(raw, kind, model_call=None, dry_run=False, source=None):
    return {"status": "fallback", "reason": "stub", "text": raw, "mismatches": [], "facts": []}


def main(argv=None):
    return 1


if __name__ == "__main__":
    sys.exit(main())
