"""Synchronous adapters for the compiled workflow service."""
import json
import sys


class Command:
    handled = (OSError, ValueError)

    def __init__(self, argv=None):
        self.argv = argv
        self.error = None
        self.options = {}

    def __call__(self, operation, text, x, y):
        if operation == "error":
            return self.error is not None
        if operation == "write":
            return self.write(text)
        if operation == "parser":
            self.prog = text
            return
        if operation == "description":
            import argparse
            self.parser = argparse.ArgumentParser(prog=self.prog, description=text)
            return
        if operation in ("help", "metavar", "dest", "default", "nargs"):
            self.options[operation] = text
            return
        if operation == "integer":
            self.options["type"] = int
            return
        if operation == "exclusive":
            self.group = self.parser.add_mutually_exclusive_group()
            return
        if operation in ("argument", "flag", "required", "exclusive_flag"):
            kwargs, self.options = self.options, {}
            if operation in ("flag", "exclusive_flag"):
                kwargs["action"] = "store_true"
            if operation == "required":
                kwargs["required"] = True
            parser = self.group if operation == "exclusive_flag" else self.parser
            parser.add_argument(text, **kwargs)
            return
        if operation == "parse":
            parse = self.parser.parse_intermixed_args if text == "intermixed" else self.parser.parse_args
            self.args = parse(self.argv)
            return
        if self.error is not None and operation != "diff_error":
            return 0
        try:
            return self.step(operation, text, x, y)
        except self.handled as error:
            self.error = error
            return 0

    def write(self, verdict):
        if verdict == "error":
            result = dict(schema_version=1, verdict=verdict, error=str(self.error))
        else:
            result = self.result(verdict)
        print(json.dumps(result, indent=2), file=sys.stdout)
