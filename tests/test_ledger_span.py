import json
import os
import tempfile
import unittest

from conductor_orca import ledger_span


class LedgerSpanTest(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.mkdtemp()
        self.ledger = os.path.join(self.directory, "orca-ledger.jsonl")
        self.results = os.path.join(self.directory, "ledger", "*", "result.json")
        self.state = os.path.join(self.directory, "state.json")
        with open(self.ledger, "w") as handle:
            handle.write(json.dumps({"id": "orca-1", "profile": "personal", "status": "ok", "model": "small"}) + "\n")
            handle.write("not json\n")
        path = os.path.join(self.directory, "ledger", "run-1")
        os.makedirs(path)
        with open(os.path.join(path, "result.json"), "w") as handle:
            json.dump({"id": "run-1", "role": "implement", "status": "ok",
                       "resolved_models": ["openai-codex/test"], "provider_slot": "openai-codex",
                       "usage": {"input": 12, "output": 3}, "duration_s": 1.5,
                       "final_text": "must not be emitted"}, handle)
        self.calls = []

    def emitter(self, name, attributes, **kwargs):
        self.calls.append((name, attributes, kwargs))
        return True

    def test_exports_each_record_without_content_and_remembers_success(self):
        result = ledger_span.export(self.ledger, self.results, self.state, emitter=self.emitter)
        self.assertEqual(result["exported"], 2)
        self.assertEqual(len(self.calls), 2)
        attrs = self.calls[1][1]
        self.assertEqual(attrs["gen_ai.request.model"], "openai-codex/test")
        self.assertEqual(attrs["gen_ai.usage.input_tokens"], 12)
        self.assertNotIn("final_text", json.dumps(attrs))
        self.calls.clear()
        again = ledger_span.export(self.ledger, self.results, self.state, emitter=self.emitter)
        self.assertEqual(again, {"exported": 0, "skipped": 2, "failed": 0, "state": self.state})
        self.assertEqual(self.calls, [])

    def test_failed_send_is_not_marked_and_retries(self):
        failed = ledger_span.export(self.ledger, self.results, self.state, emitter=lambda *a, **k: False)
        self.assertEqual(failed["failed"], 2)
        self.assertFalse(os.path.exists(self.state))
        retry = ledger_span.export(self.ledger, self.results, self.state, emitter=self.emitter)
        self.assertEqual(retry["exported"], 2)


if __name__ == "__main__":
    unittest.main()
