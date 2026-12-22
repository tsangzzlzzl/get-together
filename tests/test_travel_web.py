#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
一路同行 - 本地 Web 服务端到端测试（纯标准库 unittest）

启动真实本地服务器（127.0.0.1 随机端口），通过 HTTP 验证页面、生成、编辑与实时重算。

运行：
  python3 -m unittest tests.test_travel_web -v
"""

import json
import os
import sys
import threading
import unittest
from urllib.error import HTTPError
from urllib.request import Request, urlopen

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "scripts"))
sys.path.insert(0, ROOT)

import travel_providers as P  # noqa: E402
import travel_web as W  # noqa: E402

START = "2026-12-23"
EXAMPLE_PAYLOAD = {"origin": "广州", "destination": "杭州", "days": 5,
                   "budget": 5000, "people": 3, "start_date": START}
EXAMPLE_TEXT = "我目前在广州，要去杭州玩 5 天，预算 5000 元，人数 3 人"


def make_client():
    return P.ProviderClient(env={}, clock=lambda: 1700000000.0, sleep=lambda _s: None)


def http(port, path, method="GET", payload=None, raw_body=None):
    data = raw_body
    headers = {}
    if payload is not None:
        data = json.dumps(payload).encode("utf-8")
    if data is not None:
        headers["Content-Type"] = "application/json"
    req = Request("http://127.0.0.1:%d%s" % (port, path), data=data, headers=headers, method=method)
    try:
        with urlopen(req, timeout=5) as resp:
            return resp.status, resp.headers.get("Content-Type", ""), resp.read().decode("utf-8")
    except HTTPError as exc:
        return exc.code, exc.headers.get("Content-Type", ""), exc.read().decode("utf-8")


def json_body(text):
    return json.loads(text)


class WebServerCase(unittest.TestCase):
    def setUp(self):
        self.server = W.create_server("127.0.0.1", 0, client=make_client())
        self.port = self.server.server_address[1]
        self.thread = threading.Thread(target=self.server.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True)
        self.thread.start()

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=3)


class TestPageAndGenerate(WebServerCase):
    def test_index_page(self):
        status, ctype, body = http(self.port, "/")
        self.assertEqual(status, 200)
        self.assertIn("text/html", ctype)
        for token in ("出发地", "目的地", "天数", "总预算", "人数", "生成行程",
                      "实时价", "参考价", "手动编辑", "/api/generate", "/api/itinerary/edit"):
            self.assertIn(token, body)

    def test_itinerary_not_generated(self):
        status, ctype, body = http(self.port, "/api/itinerary")
        self.assertEqual(status, 404)
        self.assertIn("application/json", ctype)
        self.assertFalse(json_body(body)["ok"])

    def test_generate_and_fetch(self):
        status, _, body = http(self.port, "/api/generate", "POST", EXAMPLE_PAYLOAD)
        self.assertEqual(status, 200)
        data = json_body(body)
        self.assertTrue(data["ok"])
        it = data["itinerary"]
        self.assertEqual(len(it["days"]), 5)
        self.assertEqual(it["trip"]["destination"], "杭州")
        self.assertTrue(it["summary"]["over_budget"])
        self.assertAlmostEqual(it["summary"]["total"], 10470.0, places=2)

        status, _, body2 = http(self.port, "/api/itinerary")
        self.assertEqual(status, 200)
        self.assertEqual(json_body(body2)["itinerary"]["summary"]["total"], it["summary"]["total"])

    def test_generate_from_text(self):
        status, _, body = http(self.port, "/api/generate", "POST", {"text": EXAMPLE_TEXT, "start_date": START})
        self.assertEqual(status, 200)
        it = json_body(body)["itinerary"]
        self.assertEqual(it["trip"]["origin"], "广州")
        self.assertEqual(it["trip"]["people"], 3)

    def test_generate_validation_errors(self):
        bad = dict(EXAMPLE_PAYLOAD)
        bad["destination"] = ""
        status, _, body = http(self.port, "/api/generate", "POST", bad)
        self.assertEqual(status, 400)
        self.assertFalse(json_body(body)["ok"])

        bad2 = dict(EXAMPLE_PAYLOAD)
        bad2["days"] = 0
        status, _, body = http(self.port, "/api/generate", "POST", bad2)
        self.assertEqual(status, 400)

        status, _, body = http(self.port, "/api/generate", "POST", raw_body=b"{not-json")
        self.assertEqual(status, 400)
        self.assertFalse(json_body(body)["ok"])

        status, _, body = http(self.port, "/api/generate", "POST", [1, 2, 3])
        self.assertEqual(status, 400)

    def test_unknown_route_404(self):
        status, ctype, body = http(self.port, "/api/nope")
        self.assertEqual(status, 404)
        self.assertIn("application/json", ctype)
        self.assertFalse(json_body(body)["ok"])


class TestEditAndRecalculate(WebServerCase):
    def setUp(self):
        super().setUp()
        status, _, body = http(self.port, "/api/generate", "POST", EXAMPLE_PAYLOAD)
        self.assertEqual(status, 200)
        self.it = json_body(body)["itinerary"]
        self.base_total = self.it["summary"]["total"]
        self.base_food = self.it["summary"]["by_category"]["food"]["amount"]

    def edit(self, ops):
        status, _, body = http(self.port, "/api/itinerary/edit", "POST", {"ops": ops})
        self.assertEqual(status, 200, body)
        data = json_body(body)
        self.assertTrue(data["ok"])
        return data["itinerary"]

    @staticmethod
    def find(it, item_id):
        for day in it["days"]:
            for item in day["items"]:
                if item["id"] == item_id:
                    return day, item
        return None, None

    def test_add_update_delete_flow(self):
        it = self.edit([{"op": "add", "day": 2, "item": {
            "name": "夜宵：片儿川", "category": "food", "unit": "人",
            "unit_price": 30, "quantity": 3}}])
        day, added = self.find(it, "d2-custom-1")
        self.assertIsNotNone(added)
        self.assertEqual(day["day"], 2)
        self.assertEqual(added["amount"], 90.0)
        self.assertEqual(added["price_type"], "manual")
        self.assertEqual(added["source"], "手动编辑")
        self.assertAlmostEqual(it["summary"]["total"], self.base_total + 90.0, places=2)
        self.assertAlmostEqual(it["summary"]["by_category"]["food"]["amount"], self.base_food + 90.0, places=2)
        self.assertEqual(it["summary"]["price_breakdown"]["manual"], 1)

        # 修改单价：金额与汇总实时更新
        it = self.edit([{"op": "update", "item_id": "d2-custom-1", "fields": {"unit_price": 40}}])
        _, updated = self.find(it, "d2-custom-1")
        self.assertEqual(updated["amount"], 120.0)
        self.assertAlmostEqual(it["summary"]["total"], self.base_total + 120.0, places=2)

        # 修改分类为「其他」：分类汇总联动
        it = self.edit([{"op": "update", "item_id": "d2-custom-1", "fields": {"category": "other"}}])
        self.assertAlmostEqual(it["summary"]["by_category"]["food"]["amount"], self.base_food, places=2)
        self.assertAlmostEqual(it["summary"]["by_category"]["other"]["amount"], 120.0, places=2)

        # 移动到第 3 天首位
        it = self.edit([{"op": "move", "item_id": "d2-custom-1", "day": 3, "index": 0}])
        day3 = [d for d in it["days"] if d["day"] == 3][0]
        self.assertEqual(day3["items"][0]["id"], "d2-custom-1")
        day2 = [d for d in it["days"] if d["day"] == 2][0]
        self.assertFalse(any(i["id"] == "d2-custom-1" for i in day2["items"]))
        self.assertAlmostEqual(it["summary"]["total"], self.base_total + 120.0, places=2)

        # 删除后恢复初始汇总
        it = self.edit([{"op": "delete", "item_id": "d2-custom-1"}])
        self.assertAlmostEqual(it["summary"]["total"], self.base_total, places=2)
        self.assertEqual(it["summary"]["price_breakdown"]["manual"], 0)

    def test_multiple_ops_in_one_request(self):
        it = self.edit([
            {"op": "add", "day": 1, "item": {"name": "雨伞", "category": "other",
                                              "unit": "把", "unit_price": 15, "quantity": 2}},
            {"op": "add", "day": 5, "item": {"name": "伴手礼", "category": "other",
                                              "unit": "份", "unit_price": 50, "quantity": 1}},
        ])
        self.assertAlmostEqual(it["summary"]["by_category"]["other"]["amount"], 80.0, places=2)
        self.assertAlmostEqual(it["summary"]["total"], self.base_total + 80.0, places=2)

    def test_invalid_edit_returns_400_and_keeps_state(self):
        for payload in (
            [{"op": "delete", "item_id": "not-exist"}],
            [{"op": "add", "day": 99, "item": {"name": "x", "category": "food", "unit_price": 1, "quantity": 1}}],
            [{"op": "update", "item_id": "d1-1", "fields": {"unit_price": -1}}],
            [{"op": "bogus"}],
        ):
            status, _, body = http(self.port, "/api/itinerary/edit", "POST", {"ops": payload})
            self.assertEqual(status, 400, body)
            self.assertFalse(json_body(body)["ok"])
        # 失败后服务端状态保持初始金额
        status, _, body = http(self.port, "/api/itinerary")
        self.assertEqual(status, 200)
        self.assertAlmostEqual(json_body(body)["itinerary"]["summary"]["total"], self.base_total, places=2)

    def test_edit_without_generate_returns_400(self):
        server2 = W.create_server("127.0.0.1", 0, client=make_client())
        port2 = server2.server_address[1]
        t = threading.Thread(target=server2.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True)
        t.start()
        try:
            status, _, body = http(port2, "/api/itinerary/edit", "POST",
                                   {"ops": [{"op": "delete", "item_id": "d1-1"}]})
            self.assertEqual(status, 400)
            self.assertFalse(json_body(body)["ok"])
        finally:
            server2.shutdown()
            server2.server_close()
            t.join(timeout=3)

    def test_edit_updates_persisted_state(self):
        it = self.edit([{"op": "add", "day": 4, "item": {
            "name": "加餐", "category": "food", "unit_price": 20, "quantity": 3}}])
        new_id = [i["id"] for i in it["days"][3]["items"] if i["name"] == "加餐"][0]
        status, _, body = http(self.port, "/api/itinerary")
        state = json_body(body)["itinerary"]
        self.assertEqual(self.find(state, new_id)[1]["amount"], 60.0)
        self.assertAlmostEqual(state["summary"]["total"], self.base_total + 60.0, places=2)

    def test_over_budget_tip_updates_after_edit(self):
        # 通过大量加项制造超支，再删除恢复（初始已超支，验证提示存在且编辑后重算）
        it = self.edit([{"op": "add", "day": 1, "item": {
            "name": "包车", "category": "transport", "unit": "车", "unit_price": 1000, "quantity": 1}}])
        self.assertTrue(it["summary"]["over_budget"])
        self.assertIn("超支", it["summary"]["over_budget_tip"])
        added_id = [i["id"] for i in it["days"][0]["items"] if i["name"] == "包车"][0]
        it = self.edit([{"op": "delete", "item_id": added_id}])
        self.assertTrue(it["summary"]["over_budget"])
        self.assertAlmostEqual(it["summary"]["over_amount"], 5470.0, places=2)


if __name__ == "__main__":
    unittest.main()