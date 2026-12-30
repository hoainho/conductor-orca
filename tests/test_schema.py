import json
from pathlib import Path
import unittest

from conductor_orca import schema


class SchemaContractTest(unittest.TestCase):
    def test_every_contract_requires_schema_version_one(self):
        for name in schema.SCHEMAS:
            contract = schema.load_schema(name)
            self.assertIn("schema_version", contract.get("required", []), name)
            self.assertEqual(contract["properties"]["schema_version"]["const"], 1, name)

    def test_standing_review_approval_profile_contract(self):
        profile = json.loads((Path(__file__).parent / "fixtures/policy/profiles/personal.json").read_text())
        self.assertEqual(schema.validate(profile, "profile"), [])
        approval = {"item": 12, "event": "e3641", "text_sha256": "a1" * 32}
        profile["standing_review_approval"] = approval
        self.assertEqual(schema.validate(profile, "profile"), [])
        for value in (None, {}, dict(approval, item=0), dict(approval, item=True), dict(approval, item="12"),
                      dict(approval, event="event_42"), dict(approval, event="e3641\n"),
                      dict(approval, text_sha256="g" * 64), dict(approval, text_sha256="a" * 63),
                      dict(approval, text_sha256=approval["text_sha256"] + "\n"), dict(approval, extra=True)):
            with self.subTest(approval=value):
                profile["standing_review_approval"] = value
                self.assertTrue(schema.validate(profile, "profile"))

    def test_standing_run_approval_profile_contract(self):
        profile = json.loads((Path(__file__).parent / "fixtures/policy/profiles/personal.json").read_text())
        approval = {"item": 12, "event": "e3641", "text_sha256": "a1" * 32, "repo": "id:fixture",
                    "roles": ["plan", "review"], "until": "2026-12-29T23:59:00+07:00"}
        profile["standing_run_approval"] = approval
        self.assertEqual(schema.validate(profile, "profile"), [])
        for value in (None, {}, dict(approval, item=0), dict(approval, event="event_42"), dict(approval, repo="fixture"),
                      dict(approval, roles=[]), dict(approval, roles=["security"]), dict(approval, until="2026-12-29"),
                      dict(approval, until="2026-12-29T23:59:00"),
                      dict(approval, until="2026-12-29T23:59:00+07:60"), dict(approval, extra=True)):
            with self.subTest(approval=value):
                profile["standing_run_approval"] = value
                self.assertTrue(schema.validate(profile, "profile"))

    def test_delegated_approval_profile_contract(self):
        profile = json.loads((Path(__file__).parent / "fixtures/policy/profiles/personal.json").read_text())
        self.assertEqual(schema.validate(profile, "profile"), [])
        grant = {"item": 487, "event": "e14413", "text_sha256": "AB" * 32,
                 "bot_id": "e91d3982-20f9-42db-8fc0-84ba99f298b4", "wait_minutes": 15}
        self.assertEqual(schema.validate(dict(profile, delegated_approval=grant), "profile"), [])
        for value in (None, {}, dict(grant, bot_id="bad"), dict(grant, bot_id=grant["bot_id"] + "\n"),
                      dict(grant, wait_minutes=14), dict(grant, wait_minutes=True), dict(grant, wait_minutes=15.0),
                      dict(grant, item=True), dict(grant, event="e14413\n"),
                      dict(grant, text_sha256="x" * 64), dict(grant, other=True)):
            with self.subTest(value=value):
                self.assertTrue(schema.validate(dict(profile, delegated_approval=value), "profile"))

    def test_standing_repair_approval_profile_contract(self):
        profile = json.loads((Path(__file__).parent / "fixtures/policy/profiles/personal.json").read_text())
        approval = {"item": 12, "event": "e15021", "text_sha256": "a1" * 32, "repo": "id:fixture",
                    "lineages": ["part-a", "part-b"], "max_round": 5, "until": "2026-12-29T23:59:00+07:00"}
        profile["standing_repair_approval"] = approval
        self.assertEqual(schema.validate(profile, "profile"), [])
        for value in (None, {}, dict(approval, item=0), dict(approval, event="event_42"), dict(approval, repo="fixture"),
                      dict(approval, lineages=[]), dict(approval, lineages=[" "]), dict(approval, lineages=["a", "a"]),
                      dict(approval, max_round=3), dict(approval, max_round=6), dict(approval, until="2026-12-29"),
                      dict(approval, until="2026-12-29T23:59:00"), dict(approval, extra=True)):
            with self.subTest(approval=value):
                profile["standing_repair_approval"] = value
                self.assertTrue(schema.validate(profile, "profile"))

    def test_standing_delivery_approval_profile_contract(self):
        profile = json.loads((Path(__file__).parent / "fixtures/policy/profiles/personal.json").read_text())
        approval = {"item": 527, "event": "e16159", "text_sha256": "a1" * 32,
                    "items": [506, 511], "until": "2026-12-29T23:59:00+07:00"}
        for items in ([506], [1, 2, 3, 4, 5], [506, 511]):
            self.assertEqual(schema.validate(dict(profile, standing_delivery_approval=dict(approval, items=items)),
                                             "profile"), [])
        missing = ({key: value for key, value in approval.items() if key != field} for field in approval)
        for value in (None, [], *missing, dict(approval, item=True), dict(approval, item=0),
                      dict(approval, event="e16159\n"), dict(approval, text_sha256="x" * 64),
                      dict(approval, items="506"), dict(approval, items=[]), dict(approval, items=[506, 506]),
                      dict(approval, items=[1, 2, 3, 4, 5, 6]), dict(approval, items=[True]),
                      dict(approval, items=[506.0]), dict(approval, items=[0]), dict(approval, items=["506"]),
                      dict(approval, until="2026-12-29T23:59:00"), dict(approval, extra=True)):
            with self.subTest(approval=value):
                self.assertTrue(schema.validate(dict(profile, standing_delivery_approval=value), "profile"))

    def test_task_and_report_contracts_validate_realistic_records(self):
        spec = {
            "schema_version": 1, "task": "add gate", "profile": "personal", "repo": "toolkit",
            "role": "implement", "budget": {"max_cost_usd": 2, "max_time": "30m"},
            "files_in_scope": ["bin/gate"],
            "criteria": [{"id": "C1", "text": "gate passes", "level": "unit", "test": "python -m unittest"}],
            "context_pack": "none", "rules": ["test first"],
        }
        report = {
            "schema_version": 1, "result": "done",
            "criteria": [{"id": "C1", "status": "met",
                          "red": {"cmd": "test", "exit": 1}, "green": {"cmd": "test", "exit": 0}}],
            "files_changed": ["bin/gate"], "tests_added": 1, "tests_removed": 0,
            "risks": [], "nano_brain_queries": 1,
        }
        self.assertEqual(schema.validate(spec, "task-spec"), [])
        self.assertEqual(schema.validate(report, "worker-report"), [])


if __name__ == "__main__":
    unittest.main()
