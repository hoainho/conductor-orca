import json
import os
import tempfile
import unittest
from unittest import mock

from conductor_orca import jev
from tests.fakes import make_fake_conductor

Q = {"x": {"type": "choice", "criteria": {"yes": "y", "no": "n"}}, "s": {"type": "score", "criteria": ["a", "b"]}}


class JevAskTest(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.mkdtemp()
        self.log = os.path.join(self.d, "sub", "judge.log")
        self.env = mock.patch.dict(os.environ, {"CONDUCTOR": make_fake_conductor(self.d), "JEV_LOG": self.log})
        self.env.start()
        self.addCleanup(self.env.stop)
        self.telemetry = mock.patch("conductor_orca.jev.otel.emit_span")
        self.telemetry.start()
        self.addCleanup(self.telemetry.stop)

    def lines(self):
        return [json.loads(l) for l in open(self.log)]

    def test_logs_one_line_with_all_fields(self):
        with mock.patch("conductor_orca.jev.otel.emit_span") as emit:
            out = jev.ask(Q, {"t": 1}, profile="alpha", item="7", purpose="lane")
        self.assertEqual(out["answers"]["x"]["choice"], "yes")
        (e,) = self.lines()
        self.assertEqual({"ts", "profile", "item", "purpose", "questions", "answers", "confidence", "latency_s", "tokens"}, set(e) - {"error"})
        self.assertEqual((e["profile"], e["item"], e["purpose"]), ("alpha", "7", "lane"))
        self.assertEqual(e["confidence"], {"x": 0.8, "s": 0.9})
        self.assertEqual(e["latency_s"], 0.25)
        self.assertEqual(e["tokens"], {"input": 10, "output": 2})
        self.assertEqual(e["questions"], Q)
        emit.assert_called_once()
        self.assertEqual(emit.call_args.args[0], "conductor.jev")
        self.assertEqual(emit.call_args.kwargs["profile"], "alpha")

    def test_personal_span_includes_answers_and_nonpersonal_is_metadata_only(self):
        with mock.patch("conductor_orca.jev.otel.emit_span") as emit:
            jev.ask(Q, profile="personal")
        self.assertIn("conductor.answers", emit.call_args.args[1])
        with mock.patch("conductor_orca.jev.otel.emit_span") as emit:
            jev.ask(Q, profile="client-a")
        self.assertNotIn("conductor.answers", emit.call_args.args[1])
        self.assertEqual(emit.call_args.args[1]["conductor.answer_count"], 2)

    def test_appends_every_call(self):
        jev.ask(Q, profile="a")
        jev.ask(Q, profile="b")
        self.assertEqual([e["profile"] for e in self.lines()], ["a", "b"])

    def test_error_raises_logs_and_never_leaks_key(self):
        with mock.patch.dict(os.environ, {"TYPESAFE_API_KEY": "sk-SECRET"}):
            with self.assertRaises(jev.JevError):
                jev.ask({"FAIL": {"type": "noul", "instructions": "i"}}, profile="alpha")
        (e,) = self.lines()
        self.assertIsNone(e["answers"])
        self.assertIn("error", e)
        # the fake leaks nothing from the env; the wrapper itself never reads or writes the key
        self.assertNotIn("TYPESAFE_API_KEY", json.dumps(e))

    def test_unparseable_output_is_an_error(self):
        with self.assertRaises(jev.JevError):
            jev.ask({"GARBAGE": {"type": "noul", "instructions": "i"}})

    def test_cli_exit_codes(self):
        import io
        from contextlib import redirect_stdout, redirect_stderr
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            rc = jev.main(["--questions", json.dumps(Q), "--profile", "alpha"])
        self.assertEqual(rc, 0)
        self.assertEqual(json.loads(out.getvalue())["model"], "jev-test")
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            rc = jev.main(["--questions", json.dumps({"FAIL": {"type": "noul", "instructions": "i"}})])
        self.assertEqual(rc, 1)
        self.assertIn("jev-ask:", err.getvalue())

    def test_questions_file(self):
        import io
        from contextlib import redirect_stdout
        p = os.path.join(self.d, "q.json")
        json.dump(Q, open(p, "w"))
        with redirect_stdout(io.StringIO()):
            self.assertEqual(jev.main(["--questions", p]), 0)
        self.assertEqual(self.lines()[-1]["questions"], Q)


if __name__ == "__main__":
    unittest.main()
