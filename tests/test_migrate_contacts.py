#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""tests for migrate_contacts（存量联系方式迁移）"""

import copy
import io
import json
import os
import sys
import tempfile
import unittest
from contextlib import redirect_stdout

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "scripts"))

import migrate_contacts
from crypto_utils import decrypt_contact

TEST_KEY = "9WtWKyAS_s8onjV-kS7JCG07-rsfrrwr0l2wrQtT6OA="

SAMPLE = {
    "activities": [
        {
            "id": "act_test_001",
            "creator": {"name": "叮当", "gender": "男", "contact": "18888652356"},
            "participants": [
                {"name": "叮当", "gender": "男", "contact": "18888652356", "joined_at": "2026-07-23T11:31:00+08:00"},
                {"name": "小鹿", "gender": "女", "contact": "13900001112", "joined_at": "2026-07-22T09:00:00+08:00"},
            ],
        },
        {
            "id": "act_test_002",
            "creator": {"name": "书生", "gender": "男", "contact": "book@reader.com"},
            "participants": [],
        },
    ],
    "meta": {"last_updated": "2026-07-23T14:58:27+08:00", "total_activities": 2},
}


class MigrationTestBase(unittest.TestCase):
    def setUp(self):
        os.environ["CONTACT_ENCRYPTION_KEY"] = TEST_KEY
        self.tmpdir = tempfile.mkdtemp(prefix="migrate_test_")
        self.data_path = os.path.join(self.tmpdir, "activities.json")
        with open(self.data_path, "w", encoding="utf-8") as f:
            json.dump(copy.deepcopy(SAMPLE), f, ensure_ascii=False)

    def tearDown(self):
        for name in os.listdir(self.tmpdir):
            os.unlink(os.path.join(self.tmpdir, name))
        os.rmdir(self.tmpdir)

    def read_data(self):
        with open(self.data_path, "r", encoding="utf-8") as f:
            return json.load(f)

    def raw_text(self):
        with open(self.data_path, "r", encoding="utf-8") as f:
            return f.read()


class TestMigrate(MigrationTestBase):
    def test_migrate_converts_contact_to_dual_fields(self):
        rc = migrate_contacts.main(["--data", self.data_path])
        self.assertEqual(rc, 0)
        data = self.read_data()
        act1 = data["activities"][0]
        creator = act1["creator"]
        self.assertNotIn("contact", creator)
        self.assertEqual(creator["contact_masked"], "188****2356")
        self.assertTrue(creator["contact_encrypted"])
        self.assertNotIn("18888652356", creator["contact_encrypted"])
        self.assertEqual(decrypt_contact(creator["contact_encrypted"]), "18888652356")
        p2 = act1["participants"][1]
        self.assertEqual(p2["contact_masked"], "139****1112")
        self.assertEqual(decrypt_contact(p2["contact_encrypted"]), "13900001112")
        act2_creator = data["activities"][1]["creator"]
        self.assertEqual(act2_creator["contact_masked"], "b****@reader.com")

    def test_migrated_file_has_no_plaintext_phone(self):
        migrate_contacts.main(["--data", self.data_path])
        import re
        self.assertIsNone(re.search(r"1[3-9]\d{9}", self.raw_text()))

    def test_idempotent_second_run_skips(self):
        first = migrate_contacts.main(["--data", self.data_path])
        self.assertEqual(first, 0)
        snapshot = self.raw_text()
        second = migrate_contacts.main(["--data", self.data_path])
        self.assertEqual(second, 0)  # already_migrated 正常退出
        self.assertEqual(snapshot, self.raw_text())  # 文件未被改动

    def test_backup_created(self):
        backup_path = self.data_path + ".bak"
        self.assertFalse(os.path.exists(backup_path))
        migrate_contacts.main(["--data", self.data_path])
        self.assertTrue(os.path.exists(backup_path))
        with open(backup_path, "r", encoding="utf-8") as f:
            backup = json.load(f)
        # 备份保留明文（供回滚）
        self.assertEqual(backup["activities"][0]["creator"]["contact"], "18888652356")

    def test_dry_run_does_not_write(self):
        snapshot = self.raw_text()
        rc = migrate_contacts.main(["--data", self.data_path, "--dry-run"])
        self.assertEqual(rc, 0)
        self.assertEqual(snapshot, self.raw_text())
        self.assertFalse(os.path.exists(self.data_path + ".bak"))

    def test_other_fields_untouched(self):
        before = self.read_data()
        migrate_contacts.main(["--data", self.data_path])
        after = self.read_data()
        self.assertEqual(before["meta"], after["meta"])
        self.assertEqual(before["activities"][0]["id"], after["activities"][0]["id"])
        self.assertEqual(
            before["activities"][0]["participants"][0]["joined_at"],
            after["activities"][0]["participants"][0]["joined_at"],
        )

    def test_missing_key_aborts_without_write(self):
        os.environ.pop("CONTACT_ENCRYPTION_KEY", None)
        snapshot = self.raw_text()
        rc = migrate_contacts.main(["--data", self.data_path])
        self.assertEqual(rc, 3)
        self.assertEqual(snapshot, self.raw_text())

    def test_missing_data_file_returns_error(self):
        rc = migrate_contacts.main(["--data", os.path.join(self.tmpdir, "nope.json")])
        self.assertEqual(rc, 2)

    def test_dry_run_records_format_activity_then_person(self):
        """records 语义回归：每条记录应为 `<activity_id> -> <person_key>`。

        （审查修复）此前推导式 `for who, where in ...` 解包顺序颠倒，
        输出成 `person_key -> activity_id`，与本字段「哪个活动的哪个人被迁移」语义相反。
        """
        buf = io.StringIO()
        with redirect_stdout(buf):
            rc = migrate_contacts.main(["--data", self.data_path, "--dry-run"])
        self.assertEqual(rc, 0)
        payload = json.loads(buf.getvalue())
        records = payload["records"]
        self.assertEqual(len(records), 4)
        # tuple=(activity_id, person_key) → 输出 activity_id -> person_key
        self.assertEqual(records[0], "act_test_001 -> creator")
        self.assertIn("act_test_001 -> participants[0]", records)
        self.assertIn("act_test_001 -> participants[1]", records)
        self.assertIn("act_test_002 -> creator", records)
        for record in records:
            activity_id, _, person_key = record.partition(" -> ")
            self.assertTrue(activity_id.startswith("act_test_"))
            self.assertTrue(person_key == "creator" or person_key.startswith("participants["))

    def test_migrated_records_format_activity_then_person(self):
        """正式迁移输出的 records 与 dry-run 同语义：activity_id -> person_key。"""
        buf = io.StringIO()
        with redirect_stdout(buf):
            rc = migrate_contacts.main(["--data", self.data_path, "--no-backup"])
        self.assertEqual(rc, 0)
        payload = json.loads(buf.getvalue())
        records = payload["records"]
        self.assertEqual(records[0], "act_test_001 -> creator")
        self.assertEqual(records[-1], "act_test_002 -> creator")


if __name__ == "__main__":
    unittest.main()