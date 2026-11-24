import unittest

from conductor_orca import schema


class SchemaContractTest(unittest.TestCase):
    def test_every_contract_requires_schema_version_one(self):
        for name in schema.SCHEMAS:
            contract = schema.load_schema(name)
            self.assertIn("schema_version", contract.get("required", []), name)
            self.assertEqual(contract["properties"]["schema_version"]["const"], 1, name)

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


class ProviderLimitsContractTest(unittest.TestCase):
    def limits(self, **limits):
        from tests.o2_fixtures import PROVIDERS, clone
        providers = clone(PROVIDERS)
        providers["limits"] = dict({"max_workers_total": 8, "max_workers_per_provider": 2}, **limits)
        return schema.validate(providers, "providers")

    def test_per_provider_zero_is_the_explicit_unlimited_value(self):
        for value in (0, 1, 2, 8):
            with self.subTest(value=value):
                self.assertEqual(self.limits(max_workers_per_provider=value), [])

    def test_per_provider_rejects_bool_negative_and_malformed_values(self):
        for value in (True, False, -1, 1.5, 2.0, "2", "0", None, [2], {}):
            with self.subTest(value=value):
                self.assertTrue(self.limits(max_workers_per_provider=value), repr(value))

    def test_host_total_zero_is_unrestricted_and_positive_keeps_its_meaning(self):
        for value in (0, 1, 8, 50):
            with self.subTest(total=value):
                self.assertEqual(self.limits(max_workers_total=value, max_workers_per_provider=0), [])

    def test_host_total_rejects_bool_negative_and_malformed_and_both_keys_stay_required(self):
        for value in (-1, True, False, "8", "0", 8.0, 0.0, None):
            with self.subTest(total=value):
                self.assertTrue(self.limits(max_workers_total=value), repr(value))
        from tests.o2_fixtures import PROVIDERS, clone
        for key in ("max_workers_total", "max_workers_per_provider"):
            providers = clone(PROVIDERS)
            del providers["limits"][key]
            self.assertTrue(schema.validate(providers, "providers"), key)


if __name__ == "__main__":
    unittest.main()
