#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
一路同行 - 规则与工具测试（纯标准库 unittest）

运行：
  python -m unittest discover -s tests -v
"""

import os
import sys
import unittest
from datetime import date

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "scripts"))

import activity_rules as R          # noqa: E402
import send_sms as S                # noqa: E402
import export_data as E             # noqa: E402


def act(**kw):
    base = {
        "id": "act_1", "date": "2026-11-13", "time": "14:00", "city": "南京",
        "location": "玄武湖", "activity_desc": "玄武湖散步", "tags": ["公园"],
        "status": "open", "max_participants": 3, "participants": [],
    }
    base.update(kw)
    return base


class TestNormalize(unittest.TestCase):
    def test_formats(self):
        for raw in ["13800001111", "+86 138-0000-1111", "86-138-0000-1111",
                    "138 0000 1111", "(138)00001111"]:
            self.assertEqual(R.normalize_phone(raw), "13800001111", raw)

    def test_invalid(self):
        for raw in ["bad", "", "12345", None, "12800001111"]:
            self.assertIsNone(R.normalize_phone(raw), raw)

    def test_send_sms_same(self):
        self.assertEqual(S.normalize_phone("+86 139-0000-2222"), "13900002222")


class TestCapacityAndJoin(unittest.TestCase):
    def test_remaining_slots(self):
        a = act(participants=[{"contact": "13800001111"} for _ in range(2)])
        self.assertEqual(R.remaining_slots(a), 1)
        self.assertFalse(R.is_full(a))

    def test_full(self):
        a = act(participants=[{"contact": f"1380000{i}111"} for i in range(3)])
        self.assertTrue(R.is_full(a))

    def test_unlimited(self):
        a = act(max_participants=None, participants=[{"contact": "13800001111"}] * 99)
        self.assertIsNone(R.remaining_slots(a))

    def test_join_ok(self):
        ok, _ = R.can_join(act(), "13900002222", [act()], today=date(2026, 11, 12))
        self.assertTrue(ok)

    def test_join_expired(self):
        ok, reason = R.can_join(act(date="2026-11-01"), "13900002222", [act(date="2026-11-01")],
                                today=date(2026, 11, 12))
        self.assertFalse(ok)
        self.assertIn("过期", reason)

    def test_join_full(self):
        a = act(participants=[{"contact": f"1380000{i}111"} for i in range(3)])
        ok, reason = R.can_join(a, "13900002222", [a], today=date(2026, 11, 12))
        self.assertFalse(ok)
        self.assertIn("满", reason)

    def test_join_duplicate(self):
        a = act(participants=[{"contact": "13800001111"}])
        ok, reason = R.can_join(a, "+86 138-0000-1111", [a], today=date(2026, 11, 12))
        self.assertFalse(ok)
        self.assertIn("已报名", reason)

    def test_join_time_conflict(self):
        target = act(id="act_1")
        other = act(id="act_2", activity_desc="中山陵徒步",
                    participants=[{"contact": "13900002222"}])
        ok, reason = R.can_join(target, "13900002222", [target, other], today=date(2026, 11, 12))
        self.assertFalse(ok)
        self.assertIn("同一时段", reason)

    def test_add_participant_sets_full(self):
        a = act(participants=[{"contact": "13800001111"}, {"contact": "13800002222"}])
        a2 = R.add_participant(a, "丙", "13900003333")
        self.assertEqual(R.participant_count(a2), 3)
        self.assertEqual(a2["status"], "full")
        self.assertEqual(R.participant_count(a), 2)  # 不改入参


class TestLeave(unittest.TestCase):
    def test_leave_ok(self):
        a = act(participants=[{"contact": "13800001111"}], status="full")
        a2, ok, _ = R.leave_activity(a, "+86 138-0000-1111")
        self.assertTrue(ok)
        self.assertEqual(R.participant_count(a2), 0)
        self.assertEqual(a2["status"], "open")

    def test_leave_not_member(self):
        _, ok, reason = R.leave_activity(act(), "13900002222")
        self.assertFalse(ok)
        self.assertIn("不在", reason)


class TestExpired(unittest.TestCase):
    def test_expired(self):
        self.assertTrue(R.is_expired(act(date="2026-11-01"), today=date(2026, 11, 12)))
        self.assertFalse(R.is_expired(act(date="2026-11-12"), today=date(2026, 11, 12)))
        self.assertFalse(R.is_expired(act(date="2026-11-13"), today=date(2026, 11, 12)))


class TestExpenses(unittest.TestCase):
    def test_settle(self):
        total, per, detail = R.settle_expenses(
            [{"name": "车费", "amount": 120, "payer": "叮当"},
             {"name": "门票", "amount": 60, "payer": "小鹿"}], 3)
        self.assertEqual(total, 180)
        self.assertEqual(per, 60.0)
        self.assertEqual(len(detail), 2)

    def test_settle_zero_participants(self):
        total, per, _ = R.settle_expenses([{"name": "x", "amount": 10}], 0)
        self.assertEqual(per, 10.0)  # 至少按 1 人算，避免除零


class TestExportMask(unittest.TestCase):
    def test_mask(self):
        self.assertEqual(E.mask_phone("13800001111"), "138****1111")
        self.assertEqual(E.mask_phone(""), "")


if __name__ == "__main__":
    unittest.main()