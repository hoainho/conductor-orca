import unittest

from conductor_orca import schema


class SchemaContractTest(unittest.TestCase):
    def test_each_contract_pins_its_supported_schema_versions(self):
        for name in schema.SCHEMAS:
            contract = schema.load_schema(name)
            self.assertIn("schema_version", contract.get("required", []), name)
            version = contract["properties"]["schema_version"]
            if name == "jobs":
                self.assertEqual(version["enum"], [1, 2])
            else:
                self.assertEqual(version["const"], 1, name)
        self.assertTrue(schema.validate({"schema_version": 3, "jobs": {}}, "jobs"))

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
