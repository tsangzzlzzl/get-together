#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
一路同行 - 旅行数据源适配层（纯标准库）

职责：
- 查询酒店 / 景区门票 / 城际交通的外部价格接口（可选，默认关闭）；
- 对外部查询做超时、重试、内存缓存（TTL）；
- 外部未启用、缺地址、缺密钥、超时、HTTP/格式异常、空结果时，
  统一降级到 config/travel_reference.json 的本地参考价，并标注
  price_type=reference、source、fetched_at 与降级原因；
- 所有结果项均带 price_type（live/reference）、source、fetched_at 与 note。

外部接口契约（JSON）：
  hotel       GET {endpoint}?city=杭州
              -> {"hotels":[{"name","room_type","price_per_room_night","rating?","area?"}]}
  attraction  GET {endpoint}?city=杭州
              -> {"attractions":[{"name","ticket","hours?","duration_hours?","note?"}]}
  transport   GET {endpoint}?origin=广州&destination=杭州
              -> {"options":[{"name","mode","price_per_person","duration_minutes?","note?"}]}

密钥仅从环境变量读取（变量名由 config/travel_sources.json 的 api_key_env 指定，
环境变量 TRAVEL_<PROVIDER>_API_ENABLED / _URL / _KEY 可覆盖配置），不写文件、日志。
"""

import copy
import json
import math
import os
import time
from datetime import datetime
from urllib.parse import urlencode, urlparse
from urllib.request import Request, urlopen

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DEFAULT_SOURCES_PATH = os.path.join(ROOT, "config", "travel_sources.json")
DEFAULT_REFERENCE_PATH = os.path.join(ROOT, "config", "travel_reference.json")

REFERENCE_SOURCE = "内置参考价（config/travel_reference.json）"
GOOD_ATTRACTION_DEFAULT = {"name": "市中心城市漫步", "ticket": 0, "hours": "全天开放", "duration_hours": 2,
                           "note": "通用参考建议（非实时）"}
GOOD_ATTRACTION_MUSEUM = {"name": "当地博物馆", "ticket": 0, "hours": "09:00-17:00（通常周一闭馆）",
                          "duration_hours": 2, "note": "通用参考建议（非实时）"}
DEFAULT_FOODS = ["当地特色小吃", "本地家常菜", "街边夜市"]

PROVIDER_ENV = {
    "hotel": "HOTEL",
    "attraction": "ATTRACTION",
    "transport": "TRANSPORT",
}


def _load_json(path):
    with open(path, encoding="utf-8") as f:
        return json.load(f)


def format_ts(ts):
    """把时间戳格式化为带本地时区偏移的 ISO8601 字符串（秒级）。"""
    return datetime.fromtimestamp(float(ts)).astimezone().isoformat(timespec="seconds")


def http_get_json(url, headers=None, timeout=3.0, opener=None):
    """默认 HTTP GET JSON 实现（仅标准库）。opener 可注入用于测试。"""
    hdrs = {"Accept": "application/json", "User-Agent": "travel-companion/1.0"}
    if headers:
        hdrs.update(headers)
    req = Request(url, headers=hdrs, method="GET")
    open_fn = opener or urlopen
    try:
        resp = open_fn(req, timeout=timeout)
    except TypeError:  # 兼容无 timeout 参数的注入函数
        resp = open_fn(req)
    with resp:
        raw = resp.read()
    return json.loads(raw.decode("utf-8"))


def _as_float(value):
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        return float(value)
    text = str(value).strip().replace("¥", "").replace("元", "").replace(",", "")
    try:
        return float(text)
    except ValueError:
        return None


def _as_int(value):
    f = _as_float(value)
    return int(round(f)) if f is not None else None


def _truthy(raw):
    return str(raw).strip().lower() in ("1", "true", "yes", "on", "y")


def _append_query(endpoint, params):
    query = urlencode({k: v for k, v in params.items() if v is not None})
    if not query:
        return endpoint
    return endpoint + ("&" if "?" in endpoint else "?") + query


class ProviderClient(object):
    """外部价格查询 + 缓存 + 参考价降级客户端。

    可通过 env / fetch_json / clock / sleep 注入依赖，便于离线测试。
    """

    def __init__(self, config_path=None, reference_path=None, env=None,
                 fetch_json=None, clock=None, sleep=None):
        self.config_path = config_path or os.environ.get("TRAVEL_SOURCES_CONFIG") or DEFAULT_SOURCES_PATH
        self.reference_path = reference_path or os.environ.get("TRAVEL_REFERENCE_DATA") or DEFAULT_REFERENCE_PATH
        self.env = os.environ if env is None else env
        self._fetch_json = fetch_json or http_get_json
        self._clock = clock or time.time
        self._sleep = sleep or time.sleep
        self._cache = {}
        self._sources = _load_json(self.config_path)
        self._reference = _load_json(self.reference_path)

    # ---------- 基础访问 ----------
    @property
    def reference_data(self):
        return self._reference

    def _now(self):
        return float(self._clock())

    def _now_iso(self):
        return format_ts(self._now())

    def _provider_conf(self, name):
        conf = dict(self._sources.get("providers", {}).get(name, {}))
        env_key = PROVIDER_ENV[name]
        enabled_raw = self.env.get("TRAVEL_%s_API_ENABLED" % env_key)
        if enabled_raw is not None and str(enabled_raw).strip() != "":
            conf["enabled"] = _truthy(enabled_raw)
        url_raw = self.env.get("TRAVEL_%s_API_URL" % env_key)
        if url_raw:
            conf["endpoint"] = url_raw
        return conf

    def _api_key(self, conf):
        key_env = conf.get("api_key_env") or ""
        return (self.env.get(key_env) or "").strip() if key_env else ""

    def _source_name(self, conf):
        return conf.get("source_name") or urlparse(conf.get("endpoint") or "").netloc or "外部数据源"

    # ---------- 外部查询（带缓存/重试） ----------
    def _fetch_live(self, provider, params, parser):
        """返回 (items, source, fetched_at, None) 或 (None, None, None, 降级原因)。"""
        conf = self._provider_conf(provider)
        if not conf.get("enabled"):
            return None, None, None, "外部接口未启用，已降级为参考价/非实时"
        endpoint = (conf.get("endpoint") or "").strip()
        if not endpoint:
            return None, None, None, "未配置外部接口地址，已降级为参考价/非实时"
        key = self._api_key(conf)
        if conf.get("requires_key") and not key:
            return None, None, None, "未配置外部接口密钥，已降级为参考价/非实时"

        cache_key = (provider, tuple(sorted((k, str(v)) for k, v in params.items())))
        ttl = float(self._sources.get("cache_ttl_seconds", 1800))
        cached = self._cache.get(cache_key)
        now = self._now()
        if cached and cached[0] > now:
            return copy.deepcopy(cached[1]), cached[2], cached[3], None

        url = _append_query(endpoint, params)
        headers = {}
        if key:
            headers["Authorization"] = "Bearer " + key
        timeout = float(conf.get("timeout_seconds", 3.0))
        retries = int(conf.get("retries", 1))
        backoff = float(conf.get("retry_backoff_seconds", 0.2))
        source = self._source_name(conf)

        last_error = ""
        for attempt in range(retries + 1):
            try:
                raw = self._fetch_json(url, headers, timeout)
                items = parser(raw)
                if not items:
                    raise ValueError("外部接口未返回有效数据")
                fetched_at = self._now_iso()
                self._cache[cache_key] = (now + ttl, copy.deepcopy(items), source, fetched_at)
                return items, source, fetched_at, None
            except Exception as exc:  # 超时/HTTP/解析/格式异常统一降级
                last_error = "%s: %s" % (type(exc).__name__, exc)
                if attempt < retries:
                    self._sleep(backoff * (attempt + 1))
        return None, None, None, "外部接口调用失败（%s），已降级为参考价/非实时" % last_error

    @staticmethod
    def _parse_hotels(raw):
        out = []
        for item in (raw or {}).get("hotels") or []:
            if not isinstance(item, dict):
                continue
            price = _as_float(item.get("price_per_room_night"))
            name = (item.get("name") or "").strip()
            if not name or price is None or price < 0:
                continue
            out.append({
                "name": name,
                "room_type": (item.get("room_type") or "标准房").strip(),
                "price_per_room_night": price,
                "rating": _as_float(item.get("rating")),
                "area": (item.get("area") or "").strip(),
            })
        return out

    @staticmethod
    def _parse_attractions(raw):
        out = []
        for item in (raw or {}).get("attractions") or []:
            if not isinstance(item, dict):
                continue
            ticket = _as_float(item.get("ticket"))
            name = (item.get("name") or "").strip()
            if not name or ticket is None or ticket < 0:
                continue
            out.append({
                "name": name,
                "ticket": ticket,
                "hours": (item.get("hours") or "").strip(),
                "duration_hours": _as_float(item.get("duration_hours")) or 2.0,
                "note": (item.get("note") or "").strip(),
            })
        return out

    @staticmethod
    def _parse_transport(raw):
        out = []
        for item in (raw or {}).get("options") or []:
            if not isinstance(item, dict):
                continue
            price = _as_float(item.get("price_per_person"))
            name = (item.get("name") or "").strip()
            mode = (item.get("mode") or "train").strip().lower()
            if not name or price is None or price < 0:
                continue
            out.append({
                "name": name,
                "mode": mode,
                "price_per_person": price,
                "duration_minutes": _as_int(item.get("duration_minutes")),
                "note": (item.get("note") or "").strip(),
            })
        return out

    # ---------- 城市参考数据 ----------
    def city_info(self, city):
        """返回城市参考信息；未知城市给出通用默认（known=False）。"""
        city = (city or "").strip()
        cities = self._reference.get("cities", {})
        if city in cities:
            info = copy.deepcopy(cities[city])
            info["known"] = True
            return info
        defaults = self._reference.get("defaults", {})
        return {
            "known": False,
            "lat": None,
            "lon": None,
            "foods": list(DEFAULT_FOODS),
            "local_transport_per_person_per_day": defaults.get("local_transport_per_person_per_day", 25),
            "attractions": [dict(GOOD_ATTRACTION_DEFAULT), dict(GOOD_ATTRACTION_MUSEUM)],
            "hotels": [{
                "name": "经济型连锁酒店（通用估算）",
                "room_type": "标准双床房",
                "price_per_room_night": defaults.get("hotel_default_price_per_room_night", 320),
                "rating": None,
                "area": city,
            }],
        }

    # ---------- 对外查询接口 ----------
    def get_hotels(self, city):
        items, source, fetched_at, reason = self._fetch_live("hotel", {"city": city}, self._parse_hotels)
        if items is not None:
            for it in items:
                it["price_type"] = "live"
                it["source"] = source
                it["fetched_at"] = fetched_at
                it["note"] = it.get("note") or "外部实时查询结果"
            return items
        info = self.city_info(city)
        out = []
        for h in info["hotels"]:
            out.append({
                "name": h["name"],
                "room_type": h.get("room_type") or "标准房",
                "price_per_room_night": float(h["price_per_room_night"]),
                "rating": h.get("rating"),
                "area": h.get("area") or city,
                "price_type": "reference",
                "source": REFERENCE_SOURCE,
                "fetched_at": self._now_iso(),
                "note": reason,
            })
        if not info.get("known"):
            for it in out:
                it["note"] = "暂无该城市参考数据，使用通用估算；" + reason
        return out

    def get_attractions(self, city):
        items, source, fetched_at, reason = self._fetch_live("attraction", {"city": city}, self._parse_attractions)
        if items is not None:
            for it in items:
                it["price_type"] = "live"
                it["source"] = source
                it["fetched_at"] = fetched_at
                it["note"] = it.get("note") or "外部实时查询结果"
                it["hours"] = it.get("hours") or "以景区公告为准"
            return items
        info = self.city_info(city)
        out = []
        for a in info["attractions"]:
            note = a.get("note") or ""
            if not info.get("known"):
                note = ("暂无该城市参考数据，使用通用估算；" + note).strip("；")
            out.append({
                "name": a["name"],
                "ticket": float(a["ticket"]),
                "hours": a.get("hours") or "以景区公告为准",
                "duration_hours": float(a.get("duration_hours") or 2.0),
                "price_type": "reference",
                "source": REFERENCE_SOURCE,
                "fetched_at": self._now_iso(),
                "note": (note + "；" + reason) if note else reason,
            })
        return out

    def get_transport(self, origin, destination):
        params = {"origin": origin, "destination": destination}
        items, source, fetched_at, reason = self._fetch_live("transport", params, self._parse_transport)
        if items is not None:
            for it in items:
                it["price_type"] = "live"
                it["source"] = source
                it["fetched_at"] = fetched_at
                it["note"] = it.get("note") or "外部实时查询结果"
            return items
        options, note = self._reference_transport(origin, destination)
        out = []
        for o in options:
            out.append({
                "name": o["name"],
                "mode": o.get("mode") or "train",
                "price_per_person": float(o["price_per_person"]),
                "duration_minutes": o.get("duration_minutes"),
                "price_type": "reference",
                "source": REFERENCE_SOURCE,
                "fetched_at": self._now_iso(),
                "note": "；".join(x for x in [o.get("note"), note, reason] if x),
            })
        return out

    def get_local_transport(self, city):
        info = self.city_info(city)
        price = float(info.get("local_transport_per_person_per_day")
                      or self._reference.get("defaults", {}).get("local_transport_per_person_per_day", 25))
        return {
            "name": "市内交通（地铁/公交）",
            "price_per_person_per_day": price,
            "price_type": "reference",
            "source": REFERENCE_SOURCE if info.get("known") else "内置通用估算（config/travel_reference.json）",
            "fetched_at": self._now_iso(),
            "note": "参考价/非实时；市内交通暂无外部实时接口，按公共交通估算",
        }

    # ---------- 参考交通估算 ----------
    def _reference_transport(self, origin, destination):
        routes = self._reference.get("transport", {}).get("routes", {})
        key = "%s-%s" % (origin, destination)
        rev = "%s-%s" % (destination, origin)
        if key in routes:
            return copy.deepcopy(routes[key]["options"]), ""
        if rev in routes:
            options = copy.deepcopy(routes[rev]["options"])
            for o in options:
                o["note"] = ("返程参考票价；" + o["note"]).strip("；")
            return options, ""
        info_o = self.city_info(origin)
        info_d = self.city_info(destination)
        defaults = self._reference.get("defaults", {})
        per_km = defaults.get("transport_per_km", {"train": 0.45, "flight": 0.75, "bus": 0.22})
        flight_base = float(defaults.get("flight_base_fare", 180))

        distance = None
        if None not in (info_o.get("lat"), info_o.get("lon"), info_d.get("lat"), info_d.get("lon")):
            distance = _haversine_km(info_o["lat"], info_o["lon"], info_d["lat"], info_d["lon"])
        if distance is None or distance <= 0:
            options = [
                {"name": "高铁/动车二等座（估算）", "mode": "train", "price_per_person": 500,
                 "duration_minutes": 480, "note": "暂无该线路参考数据，按通用估算"},
                {"name": "经济舱机票（估算）", "mode": "flight", "price_per_person": 800 + flight_base,
                 "duration_minutes": 180, "note": "暂无该线路参考数据，按通用估算"},
                {"name": "长途客车（估算）", "mode": "bus", "price_per_person": 300,
                 "duration_minutes": 720, "note": "暂无该线路参考数据，按通用估算"},
            ]
            return options, ""

        train = max(60, int(round(distance * float(per_km.get("train", 0.45)))))
        flight = int(round(distance * float(per_km.get("flight", 0.75)) + flight_base))
        bus = max(30, int(round(distance * float(per_km.get("bus", 0.22)))))
        options = [
            {"name": "高铁/动车二等座（估算）", "mode": "train", "price_per_person": train,
             "duration_minutes": int(round(distance / 90.0 * 60)), "note": "按里程估算约 %.0f km" % distance},
            {"name": "经济舱机票（估算）", "mode": "flight", "price_per_person": flight,
             "duration_minutes": int(round(distance / 700.0 * 60 + 120)), "note": "含机建燃油估算"},
            {"name": "长途客车（估算）", "mode": "bus", "price_per_person": bus,
             "duration_minutes": int(round(distance / 60.0 * 60)), "note": "耗时较长，仅作最低价备选"},
        ]
        return options, "非固定线路参考价，按里程估算"


def _haversine_km(lat1, lon1, lat2, lon2):
    r = 6371.0
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp = math.radians(lat2 - lat1)
    dl = math.radians(lon2 - lon1)
    a = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * r * math.asin(min(1.0, math.sqrt(a)))