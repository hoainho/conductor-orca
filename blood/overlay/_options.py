"""Argparse codec for Blood-defined commands with dynamic defaults or subparsers."""
import argparse
import json
from pathlib import Path
import sys


class Options:
    def __init__(self, entry, argv=None):
        self.entry = entry
        self.module = entry.__globals__
        self.argv = sys.argv[1:] if argv is None else argv
        self.mode = None
        self.pending = {}

    def __call__(self, op, text, flags, number):
        mod = self.module
        if op == "invoke":
            return self.entry(self)
        if op == "prefix":
            if self.argv[:1] != [text]:
                return 0
            self.mode = text
            self.argv = self.argv[1:]
            return 1
        if op == "name":
            self.name = text
        elif op == "start":
            kwargs = dict(description=text or mod["__doc__"])
            if self.name:
                kwargs["prog"] = self.name if self.mode is None else f"{self.name} {self.mode}"
            self.parser = self.target = mod.get("Usage", argparse.ArgumentParser)(**kwargs)
        elif op == "commands":
            self.commands = self.parser.add_subparsers(dest=text, required=True)
        elif op == "sub":
            self.target = self.commands.add_parser(text, **self.pending)
            self.pending = {}
        elif op == "exclusive":
            self.group = self.target.add_mutually_exclusive_group()
        elif op == "epilog":
            self.parser.epilog = text
        elif op == "parse":
            self.args = self.parser.parse_args(self.argv)
        elif op in ("help", "default", "metavar", "dest"):
            self.pending[op] = text
        elif op == "number":
            self.pending["default"] = number
        elif op == "default_path":
            self.pending["default"] = mod[text]
        elif op == "ledger":
            value = mod["common"].ledger_path()
            self.pending["default"] = Path(value) if flags else value
        elif op == "seen":
            self.pending["default"] = mod["_seen_path"]()
        elif op == "roots":
            self.roots = mod["_session_roots"](mod["os"].environ)
        elif op == "root":
            self.pending["default"] = self.roots[text]
        elif op == "type":
            if text == "uuid":
                self.pending["type"] = mod["uuid"].UUID
            elif text == "json":
                self.pending["type"] = json.loads
            else:
                self.pending["type"] = mod[text]
        elif op == "choices":
            if text == "approvers":
                self.pending["choices"] = ("nho", "owner", "delegate")
            elif text == "harness":
                self.pending["choices"] = tuple(mod["COUNTS"])
            else:
                self.pending["choices"] = mod[text]
        elif op == "roles":
            self.pending["help"] = text % ",".join(mod["ROLES"])
        elif op == "condition":
            self.pending["help"] = text % mod["CONDITION"]
        elif op == "option":
            kw, self.pending = self.pending, {}
            if flags & 1:
                kw["required"] = True
            if flags & 2:
                kw["action"] = "store_true"
            if flags & 4:
                kw["type"] = int
            if flags & 8:
                kw["type"] = Path
            if flags & 16:
                kw["type"] = float
            if flags & 32:
                kw["action"] = "append"
            if flags & 64:
                kw["default"] = []
            if flags & 128:
                kw["nargs"] = argparse.REMAINDER
            (self.group if flags & 256 else self.target).add_argument(text, **kw)
        else:
            raise RuntimeError(op)


def parse(mode, argv, entry):
    if isinstance(argv, Options):
        return argv
    from . import _native
    host = Options(entry, argv)
    _native.workflow(30 + mode, host)
    return host
