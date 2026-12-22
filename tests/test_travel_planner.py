#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
一路同行 - 旅行规划引擎测试（纯标准库 unittest）

运行：
  python3 -m unittest tests.test_travel_planner -v
"""

import copy
import os
import sys
import unittest
from datetime import date, datetime

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "scripts"))
sys.path.insert(0, ROOT)

import travel_planner as PL  # noqa: E402
import travel_providers as P  # noqa: E402

EXAMPLE = "我目前在广州，要去杭州玩 5 天，预算 5000 元，人数 3 人"
START = "2026-12-23"


def make_client(env=None, fetch_json=None):
    return P.ProviderClient(env=env if env is not None else {},
                            fetch_json=fetch_json,
                            clock=lambda: 1700000000.0,
                            sleep=lambda _s: None)


def example():
    return PL.generate_itinerary("广州", "杭州", 5, 5000, 3,
                                 start_date=START, client=make_client())


def all_items(it):
    for day in it["days"]:
        for item in day["items"]:
            yield day, item


class TestParseRequest(unittest.TestCase):
    def test_example_sentence(self):
        parsed = PL.parse_request(EXAMPLE)
        self.assertEqual(parsed["origin"], "广州")
        self.assertEqual(parsed["destination"], "杭州")
        self.assertEqual(parsed["days"], 5)
        self.assertEqual(parsed["budget"], 5000.0)
        self.assertEqual(parsed["people"], 3)

    def test_alternate_phrasing(self):
        parsed = PL.parse_request("从上海出发去成都玩3天，2人，预算4000元")
        self.assertEqual(parsed["origin"], "上海")
        self.assertEqual(parsed["destination"], "成都")
        self.assertEqual(parsed["days"], 3)
        self.assertEqual(parsed["budget"], 4000.0)
        self.assertEqual(parsed["people"], 2)

    def test_missing_fields_are_none(self):
        parsed = PL.parse_request("想去杭州玩")
        self.assertEqual(parsed["destination"], "杭州")
        self.assertIsNone(parsed["origin"])
        self.assertIsNone(parsed["days"])
        self.assertIsNone(parsed["budget"])
        self.assertIsNone(parsed["people"])

    def test_budget_wu_unit(self):
        parsed = PL.parse_request("从广州去杭州 5 天，预算 1 万元，人数 4 人")
        self.assertEqual(parsed["budget"], 10000.0)
        self.assertEqual(parsed["people"], 4)

    def test_no_punctuation_input(self):
        parsed = PL.parse_request("我目前在广州要去杭州玩5天，预算5000元，人数3人")
        self.assertEqual(parsed["origin"], "广州")
        self.assertEqual(parsed["destination"], "杭州")
        self.assertEqual(parsed["days"], 5)
        self.assertEqual(parsed["budget"], 5000.0)
        self.assertEqual(parsed["people"], 3)
        it = PL.generate_itinerary(parsed["origin"], parsed["destination"], parsed["days"],
                                   parsed["budget"], parsed["people"],
                                   start_date=START, client=make_client())
        self.assertAlmostEqual(it["summary"]["total"], 10470.0, places=2)

    def test_from_a_to_b_phrasing(self):
        parsed = PL.parse_request("从广州到杭州玩5天，预算5000元，人数3人")
        self.assertEqual(parsed["origin"], "广州")
        self.assertEqual(parsed["destination"], "杭州")
        self.assertEqual(parsed["days"], 5)
        self.assertEqual(parsed["budget"], 5000.0)
        self.assertEqual(parsed["people"], 3)

    def test_chinese_budget_numeral(self):
        parsed = PL.parse_request("从广州到杭州玩5天，预算五千元，人数2人")
        self.assertEqual(parsed["origin"], "广州")
        self.assertEqual(parsed["destination"], "杭州")
        self.assertEqual(parsed["budget"], 5000.0)
        parsed = PL.parse_request("从广州到杭州玩5天，预算一万五千元，人数2人")
        self.assertEqual(parsed["budget"], 15000.0)


class TestGenerateExample(unittest.TestCase):
    def test_trip_meta_and_days(self):
        it = example()
        trip = it["trip"]
        self.assertEqual(trip["origin"], "广州")
        self.assertEqual(trip["destination"], "杭州")
        self.assertEqual(trip["days"], 5)
        self.assertEqual(trip["budget"], 5000.0)
        self.assertEqual(trip["people"], 3)
        self.assertEqual(trip["start_date"], START)
        self.assertEqual(len(it["days"]), 5)
        self.assertEqual([d["day"] for d in it["days"]], [1, 2, 3, 4, 5])
        self.assertEqual(it["days"][0]["date"], "2026-12-23")
        self.assertEqual(it["days"][-1]["date"], "2026-12-27")
        for d in it["days"]:
            self.assertTrue(d["title"].startswith("第%d天" % d["day"]))
            self.assertTrue(d["items"], "每天必须有行程项")

    def test_categories_present_every_day_and_order(self):
        it = example()
        for d in it["days"]:
            cats = {i["category"] for i in d["items"]}
            self.assertIn("food", cats)
            self.assertTrue(cats <= {"transport", "lodging", "tickets", "food", "other"})
        # 首日有去程交通与住宿，末日有返程交通且无住宿
        self.assertTrue(any("去程" in i["name"] for i in it["days"][0]["items"]))
        self.assertTrue(any("返程" in i["name"] for i in it["days"][-1]["items"]))
        self.assertTrue(any(i["category"] == "lodging" for i in it["days"][0]["items"]))
        self.assertFalse(any(i["category"] == "lodging" for i in it["days"][-1]["items"]))

    def test_transport_lodging_tickets_amounts(self):
        it = example()
        # 去程 + 返程：高铁二等座 720/人 × 3 人 × 2 程
        intercity = [i for _, i in all_items(it) if i["category"] == "transport" and "高铁" in i["name"]]
        self.assertEqual(len(intercity), 2)
        for i in intercity:
            self.assertEqual(i["unit_price"], 720.0)
            self.assertEqual(i["quantity"], 3)
            self.assertEqual(i["amount"], 2160.0)
            self.assertIn("广州", i["name"])
        # 3 人 → 2 间房，4 晚：全季 420/间/晚（中位价）
        lodging = [i for _, i in all_items(it) if i["category"] == "lodging"]
        self.assertEqual(len(lodging), 4)
        for i in lodging:
            self.assertEqual(i["unit_price"], 420.0)
            self.assertEqual(i["quantity"], 2)
            self.assertEqual(i["amount"], 840.0)
            self.assertIn("间", i["unit"])
        # 门票：5 天按 1+2+2+2+1 = 8 个景点，按人数计
        tickets = [i for _, i in all_items(it) if i["category"] == "tickets" and i["name"].startswith("门票：")]
        self.assertEqual(len(tickets), 8)
        self.assertEqual(sum(t["amount"] for t in tickets), 780.0)
        free = [t for t in tickets if t["unit_price"] == 0]
        self.assertTrue(free, "应包含免费景点")
        # 开放信息在门票项上
        for t in tickets:
            self.assertTrue(t.get("hours"))

    def test_meals_and_local_transport(self):
        it = example()
        meals = [i for _, i in all_items(it) if i["category"] == "food"]
        # day1: 午/晚; day2-4: 早/午/晚; day5: 早/午 → 2 + 9 + 2 = 13
        self.assertEqual(len(meals), 13)
        self.assertTrue(any(m["name"].startswith("午餐") for m in it["days"][0]["items"]))
        self.assertFalse(any(m["name"].startswith("早餐") for m in it["days"][0]["items"]))
        self.assertFalse(any(m["name"].startswith("晚餐") for m in it["days"][-1]["items"]))
        local = [i for _, i in all_items(it) if "市内交通" in i["name"]]
        self.assertEqual(len(local), 5)
        self.assertTrue(all(i["quantity"] == 3 for i in local))

    def test_price_metadata_on_every_item(self):
        it = example()
        for _, item in all_items(it):
            self.assertIn(item["price_type"], ("reference", "live", "manual"))
            self.assertTrue(item["source"])
            self.assertTrue(item["fetched_at"])
            datetime.fromisoformat(item["fetched_at"])
            self.assertAlmostEqual(item["amount"], round(item["unit_price"] * item["quantity"], 2), places=2)
        self.assertTrue(any(i["price_type"] == "reference" for _, i in all_items(it)))

    def test_budget_summary_and_over_budget(self):
        it = example()
        summary = it["summary"]
        self.assertEqual(summary["budget"], 5000.0)
        self.assertEqual(summary["by_category"]["transport"]["label"], "交通")
        self.assertEqual(summary["by_category"]["lodging"]["label"], "住宿")
        self.assertEqual(summary["by_category"]["tickets"]["label"], "门票")
        self.assertEqual(summary["by_category"]["food"]["label"], "餐饮")
        self.assertEqual(summary["by_category"]["other"]["label"], "其他")
        self.assertAlmostEqual(summary["by_category"]["transport"]["amount"], 4320.0 + 375.0, places=2)
        self.assertAlmostEqual(summary["by_category"]["lodging"]["amount"], 3360.0, places=2)
        self.assertAlmostEqual(summary["by_category"]["tickets"]["amount"], 780.0, places=2)
        self.assertAlmostEqual(summary["by_category"]["food"]["amount"], 1635.0, places=2)
        self.assertAlmostEqual(summary["by_category"]["other"]["amount"], 0.0, places=2)
        self.assertAlmostEqual(summary["total"], 10470.0, places=2)
        self.assertTrue(summary["over_budget"])
        self.assertAlmostEqual(summary["over_amount"], 5470.0, places=2)
        self.assertAlmostEqual(summary["remaining"], -5470.0, places=2)
        self.assertAlmostEqual(summary["per_person"], 3490.0, places=2)
        self.assertIn("超支", summary["over_budget_tip"])
        self.assertEqual(summarize_amounts(it), round(summary["total"], 2))
        self.assertEqual(summary["price_breakdown"]["reference"] > 0, True)
        self.assertEqual(summary["price_breakdown"]["manual"], 0)

    def test_within_budget(self):
        it = PL.generate_itinerary("广州", "杭州", 5, 20000, 3,
                                   start_date=START, client=make_client())
        s = it["summary"]
        self.assertFalse(s["over_budget"])
        self.assertGreater(s["remaining"], 0)
        self.assertIn(s["over_budget_tip"], ("", None))
        self.assertEqual(s["over_amount"], 0.0)

    def test_warnings_mention_reference_fallback(self):
        it = example()
        self.assertTrue(any("参考价" in w for w in it["warnings"]))

    def test_single_day_trip(self):
        it = PL.generate_itinerary("广州", "杭州", 1, 3000, 2,
                                   start_date=START, client=make_client())
        self.assertEqual(len(it["days"]), 1)
        self.assertFalse(any(i["category"] == "lodging" for i in it["days"][0]["items"]))
        self.assertTrue(any("去程" in i["name"] for i in it["days"][0]["items"]))
        self.assertTrue(any("返程" in i["name"] for i in it["days"][0]["items"]))

    def test_invalid_inputs(self):
        client = make_client()
        with self.assertRaises(ValueError):
            PL.generate_itinerary("", "杭州", 5, 5000, 3, client=client)
        with self.assertRaises(ValueError):
            PL.generate_itinerary("广州", "杭州", 0, 5000, 3, client=client)
        with self.assertRaises(ValueError):
            PL.generate_itinerary("广州", "杭州", 5, -1, 3, client=client)
        with self.assertRaises(ValueError):
            PL.generate_itinerary("广州", "杭州", 5, 5000, 0, client=client)

    def test_days_people_type_and_upper_bounds(self):
        client = make_client()
        with self.assertRaises(ValueError):
            PL.generate_itinerary("广州", "杭州", True, 5000, 3, client=client)
        with self.assertRaises(ValueError):
            PL.generate_itinerary("广州", "杭州", 5, 5000, True, client=client)
        with self.assertRaises(ValueError):
            PL.generate_itinerary("广州", "杭州", 5.5, 5000, 3, client=client)
        with self.assertRaises(ValueError):
            PL.generate_itinerary("广州", "杭州", 61, 5000, 3, client=client)
        with self.assertRaises(ValueError):
            PL.generate_itinerary("广州", "杭州", 5, 5000, 101, client=client)

    def test_unknown_city_degrades_not_crash(self):
        it = PL.generate_itinerary("火星", "月球", 3, 5000, 2,
                                   start_date=START, client=make_client())
        self.assertEqual(len(it["days"]), 3)
        self.assertGreater(it["summary"]["total"], 0)

    def test_live_hotel_price_used_when_available(self):
        env = {
            "TRAVEL_HOTEL_API_ENABLED": "1",
            "TRAVEL_HOTEL_API_URL": "https://hotel.example.com/api/v1/prices",
            "TRAVEL_HOTEL_API_KEY": "k",
        }

        def fake_fetch(url, headers, timeout):
            return {"hotels": [
                {"name": "实时测试酒店A", "room_type": "双床房", "price_per_room_night": 300},
                {"name": "实时测试酒店B", "room_type": "双床房", "price_per_room_night": 500},
            ]}

        client = make_client(env=env, fetch_json=fake_fetch)
        it = PL.generate_itinerary("广州", "杭州", 3, 5000, 2,
                                   start_date=START, client=client)
        lodging = [i for _, i in all_items(it) if i["category"] == "lodging"]
        self.assertTrue(lodging)
        for i in lodging:
            self.assertEqual(i["price_type"], "live")
            self.assertIn("hotel.example.com", i["source"])
        self.assertIn("实时测试酒店", lodging[0]["name"])


class TestApplyOpsAndRecalculate(unittest.TestCase):
    def test_add_update_delete_recalc(self):
        it = example()
        before = it["summary"]["total"]
        before_food = it["summary"]["by_category"]["food"]["amount"]

        it = PL.apply_ops(it, [{"op": "add", "day": 2, "item": {
            "name": "夜宵：片儿川", "category": "food", "unit": "人",
            "unit_price": 30, "quantity": 3, "note": "手动添加"}}])
        added = [i for i in it["days"][1]["items"] if i["name"] == "夜宵：片儿川"]
        self.assertEqual(len(added), 1)
        added = added[0]
        self.assertEqual(added["amount"], 90.0)
        self.assertEqual(added["price_type"], "manual")
        self.assertEqual(added["source"], "手动编辑")
        datetime.fromisoformat(added["fetched_at"])
        self.assertAlmostEqual(it["summary"]["total"], before + 90.0, places=2)
        self.assertAlmostEqual(it["summary"]["by_category"]["food"]["amount"], before_food + 90.0, places=2)
        self.assertEqual(it["summary"]["price_breakdown"]["manual"], 1)

        # 修改单价与数量
        it = PL.apply_ops(it, [{"op": "update", "item_id": added["id"],
                                "fields": {"unit_price": 40, "quantity": 3}}])
        updated = _find(it, added["id"])
        self.assertEqual(updated["amount"], 120.0)
        self.assertAlmostEqual(it["summary"]["total"], before + 120.0, places=2)

        # 删除后恢复
        it = PL.apply_ops(it, [{"op": "delete", "item_id": added["id"]}])
        self.assertAlmostEqual(it["summary"]["total"], before, places=2)
        self.assertEqual(_count(it, added["id"]), 0)

    def test_update_quantity_only_keeps_price_type(self):
        it = example()
        target = [i for _, i in all_items(it) if i["category"] == "tickets" and i["name"].startswith("门票")
          and i["unit_price"] > 0][0]
        original_total = it["summary"]["total"]
        it = PL.apply_ops(it, [{"op": "update", "item_id": target["id"],
                                "fields": {"quantity": target["quantity"] + 1}}])
        updated = _find(it, target["id"])
        self.assertEqual(updated["price_type"], target["price_type"])
        self.assertAlmostEqual(it["summary"]["total"], original_total + updated["unit_price"], places=2)

    def test_move_item_across_days(self):
        it = example()
        food = [i for i in it["days"][1]["items"] if i["category"] == "food"][0]
        it = PL.apply_ops(it, [{"op": "move", "item_id": food["id"], "day": 3, "index": 0}])
        self.assertEqual(_count(it, food["id"]), 1)
        self.assertEqual(it["days"][2]["items"][0]["id"], food["id"])
        self.assertFalse(any(i["id"] == food["id"] for i in it["days"][1]["items"]))
        # 金额不变
        self.assertAlmostEqual(it["summary"]["total"], example()["summary"]["total"], places=2)

    def test_invalid_ops_rejected(self):
        it = example()
        with self.assertRaises(ValueError):
            PL.apply_ops(it, [{"op": "add", "day": 99, "item": {"name": "x", "category": "food",
                                                                 "unit_price": 1, "quantity": 1}}])
        with self.assertRaises(ValueError):
            PL.apply_ops(it, [{"op": "add", "day": 1, "item": {"name": "", "category": "food",
                                                                 "unit_price": 1, "quantity": 1}}])
        with self.assertRaises(ValueError):
            PL.apply_ops(it, [{"op": "add", "day": 1, "item": {"name": "x", "category": "badcat",
                                                                 "unit_price": 1, "quantity": 1}}])
        with self.assertRaises(ValueError):
            PL.apply_ops(it, [{"op": "update", "item_id": "missing", "fields": {"quantity": 2}}])
        with self.assertRaises(ValueError):
            PL.apply_ops(it, [{"op": "delete", "item_id": "missing"}])
        with self.assertRaises(ValueError):
            PL.apply_ops(it, [{"op": "update", "item_id": it["days"][0]["items"][0]["id"],
                               "fields": {"unit_price": -5}}])
        with self.assertRaises(ValueError):
            PL.apply_ops(it, [{"op": "unknown"}])
        # 原行程不应被破坏
        self.assertEqual(len(it["days"]), 5)

    def test_recalculate_pure(self):
        it = example()
        it2 = copy.deepcopy(it)
        it2["days"][0]["items"][0]["unit_price"] = 999
        out = PL.recalculate(it2)
        self.assertEqual(_find(out, out["days"][0]["items"][0]["id"])["amount"],
                         round(999 * out["days"][0]["items"][0]["quantity"], 2))


class TestTextAndCli(unittest.TestCase):
    def test_format_text(self):
        text = PL.format_itinerary_text(example())
        self.assertIn("广州", text)
        self.assertIn("杭州", text)
        self.assertIn("第1天", text)
        self.assertIn("预算", text)
        self.assertIn("超支", text)
        self.assertIn("参考价", text)
        self.assertIn("获取时间", text)

    def test_cli_json_mode(self):
        out = PL.run_cli([EXAMPLE, "--json", "--start-date", START])
        import json
        data = json.loads(out)
        self.assertEqual(data["trip"]["destination"], "杭州")
        self.assertEqual(len(data["days"]), 5)


def _find(it, item_id):
    for _, item in all_items(it):
        if item["id"] == item_id:
            return item
    raise AssertionError("未找到 item %s" % item_id)


def _count(it, item_id):
    return sum(1 for _, item in all_items(it) if item["id"] == item_id)


def summarize_amounts(it):
    return round(sum(item["amount"] for _, item in all_items(it)), 2)


if __name__ == "__main__":
    unittest.main()