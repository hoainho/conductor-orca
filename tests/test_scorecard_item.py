import json
import os
import subprocess
import unittest
from datetime import datetime, timezone

from conductor_orca import scorecard_item


ROOT = os.path.dirname(os.path.dirname(os.path.realpath(__file__)))
FIXTURE = os.path.join(ROOT, "tests", "fixtures", "scorecard-partial.json")
IDENTITIES = os.path.join(ROOT, "tests", "fixtures", "scorecard-identities.json")
NOW = datetime(2026, 11, 23, 12, 0, tzinfo=timezone.utc)


class ScorecardItemRender(unittest.TestCase):
    def fixture(self):
        with open(FIXTURE, encoding="utf-8") as handle:
            return json.load(handle)

    def test_nonempty_partial_fixture_uses_fixed_mobile_sections_and_known_zeroes(self):
        text = scorecard_item.render(self.fixture(), now=NOW)
        self.assertIn("# Bảng chất lượng O3", text)
        self.assertIn("## Nick · Cá nhân", text)
        self.assertIn("## Vesper · Playpark", text)
        self.assertIn("## SmartOSC", text)
        self.assertIn("Duyệt lần đầu: 0%", text)
        self.assertIn("Lỗi lọt trong 14 ngày: 0", text)
        self.assertIn("chạm owner: 0", text)
        self.assertIn("Duyệt lần đầu: chưa có dữ liệu", text)
        self.assertIn("Hồ sơ này không có", text)

    def test_does_not_expose_metric_identifiers_or_render_name_markup(self):
        data = self.fixture()
        data["profiles"]["personal"]["bot"] = "Nick\n## Ops [West] <script>"
        text = scorecard_item.render(data, now=NOW)
        self.assertNotIn("private/model-id", text)
        self.assertNotIn("<script>", text)
        self.assertNotIn("\n## Ops", text)
        self.assertIn(r"## Nick \#\# Ops \[West\] &lt;script&gt; · Cá nhân", text)
        self.assertIn("Token/task đã nhận · Lập trình", text)

    def test_scorecard_identity_rename_and_company_fallback(self):
        with open(IDENTITIES, encoding="utf-8") as handle:
            text = scorecard_item.render(json.load(handle), now=NOW)
        self.assertIn("## Nick Mới · Cá nhân", text)
        self.assertIn("## Vesper · Playpark", text)
        self.assertIn("## SmartOSC", text)
        self.assertNotIn("Hoài Nhớ", text)
        self.assertNotIn("Thảo Nhi", text)
        self.assertNotIn("Không được hiển thị", text)
        self.assertNotIn("/khong-duoc-hien-thi", text)

    def test_stale_snapshot_is_explicit(self):
        text = scorecard_item.render(
            self.fixture(), now=datetime(2026, 12, 1, 12, 0, tzinfo=timezone.utc))
        self.assertIn("**cũ**", text)

    def test_unavailable_source_does_not_render_upstream_placeholder_zeroes(self):
        data = self.fixture()
        data["note"] = "ledger missing"
        text = scorecard_item.render(data, now=NOW)
        self.assertIn("**không sẵn sàng**", text)
        self.assertNotIn("Mẫu: 0", text)
        self.assertEqual(text.count("không hiển thị số 0 thay cho dữ liệu thiếu"), 3)

    def test_empty_profile_has_known_zero_sample_but_no_invented_rate(self):
        data = self.fixture()
        data["profiles"]["personal"]["current"]["lines"] = 0
        data["profiles"]["personal"]["current"]["accepted"] = 0
        text = scorecard_item.render(data, now=NOW)
        section = text.split("## Nick · Cá nhân", 1)[1].split("## Vesper", 1)[0]
        self.assertIn("Mẫu: 0 task", section)
        self.assertIn("Chưa có mẫu", section)
        self.assertNotIn("Duyệt lần đầu: 0%", section)

    def test_rejects_other_schema_versions(self):
        data = self.fixture()
        data["schema_version"] = 2
        with self.assertRaisesRegex(ValueError, "schema_version 1"):
            scorecard_item.render(data, now=NOW)


class ScorecardItemCli(unittest.TestCase):
    def test_reads_file_and_stdin_in_normal_usage(self):
        command = [os.path.join(ROOT, "bin", "scorecard-item"), "--now", NOW.isoformat()]
        from_file = subprocess.run(command + [FIXTURE], cwd=ROOT, text=True, capture_output=True)
        self.assertEqual(from_file.returncode, 0, from_file.stderr)
        with open(FIXTURE, encoding="utf-8") as handle:
            from_stdin = subprocess.run(command, cwd=ROOT, text=True, stdin=handle, capture_output=True)
        self.assertEqual(from_stdin.returncode, 0, from_stdin.stderr)
        self.assertEqual(from_file.stdout, from_stdin.stdout)


if __name__ == "__main__":
    unittest.main()
