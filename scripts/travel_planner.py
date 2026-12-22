#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
一路同行 - 旅行规划与预算引擎（纯标准库）

能力：
- parse_request(text)：从中文自然语言输入解析 出发地/目的地/天数/总预算/人数；
- generate_itinerary(...)：调用 travel_providers 查询/降级参考价，生成逐日行程；
- recalculate(itinerary)：重算每项金额、分类汇总、超支判断与价格标注计数（纯计算）；
- apply_ops(itinerary, ops)：Web/CLI 手动增删改移动每日项，并自动重算；
- format_itinerary_text(itinerary)：人类可读行程摘要；
- 命令行：python3 scripts/travel_planner.py "我目前在广州，要去杭州玩 5 天，预算 5000 元，人数 3 人" [--json]

每项价格带：price_type（live 实时价 / reference 参考价 / manual 手动）、source、fetched_at、note。
"""

import argparse
import copy
import json
import math
import re
from datetime import date, datetime

try:
    from travel_providers import (ProviderClient, REFERENCE_SOURCE)
except ImportError:  # 作为包被导入时
    from scripts.travel_providers import (ProviderClient, REFERENCE_SOURCE)

CATEGORY_LABELS = [
    ("transport", "交通"),
    ("lodging", "住宿"),
    ("tickets", "门票"),
    ("food", "餐饮"),
    ("other", "其他"),
]
CATEGORY_LABEL_MAP = dict(CATEGORY_LABELS)
PRICE_TYPE_LABELS = {"live": "实时价", "reference": "参考价", "manual": "手动编辑"}
DEFAULT_UNIT = {"transport": "人", "lodging": "间/晚", "tickets": "人", "food": "人", "other": "项"}

_CN_DIGITS = {"零": 0, "一": 1, "二": 2, "两": 2, "三": 3, "四": 4, "五": 5,
              "六": 6, "七": 7, "八": 8, "九": 9}
_CN_UNITS = {"十": 10, "百": 100, "千": 1000}
_CN_BIG_UNITS = {"万": 10000, "亿": 100000000}


def _now_iso():
    return datetime.now().astimezone().isoformat(timespec="seconds")


def _cn_to_int(raw):
    """中文数字（1-99）/阿拉伯数字转 int；无法解析返回 None。"""
    if raw is None:
        return None
    text = str(raw).strip()
    if not text:
        return None
    if text.isdigit():
        return int(text)
    if "十" in text:
        left, _, right = text.partition("十")
        tens = _CN_DIGITS.get(left, 1) if left else 1
        ones = _CN_DIGITS.get(right, 0) if right else 0
        if (left and left not in _CN_DIGITS) or (right and right not in _CN_DIGITS):
            return None
        return tens * 10 + ones
    if all(ch in _CN_DIGITS for ch in text):
        return int("".join(str(_CN_DIGITS[ch]) for ch in text))
    return None


def _cn_to_number(raw):
    """中文数字（含十/百/千/万/亿）转数值；无法解析返回 None。"""
    if raw is None:
        return None
    text = str(raw).strip()
    if not text:
        return None
    if text.isdigit():
        return int(text)
    total, section, number = 0, 0, 0
    for ch in text:
        if ch in _CN_DIGITS:
            number = _CN_DIGITS[ch]
        elif ch in _CN_UNITS:
            unit = _CN_UNITS[ch]
            section += (number or 1) * unit
            number = 0
        elif ch in _CN_BIG_UNITS:
            section += number
            total += (section or 1) * _CN_BIG_UNITS[ch]
            section, number = 0, 0
        else:
            return None
    return total + section + number


# 城市名（2-6 个汉字）后必须跟终止边界，避免贪婪吞掉后续动词/地点
_CITY = r"[\u4e00-\u9fa5]{2,6}?"
_ORIGIN_BOUNDARY = r"(?=要去|想去|打算去|准备去|去|到|往|出发|启程|旅游|旅行|玩|度假|出差|住|呆|待|\d|[，,。；;！!\s]|$)"
_DEST_BOUNDARY = r"(?=玩|旅游|旅行|逛|度假|出差|住|呆|待|\d|[，,。；;！!\s]|$)"


def parse_request(text):
    """解析中文自然语言旅行需求，缺失字段返回 None。"""
    text = (text or "").strip()
    result = {"origin": None, "destination": None, "days": None,
              "budget": None, "people": None, "text": text}

    # 出发地
    patterns = [
        r"(?:我?目前在|我?现在在|人在|出发地\s*[:：]?)\s*(" + _CITY + r")\s*" + _ORIGIN_BOUNDARY,
        r"从\s*(" + _CITY + r")\s*(?:出发|启程|到|去|前往|至)",
        r"由\s*(" + _CITY + r")\s*(?:出发|启程|到|去|前往|至)",
    ]
    for pat in patterns:
        m = re.search(pat, text)
        if m:
            city = m.group(1)
            city = re.sub(r"(出发|启程)$", "", city)
            result["origin"] = city
            break

    # 目的地
    dest_patterns = [
        r"目的地\s*[:：]?\s*(" + _CITY + r")\s*" + _DEST_BOUNDARY,
        r"(?:要去|想去|打算去|准备去|去|到|往|前往)\s*(" + _CITY + r")\s*" + _DEST_BOUNDARY,
    ]
    for pat in dest_patterns:
        m = re.search(pat, text)
        if m:
            result["destination"] = m.group(1)
            break

    # 天数
    m = re.search(r"(\d+|[一二两三四五六七八九十]+)\s*天", text)
    if m:
        result["days"] = _cn_to_int(m.group(1))

    # 总预算
    budget_patterns = [
        r"预算(?:为|是|有|大概|大约)?\s*(\d+(?:\.\d+)?|[一二两三四五六七八九十百千万亿]+)\s*(万)?\s*元?",
        r"(\d+(?:\.\d+)?)\s*(万)?\s*元(?:预算)?",
    ]
    for pat in budget_patterns:
        m = re.search(pat, text)
        if m:
            raw = m.group(1)
            if raw.isdigit() or "." in raw:
                value = float(raw)
            else:
                number = _cn_to_number(raw)
                if number is None:
                    continue
                value = float(number)
            if m.group(2):
                value *= 10000.0
            result["budget"] = value
            break

    # 人数
    people_patterns = [
        r"人数(?:为|是|有)?\s*(\d+|[一二两三四五六七八九十]+)\s*人?",
        r"(?<![0-9])(\d+|[一二两三四五六七八九十]+)\s*(?:个)?人(?=同行|出行|一起|游玩|去|[，,。；;！!\s]|$)",
    ]
    for pat in people_patterns:
        m = re.search(pat, text)
        if m:
            value = _cn_to_int(m.group(1))
            if value:
                result["people"] = value
                break

    return result


def _as_int(value, field):
    """严格整数校验：拒绝 bool/None/小数/非数字字符串。"""
    if isinstance(value, bool) or value is None:
        raise ValueError("%s 必须为整数" % field)
    if isinstance(value, int):
        return value
    if isinstance(value, float):
        if not value.is_integer():
            raise ValueError("%s 必须为整数" % field)
        return int(value)
    if isinstance(value, str):
        text = value.strip()
        if not text:
            raise ValueError("%s 必须为整数" % field)
        try:
            return int(text)
        except ValueError:
            raise ValueError("%s 必须为整数" % field)
    raise ValueError("%s 必须为整数" % field)


def _as_number(value, field, minimum=None, allow_zero=True):
    if isinstance(value, bool) or value is None:
        raise ValueError("%s 必须为数字" % field)
    if isinstance(value, (int, float)):
        num = float(value)
    else:
        try:
            num = float(str(value).strip())
        except (TypeError, ValueError):
            raise ValueError("%s 必须为数字" % field)
    if math.isnan(num) or math.isinf(num):
        raise ValueError("%s 必须为有限数字" % field)
    if minimum is not None and num < minimum:
        raise ValueError("%s 不能小于 %s" % (field, minimum))
    if not allow_zero and num == 0:
        raise ValueError("%s 不能为 0" % field)
    return num


def _normalize_start_date(start_date):
    if start_date is None:
        return date.today()
    if isinstance(start_date, datetime):
        return start_date.date()
    if isinstance(start_date, date):
        return start_date
    try:
        return date.fromisoformat(str(start_date).strip())
    except ValueError:
        raise ValueError("start_date 格式应为 YYYY-MM-DD")


def _attraction_counts(days):
    if days == 1:
        return [1]
    return [1] + [2] * (days - 2) + [1]


def _make_item(item_id, category, name, unit, unit_price, quantity, meta, note="", **extra):
    item = {
        "id": item_id,
        "category": category,
        "name": name,
        "unit": unit,
        "unit_price": round(float(unit_price), 2),
        "quantity": quantity,
        "amount": round(float(unit_price) * float(quantity), 2),
        "price_type": meta.get("price_type") or "reference",
        "source": meta.get("source") or REFERENCE_SOURCE,
        "fetched_at": meta.get("fetched_at") or _now_iso(),
        "note": note,
    }
    item.update(extra)
    return item


def _choose_hotel(hotels):
    ordered = sorted(hotels, key=lambda h: float(h["price_per_room_night"]))
    if len(ordered) >= 3:
        return ordered[len(ordered) // 2]
    return ordered[0]


def _choose_transport(options):
    trains = [o for o in options if o.get("mode") == "train"]
    for o in trains:
        if "高铁" in (o.get("name") or ""):
            return o
    if trains:
        return trains[0]
    non_bus = [o for o in options if o.get("mode") != "bus"]
    pool = non_bus or options
    return min(pool, key=lambda o: float(o.get("price_per_person") or 0))


def _build_attraction_pool(attractions, slots):
    pool = list(attractions)
    seq = 1
    while len(pool) < slots:
        pool.append({
            "name": "自由活动（街区/公园漫步 #%d）" % seq,
            "ticket": 0.0,
            "hours": "全天开放",
            "duration_hours": 2.0,
            "price_type": "reference",
            "source": "行程建议（免费活动）",
            "fetched_at": _now_iso(),
            "note": "行程建议（非票价），可自行调整",
        })
        seq += 1
    return pool[:slots]


def generate_itinerary(origin, destination, days, budget, people,
                       start_date=None, client=None, preferences=None):
    """生成逐日行程与预算汇总。外部不可用时由 ProviderClient 自动降级参考价。"""
    origin = (origin or "").strip() if isinstance(origin, str) else ""
    destination = (destination or "").strip() if isinstance(destination, str) else ""
    if not origin:
        raise ValueError("出发地不能为空")
    if not destination:
        raise ValueError("目的地不能为空")
    try:
        days_int = _as_int(days, "天数")
    except ValueError:
        raise ValueError("天数必须为整数")
    if days_int < 1:
        raise ValueError("天数必须 >= 1")
    if days_int > 60:
        raise ValueError("天数过大（最多 60 天）")
    people_int = _as_int(people, "人数")
    if people_int < 1:
        raise ValueError("人数必须 >= 1")
    if people_int > 100:
        raise ValueError("人数过大（最多 100 人）")
    budget_num = _as_number(budget, "预算", minimum=0)
    start = _normalize_start_date(start_date)
    client = client or ProviderClient()

    defaults = client.reference_data.get("defaults", {})
    meal_prices = defaults.get("meal_prices_per_person", {"breakfast": 15, "lunch": 45, "dinner": 65})
    breakfast_price = float(meal_prices.get("breakfast", 15))
    lunch_price = float(meal_prices.get("lunch", 45))
    dinner_price = float(meal_prices.get("dinner", 65))
    rooms = int(math.ceil(people_int / float(defaults.get("hotel_rooms_per_room_people", 2) or 2)))
    nights = max(days_int - 1, 0)

    # 数据查询（含降级）
    hotels = client.get_hotels(destination)
    attractions = client.get_attractions(destination)
    outbound_options = client.get_transport(origin, destination)
    return_options = client.get_transport(destination, origin)
    local = client.get_local_transport(destination)
    city_info = client.city_info(destination)
    foods = city_info.get("foods") or ["当地特色小吃"]

    hotel = _choose_hotel(hotels)
    outbound = _choose_transport(outbound_options)
    inbound = _choose_transport(return_options)
    counts = _attraction_counts(days_int)
    pool = _build_attraction_pool(attractions, sum(counts))

    # 备选交通说明
    def _alternatives(options, chosen):
        alts = [o for o in options if o.get("name") != chosen.get("name")]
        alts = sorted(alts, key=lambda o: float(o.get("price_per_person") or 0))[:3]
        if not alts:
            return ""
        return "备选：" + "；".join(
            "%s ¥%.0f/人" % (o["name"], float(o["price_per_person"])) for o in alts)

    itinerary = {
        "trip": {
            "origin": origin,
            "destination": destination,
            "days": days_int,
            "budget": round(budget_num, 2),
            "people": people_int,
            "start_date": start.isoformat(),
            "rooms": rooms,
            "nights": nights,
        },
        "days": [],
        "summary": {},
        "warnings": [],
    }

    attr_idx = 0
    food_rotate = 0

    def next_food():
        nonlocal food_rotate
        name = foods[food_rotate % len(foods)]
        food_rotate += 1
        return name

    def meal_item(day_no, seq, meal_name, price):
        nonlocal food_rotate
        suggestion = next_food()
        return _make_item(
            "d%d-%d" % (day_no, seq), "food", "%s（%s）" % (meal_name, suggestion), "人",
            round(price, 2), people_int,
            {"price_type": "reference", "source": REFERENCE_SOURCE, "fetched_at": _now_iso()},
            note="参考价/非实时；人均参考价 %.0f 元" % price,
            meal=meal_name,
        )

    for day_no in range(1, days_int + 1):
        day_date = start.fromordinal(start.toordinal() + day_no - 1)
        items = []
        seq = 1

        if day_no == 1:
            title = "第1天 · %s → %s（抵达）" % (origin, destination)
        elif day_no == days_int:
            title = "第%d天 · %s → %s（返程）" % (day_no, destination, origin)
        else:
            title = "第%d天 · %s 深度游" % (day_no, destination)

        def add(item):
            nonlocal seq
            item["id"] = "d%d-%d" % (day_no, seq)
            seq += 1
            items.append(item)
            return item

        def transport_item(name_prefix, option, from_city, to_city):
            note = option.get("note") or ""
            dur = option.get("duration_minutes")
            if dur:
                note = ("约 %.1f 小时；" % (float(dur) / 60.0)) + note
            alt = _alternatives(outbound_options if name_prefix == "去程交通" else return_options, option)
            if alt:
                note = (note + "；" + alt).strip("；")
            return _make_item(
                "", "transport",
                "%s：%s（%s→%s）" % (name_prefix, option["name"], from_city, to_city),
                "人", option["price_per_person"], people_int, option, note=note,
                mode=option.get("mode"), duration_minutes=dur,
            )

        def local_item():
            return _make_item(
                "", "transport", "市内交通（地铁/公交）", "人·天",
                local["price_per_person_per_day"], people_int, local,
                note=local.get("note") or "参考价/非实时",
            )

        def add_attraction():
            nonlocal attr_idx
            if attr_idx >= len(pool):
                return
            a = pool[attr_idx]
            attr_idx += 1
            note = a.get("note") or ""
            if a.get("duration_hours"):
                note = ("参考游览约 %.1f 小时" % float(a["duration_hours"]) + ("；" + note if note else ""))
            add(_make_item(
                "", "tickets", "门票：%s" % a["name"], "人",
                a["ticket"], people_int, a,
                note=note, hours=a.get("hours") or "以景区公告为准",
            ))

        def add_lodging():
            return _make_item(
                "", "lodging",
                "住宿：%s %s（%d 间）" % (hotel["name"], hotel.get("room_type") or "标准房", rooms),
                "间/晚", hotel["price_per_room_night"], rooms, hotel,
                note="第%d晚；%s" % (day_no, ((hotel.get("area") or "") + (" 评分 %s" % hotel["rating"] if hotel.get("rating") else "")).strip("；")),
                room_type=hotel.get("room_type"), rating=hotel.get("rating"), area=hotel.get("area"),
            )

        if days_int == 1:
            add(transport_item("去程交通", outbound, origin, destination))
            add(local_item())
            add(meal_item(day_no, 0, "午餐", lunch_price))
            add_attraction()
            add(transport_item("返程交通", inbound, destination, origin))
        elif day_no == 1:
            add(transport_item("去程交通", outbound, origin, destination))
            add(local_item())
            add(meal_item(day_no, 0, "午餐", lunch_price))
            add_attraction()
            add(meal_item(day_no, 0, "晚餐", dinner_price))
        elif day_no == days_int:
            add(meal_item(day_no, 0, "早餐", breakfast_price))
            add(local_item())
            add_attraction()
            add(meal_item(day_no, 0, "午餐", lunch_price))
            add(transport_item("返程交通", inbound, destination, origin))
        else:
            add(meal_item(day_no, 0, "早餐", breakfast_price))
            add(local_item())
            add_attraction()
            add(meal_item(day_no, 0, "午餐", lunch_price))
            add_attraction()
            add(meal_item(day_no, 0, "晚餐", dinner_price))

        # 住宿：第 1..days-1 天各住一晚
        if nights and day_no <= nights:
            add(add_lodging())

        itinerary["days"].append({
            "day": day_no,
            "date": day_date.isoformat(),
            "title": title,
            "items": items,
        })

    recalculate(itinerary)
    return itinerary


def _item_amount(item):
    unit_price = float(item.get("unit_price") or 0)
    quantity = float(item.get("quantity") or 0)
    return round(unit_price * quantity, 2)


def _refresh_warnings(itinerary):
    summary = itinerary.get("summary", {})
    breakdown = summary.get("price_breakdown", {})
    warnings = []
    if breakdown.get("reference"):
        warnings.append("价格提示：共 %d 项为参考价/非实时（来源：config/travel_reference.json），每项已标注来源与获取时间。"
                        % breakdown["reference"])
    if breakdown.get("live"):
        warnings.append("价格提示：共 %d 项为外部接口实时价，价格可能随日期与库存波动。" % breakdown["live"])
    if summary.get("over_budget") and summary.get("over_budget_tip"):
        warnings.append("预算提示：" + summary["over_budget_tip"])
    itinerary["warnings"] = warnings
    return itinerary


def recalculate(itinerary):
    """重算每项 amount、分类汇总、预算对比与价格标注计数（原地更新并返回）。"""
    by_category = {key: {"label": label, "amount": 0.0} for key, label in CATEGORY_LABELS}
    breakdown = {"live": 0, "reference": 0, "manual": 0}
    total = 0.0
    item_count = 0

    for day in itinerary.get("days", []):
        for item in day.get("items", []):
            item["amount"] = _item_amount(item)
            category = item.get("category")
            if category not in by_category:
                by_category[category] = {"label": CATEGORY_LABEL_MAP.get(category, category), "amount": 0.0}
            by_category[category]["amount"] = round(by_category[category]["amount"] + item["amount"], 2)
            total = round(total + item["amount"], 2)
            item_count += 1
            price_type = item.get("price_type") or "reference"
            if price_type not in breakdown:
                breakdown[price_type] = 0
            breakdown[price_type] += 1

    trip = itinerary.get("trip", {})
    budget = round(float(trip.get("budget") or 0), 2)
    people = int(trip.get("people") or 0)
    remaining = round(budget - total, 2)
    over_budget = total > budget + 1e-9
    over_amount = round(total - budget, 2) if over_budget else 0.0
    tip = ""
    if over_budget:
        tip = ("超支 %.2f 元（预算 %.2f 元，预计总花费 %.2f 元）；"
               "可考虑选择更经济的交通（如普速列车）、经济型酒店或减少付费景点。" % (over_amount, budget, total))

    itinerary["summary"] = {
        "by_category": by_category,
        "total": total,
        "budget": budget,
        "remaining": remaining,
        "over_budget": over_budget,
        "over_amount": over_amount,
        "per_person": round(total / people, 2) if people else total,
        "item_count": item_count,
        "price_breakdown": breakdown,
        "generated_at": _now_iso(),
        "over_budget_tip": tip,
    }
    _refresh_warnings(itinerary)
    return itinerary


def _find_day(itinerary, day_no):
    for idx, day in enumerate(itinerary.get("days", [])):
        if int(day.get("day", 0)) == int(day_no):
            return idx, day
    raise ValueError("第 %s 天不存在" % day_no)


def _find_item(itinerary, item_id):
    for day in itinerary.get("days", []):
        for idx, item in enumerate(day.get("items", [])):
            if item.get("id") == item_id:
                return day, idx, item
    raise ValueError("行程项不存在：%s" % item_id)


def _validate_item_fields(fields, require_all=False):
    """校验并归一化可编辑字段；返回新字段字典。"""
    if not isinstance(fields, dict):
        raise ValueError("item/fields 必须为对象")
    allowed = {"name", "category", "unit", "unit_price", "quantity", "note", "hours"}
    unknown = set(fields) - allowed
    if unknown:
        raise ValueError("不支持的字段：%s" % ", ".join(sorted(unknown)))
    out = {}
    if "name" in fields:
        name = str(fields["name"] if fields["name"] is not None else "").strip()
        if not name:
            raise ValueError("名称不能为空")
        out["name"] = name
    elif require_all:
        raise ValueError("名称不能为空")
    if "category" in fields:
        if fields["category"] not in CATEGORY_LABEL_MAP:
            raise ValueError("不支持的分类：%s" % fields["category"])
        out["category"] = fields["category"]
    elif require_all:
        raise ValueError("缺少分类")
    if "unit" in fields:
        unit = str(fields["unit"] or "").strip()
        out["unit"] = unit or "项"
    elif require_all:
        out["unit"] = "项"
    if "unit_price" in fields:
        out["unit_price"] = round(_as_number(fields["unit_price"], "单价", minimum=0), 2)
    elif require_all:
        raise ValueError("缺少单价")
    if "quantity" in fields:
        out["quantity"] = _as_number(fields["quantity"], "数量", minimum=0, allow_zero=False)
        if out["quantity"] == int(out["quantity"]):
            out["quantity"] = int(out["quantity"])
    elif require_all:
        raise ValueError("缺少数量")
    if "note" in fields:
        out["note"] = str(fields["note"] if fields["note"] is not None else "")
    if "hours" in fields:
        out["hours"] = str(fields["hours"] if fields["hours"] is not None else "")
    return out


def _new_item_id(itinerary, day_no):
    existing = set()
    for day in itinerary.get("days", []):
        for item in day.get("items", []):
            existing.add(item.get("id"))
    seq = 1
    while True:
        candidate = "d%d-custom-%d" % (int(day_no), seq)
        if candidate not in existing:
            return candidate
        seq += 1


def apply_ops(itinerary, ops):
    """应用手动编辑操作（add/update/delete/move）并重算；失败抛 ValueError 且不改动入参。"""
    if isinstance(ops, dict):
        ops = [ops]
    if not isinstance(ops, list):
        raise ValueError("ops 必须为数组")
    working = copy.deepcopy(itinerary)
    for op in ops:
        if not isinstance(op, dict):
            raise ValueError("操作必须为对象")
        kind = op.get("op")
        if kind == "add":
            if "day" not in op:
                raise ValueError("add 需要 day")
            _, day = _find_day(working, op["day"])
            fields = _validate_item_fields(op.get("item"), require_all=True)
            fields.setdefault("unit", DEFAULT_UNIT.get(fields["category"], "项"))
            fields.setdefault("note", "")
            meta = {"price_type": "manual", "source": "手动编辑", "fetched_at": _now_iso()}
            new_item = _make_item(
                _new_item_id(working, op["day"]), fields["category"], fields["name"],
                fields["unit"], fields["unit_price"], fields["quantity"], meta,
                note=fields.get("note", ""))
            if "hours" in fields:
                new_item["hours"] = fields["hours"]
            index = op.get("index")
            if index is None:
                day["items"].append(new_item)
            else:
                index = int(index)
                if index < 0 or index > len(day["items"]):
                    raise ValueError("插入位置越界")
                day["items"].insert(index, new_item)
        elif kind == "update":
            item_id = op.get("item_id")
            if not item_id:
                raise ValueError("update 需要 item_id")
            _, _, item = _find_item(working, item_id)
            fields = _validate_item_fields(op.get("fields"))
            if not fields:
                raise ValueError("update 缺少修改字段")
            old_price = item.get("unit_price")
            item.update(fields)
            if "unit_price" in fields and fields["unit_price"] != old_price:
                item["price_type"] = "manual"
                item["source"] = "手动编辑"
                item["fetched_at"] = _now_iso()
        elif kind == "delete":
            item_id = op.get("item_id")
            if not item_id:
                raise ValueError("delete 需要 item_id")
            day, idx, _ = _find_item(working, item_id)
            day["items"].pop(idx)
        elif kind == "move":
            item_id = op.get("item_id")
            if not item_id:
                raise ValueError("move 需要 item_id")
            src_day, idx, item = _find_item(working, item_id)
            target_day_no = op.get("day")
            if target_day_no is None:
                raise ValueError("move 需要 day")
            _, target_day = _find_day(working, target_day_no)
            src_day["items"].pop(idx)
            index = op.get("index")
            if index is None:
                target_day["items"].append(item)
            else:
                index = int(index)
                if index < 0:
                    index = 0
                if index > len(target_day["items"]):
                    index = len(target_day["items"])
                target_day["items"].insert(index, item)
        else:
            raise ValueError("未知操作：%s" % kind)
    return recalculate(working)


def format_itinerary_text(itinerary):
    trip = itinerary["trip"]
    summary = itinerary["summary"]
    lines = []
    nights = trip.get("nights", max((trip.get("days") or 1) - 1, 0))
    lines.append("%s → %s｜%d 天 %d 晚｜%d 人｜预算 %.2f 元｜出发 %s" % (
        trip["origin"], trip["destination"], trip["days"], nights,
        trip["people"], trip["budget"], trip["start_date"]))
    lines.append("")
    for day in itinerary["days"]:
        lines.append("%s（%s）" % (day["title"], day["date"]))
        day_total = 0.0
        for idx, item in enumerate(day["items"], 1):
            label = PRICE_TYPE_LABELS.get(item.get("price_type"), item.get("price_type") or "参考价")
            lines.append("  %d. [%s] %s  ¥%.2f（%.2f × %s%s）%s | 来源：%s | 获取时间：%s" % (
                idx, CATEGORY_LABEL_MAP.get(item["category"], item["category"]), item["name"],
                item["amount"], item["unit_price"], item["quantity"],
                (" " + item["unit"]) if item.get("unit") else "",
                label, item.get("source", ""), item.get("fetched_at", "")))
            if item.get("hours"):
                lines.append("     开放信息：%s" % item["hours"])
            day_total += item["amount"]
        lines.append("  当日小计：¥%.2f" % round(day_total, 2))
        lines.append("")
    lines.append("预算汇总：")
    for key, _label in CATEGORY_LABELS:
        cat = summary["by_category"].get(key, {"label": _label, "amount": 0.0})
        lines.append("  %s：¥%.2f" % (cat["label"], cat["amount"]))
    lines.append("  合计：¥%.2f（人均 ¥%.2f）" % (summary["total"], summary["per_person"]))
    lines.append("  预算：¥%.2f｜%s" % (
        summary["budget"],
        ("超支 ¥%.2f，剩余 ¥%.2f；%s" % (summary["over_amount"], summary["remaining"], summary["over_budget_tip"]))
        if summary["over_budget"] else ("预算内，剩余 ¥%.2f" % summary["remaining"])))
    pb = summary.get("price_breakdown", {})
    lines.append("  价格标注：实时价 %d 项 / 参考价 %d 项 / 手动 %d 项" % (
        pb.get("live", 0), pb.get("reference", 0), pb.get("manual", 0)))
    for w in itinerary.get("warnings", []):
        lines.append("  · " + w)
    return "\n".join(lines)


def run_cli(argv=None):
    parser = argparse.ArgumentParser(description="一路同行 - 旅行规划与预算生成")
    parser.add_argument("text", nargs="?", default="", help="中文需求描述，如：我目前在广州，要去杭州玩 5 天，预算 5000 元，人数 3 人")
    parser.add_argument("--origin", help="出发地（覆盖文本解析）")
    parser.add_argument("--destination", help="目的地")
    parser.add_argument("--days", type=int, help="天数")
    parser.add_argument("--budget", type=float, help="总预算（元）")
    parser.add_argument("--people", type=int, help="出行人数")
    parser.add_argument("--start-date", help="出发日期 YYYY-MM-DD，默认今天")
    parser.add_argument("--json", action="store_true", help="输出 JSON")
    args = parser.parse_args(argv)

    parsed = parse_request(args.text) if args.text else {}
    origin = args.origin or parsed.get("origin")
    destination = args.destination or parsed.get("destination")
    days = args.days or parsed.get("days")
    budget = args.budget if args.budget is not None else parsed.get("budget")
    people = args.people or parsed.get("people")
    missing = [name for name, val in (("出发地", origin), ("目的地", destination),
                                      ("天数", days), ("总预算", budget), ("人数", people))
               if val is None]
    if missing:
        raise SystemExit("缺少输入项：%s。请补充文本或使用 --origin/--destination/--days/--budget/--people。"
                         % "、".join(missing))
    itinerary = generate_itinerary(origin, destination, days, budget, people,
                                   start_date=args.start_date)
    if args.json:
        return json.dumps(itinerary, ensure_ascii=False, indent=2)
    return format_itinerary_text(itinerary)


def main(argv=None):
    print(run_cli(argv))


if __name__ == "__main__":
    main()