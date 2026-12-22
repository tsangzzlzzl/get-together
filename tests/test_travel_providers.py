#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
一路同行 - 旅行数据源适配层测试（纯标准库 unittest）

运行：
  python3 -m unittest tests.test_travel_providers -v
"""

import os
import sys
import unittest
from datetime import datetime

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "scripts"))
sys.path.insert(0, ROOT)

import travel_providers as P  # noqa: E402

FIXED_TS = 1700000000.0  # 2023-11-14T22:13:20Z 附近，仅作确定性时钟


def make_client(fetch_json=None, env=None, clock=None, sleep=None, config_path=None):
    return P.ProviderClient(
        config_path=config_path,
        env=env if env is not None else {},
        fetch_json=fetch_json,
        clock=clock or (lambda: FIXED_TS),
        sleep=sleep or (lambda _s: None),
    )


def live_env():
    return {
        "TRAVEL_HOTEL_API_ENABLED": "1",
        "TRAVEL_HOTEL_API_URL": "https://hotel.example.com/api/v1/prices",
        "TRAVEL_HOTEL_API_KEY": "test-hotel-secret-key",
        "TRAVEL_ATTRACTION_API_ENABLED": "1",
        "TRAVEL_ATTRACTION_API_URL": "https://ticket.example.com/api/v1/prices",
        "TRAVEL_ATTRACTION_API_KEY": "test-ticket-secret-key",
        "TRAVEL_TRANSPORT_API_ENABLED": "1",
        "TRAVEL_TRANSPORT_API_URL": "https://traffic.example.com/api/v1/prices",
        "TRAVEL_TRANSPORT_API_KEY": "test-traffic-secret-key",
    }


class TestReferenceFallback(unittest.TestCase):
    def test_hotels_reference_metadata(self):
        c = make_client()
        hotels = c.get_hotels("杭州")
        self.assertGreaterEqual(len(hotels), 3)
        for h in hotels:
            self.assertEqual(h["price_type"], "reference")
            self.assertTrue(h["source"])
            self.assertTrue(h["fetched_at"])
            self.assertTrue(h["note"])
            self.assertGreater(h["price_per_room_night"], 0)
            datetime.fromisoformat(h["fetched_at"])  # 必须可解析 ISO 时间

    def test_attractions_reference_metadata(self):
        c = make_client()
        attrs = c.get_attractions("杭州")
        self.assertGreaterEqual(len(attrs), 8)
        names = [a["name"] for a in attrs]
        self.assertIn("西湖", names)
        for a in attrs:
            self.assertEqual(a["price_type"], "reference")
            self.assertIn("ticket", a)
            self.assertIn("hours", a)
            self.assertTrue(a["fetched_at"])

    def test_unknown_city_not_crash(self):
        c = make_client()
        hotels = c.get_hotels("火星城")
        attrs = c.get_attractions("火星城")
        transport = c.get_transport("火星城", "月球镇")
        self.assertTrue(hotels)
        self.assertTrue(attrs)
        self.assertTrue(transport)
        self.assertTrue(all(h["price_type"] == "reference" for h in hotels))
        self.assertTrue(all(a["price_type"] == "reference" for a in attrs))
        self.assertTrue(all(t["price_type"] == "reference" for t in transport))

    def test_transport_guangzhou_hangzhou_has_options(self):
        c = make_client()
        options = c.get_transport("广州", "杭州")
        self.assertGreaterEqual(len(options), 2)
        modes = {o["mode"] for o in options}
        self.assertIn("train", modes)
        self.assertIn("flight", modes)
        self.assertTrue(all(o["price_type"] == "reference" for o in options))
        self.assertTrue(all(o["price_per_person"] > 0 for o in options))

    def test_local_transport_reference(self):
        c = make_client()
        local = c.get_local_transport("杭州")
        self.assertGreater(local["price_per_person_per_day"], 0)
        self.assertEqual(local["price_type"], "reference")
        self.assertTrue(local["source"])
        self.assertTrue(local["fetched_at"])


class TestLiveProviders(unittest.TestCase):
    def test_hotel_live_success(self):
        calls = []

        def fake_fetch(url, headers, timeout):
            calls.append({"url": url, "headers": headers, "timeout": timeout})
            return {
                "hotels": [
                    {"name": "西湖边实测酒店", "room_type": "双床房",
                     "price_per_room_night": 488, "rating": 4.7, "area": "湖滨"}
                ]
            }

        c = make_client(fetch_json=fake_fetch, env=live_env())
        hotels = c.get_hotels("杭州")
        self.assertEqual(len(calls), 1)
        self.assertIn("city=", calls[0]["url"])
        self.assertEqual(calls[0]["headers"].get("Authorization"), "Bearer test-hotel-secret-key")
        self.assertEqual(hotels[0]["name"], "西湖边实测酒店")
        self.assertEqual(hotels[0]["price_type"], "live")
        self.assertEqual(hotels[0]["price_per_room_night"], 488.0)
        self.assertNotIn("test-hotel-secret-key", str(hotels))
        self.assertIn("hotel.example.com", hotels[0]["source"])

    def test_attraction_live_success(self):
        def fake_fetch(url, headers, timeout):
            return {"attractions": [{"name": "西湖", "ticket": 0, "hours": "全天开放"}]}

        c = make_client(fetch_json=fake_fetch, env=live_env())
        attrs = c.get_attractions("杭州")
        self.assertEqual(attrs[0]["price_type"], "live")
        self.assertEqual(attrs[0]["ticket"], 0)

    def test_transport_live_success(self):
        def fake_fetch(url, headers, timeout):
            return {"options": [{"name": "G86 高铁", "mode": "train",
                                 "price_per_person": 699, "duration_minutes": 350}]}

        c = make_client(fetch_json=fake_fetch, env=live_env())
        opts = c.get_transport("广州", "杭州")
        self.assertEqual(opts[0]["price_type"], "live")
        self.assertEqual(opts[0]["price_per_person"], 699.0)
        self.assertIn("origin=", url_of(fake_fetch, c))

    def test_cache_hit_within_ttl(self):
        calls = []

        def fake_fetch(url, headers, timeout):
            calls.append(url)
            return {"hotels": [{"name": "A", "room_type": "双床房", "price_per_room_night": 300}]}

        now = [FIXED_TS]
        c = make_client(fetch_json=fake_fetch, env=live_env(), clock=lambda: now[0])
        c.get_hotels("杭州")
        c.get_hotels("杭州")
        self.assertEqual(len(calls), 1)
        # 超过 TTL（默认 1800s）后重新请求
        now[0] += 1801
        c.get_hotels("杭州")
        self.assertEqual(len(calls), 2)

    def test_missing_key_falls_back(self):
        env = live_env()
        env["TRAVEL_HOTEL_API_KEY"] = ""
        c = make_client(fetch_json=lambda *a: {"hotels": []}, env=env)
        hotels = c.get_hotels("杭州")
        self.assertTrue(all(h["price_type"] == "reference" for h in hotels))
        self.assertTrue(any("密钥" in h["note"] for h in hotels))

    def test_disabled_falls_back_without_fetch(self):
        called = []
        c = make_client(fetch_json=lambda *a: called.append(1) or {}, env={})
        hotels = c.get_hotels("杭州")
        self.assertEqual(called, [])
        self.assertTrue(all(h["price_type"] == "reference" for h in hotels))

    def test_timeout_retry_then_fallback(self):
        attempts = []

        def fake_fetch(url, headers, timeout):
            attempts.append(1)
            raise TimeoutError("timed out")

        sleeps = []
        c = make_client(fetch_json=fake_fetch, env=live_env(), sleep=sleeps.append)
        hotels = c.get_hotels("杭州")
        # 默认 retries=1 → 最多尝试 2 次
        self.assertEqual(len(attempts), 2)
        self.assertTrue(sleeps)
        self.assertTrue(all(h["price_type"] == "reference" for h in hotels))
        self.assertTrue(any("失败" in h["note"] for h in hotels))

    def test_malformed_response_falls_back(self):
        c = make_client(fetch_json=lambda *a: {"unexpected": True}, env=live_env())
        attrs = c.get_attractions("杭州")
        self.assertTrue(all(a["price_type"] == "reference" for a in attrs))

    def test_http_json_default_fetch_uses_timeout(self):
        # 注入 urlopen 风格依赖验证超时参数传递（不访问真实网络）
        seen = {}

        class FakeResp:
            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False

            def read(self):
                return '{"hotels": [{"name": "X", "room_type": "大床房", "price_per_room_night": 200}]}'.encode("utf-8")

        def fake_urlopen(req, timeout=None):
            seen["timeout"] = timeout
            seen["url"] = req.full_url
            return FakeResp()

        data = P.http_get_json("https://example.com/api?city=x", {"Accept": "application/json"}, 2.5, opener=fake_urlopen)
        self.assertEqual(seen["timeout"], 2.5)
        self.assertIn("hotels", data)


def url_of(fake_fetch, client):
    """辅助：重新触发一次带参数查询并返回其 URL（用于断言 query 参数）。"""
    captured = []

    def wrap(url, headers, timeout):
        captured.append(url)
        return fake_fetch(url, headers, timeout)

    client._fetch_json = wrap  # noqa: SLF001 - 测试内部注入
    client._cache.clear()  # noqa: SLF001
    client.get_transport("广州", "杭州")
    return captured[0] if captured else ""


class TestProviderConfigFile(unittest.TestCase):
    def test_sources_config_default_disabled(self):
        import json
        with open(os.path.join(ROOT, "config", "travel_sources.json"), encoding="utf-8") as f:
            cfg = json.load(f)
        for name in ("hotel", "attraction", "transport"):
            self.assertIn(name, cfg["providers"])
            self.assertFalse(cfg["providers"][name]["enabled"])
            # 配置模板不允许出现密钥值字段
            self.assertNotIn("api_key", cfg["providers"][name])
            self.assertTrue(cfg["providers"][name]["api_key_env"].startswith("TRAVEL_"))

    def test_reference_data_is_valid_json(self):
        import json
        with open(os.path.join(ROOT, "config", "travel_reference.json"), encoding="utf-8") as f:
            data = json.load(f)
        self.assertIn("杭州", data["cities"])
        self.assertIn("广州-杭州", data["transport"]["routes"])


if __name__ == "__main__":
    unittest.main()