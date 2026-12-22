#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
一路同行 - 活动规则计算（纯函数，供智能体流程与测试复用）

覆盖：
- 名额校验 / 满员判断（R5 / #19 #28 #46）
- 重复报名、同一时段冲突校验（R5 / #46）
- 退出/取消（R5 / #62）
- 过期判断（D4 / #22）
- 费用分摊（R11 / #34）

设计原则：不读写文件、不依赖智能体框架，只做纯计算，便于单测与复用。
"""

import re
from datetime import date, datetime

PHONE_RE = re.compile(r"^1[3-9]\d{9}$")


def normalize_phone(raw):
    """手机号归一化为 11 位（与 send_sms.normalize_phone 保持一致）。"""
    if raw is None:
        return None
    digits = re.sub(r"[^\d+]", "", str(raw).strip())
    if digits.startswith("+"):
        digits = digits[1:]
    if len(digits) == 13 and digits.startswith("86"):
        digits = digits[2:]
    digits = digits.lstrip("0")
    return digits if PHONE_RE.match(digits) else None


def participants_of(activity):
    """返回参与者列表（兼容缺字段）。"""
    return list(activity.get("participants") or [])


def participant_count(activity):
    return len(participants_of(activity))


def remaining_slots(activity):
    """剩余名额：max_participants 为空时返回 None（不限）。"""
    mp = activity.get("max_participants")
    if not isinstance(mp, int) or mp <= 0:
        return None
    return max(0, mp - participant_count(activity))


def is_full(activity):
    slots = remaining_slots(activity)
    return slots == 0


def is_expired(activity, today=None):
    """活动日期早于今天 → 已过期（匹配与搜索结果中应过滤）。"""
    today = today or date.today()
    d = activity.get("date")
    if not d:
        return False
    try:
        return datetime.strptime(str(d), "%Y-%m-%d").date() < today
    except ValueError:
        return False


def find_duplicate(activity, contact):
    """当前联系人是否已在该活动中。"""
    phone = normalize_phone(contact)
    if not phone:
        return False
    return any(normalize_phone(p.get("contact")) == phone for p in participants_of(activity))


def find_conflicts(activities, contact, target):
    """同一时段（同日期 + 同时间）已参加的其他活动。"""
    phone = normalize_phone(contact)
    if not phone:
        return []
    d, t = target.get("date"), target.get("time")
    conflicts = []
    for a in activities:
        if a.get("id") == target.get("id"):
            continue
        if a.get("date") != d or a.get("time") != t:
            continue
        if a.get("status") not in (None, "open", "full"):
            continue
        if any(normalize_phone(p.get("contact")) == phone for p in participants_of(a)):
            conflicts.append(a)
    return conflicts


def can_join(activity, contact, activities, today=None):
    """加入前校验，返回 (ok, reason)。

    顺序：过期 → 满员 → 重复报名 → 时段冲突。
    """
    if is_expired(activity, today):
        return False, "活动已过期，不能加入"
    if is_full(activity):
        return False, "活动人数已满"
    if find_duplicate(activity, contact):
        return False, "你已报名该活动"
    conflicts = find_conflicts(activities, contact, activity)
    if conflicts:
        names = "、".join(c.get("activity_desc") or c.get("location", "") for c in conflicts)
        return False, f"同一时段已参加其他活动：{names}，请先取消或改选"
    return True, ""


def add_participant(activity, name, contact, gender=None, now=None):
    """把参与者加入活动（返回新 dict，不改入参）。"""
    now = now or datetime.now()
    a = dict(activity)
    parts = participants_of(activity)
    parts.append({
        "name": name,
        "gender": gender,
        "contact": normalize_phone(contact) or contact,
        "joined_at": now.strftime("%Y-%m-%dT%H:%M:%S+08:00"),
    })
    a["participants"] = parts
    if a.get("status") == "open" and is_full(a):
        a["status"] = "full"
    return a


def leave_activity(activity, contact):
    """退出活动，返回 (新的 activity, ok, reason)。"""
    phone = normalize_phone(contact)
    if not phone:
        return activity, False, "联系方式格式无效"
    parts = participants_of(activity)
    kept = [p for p in parts if normalize_phone(p.get("contact")) != phone]
    if len(kept) == len(parts):
        return activity, False, "你不在该活动的参与者列表中"
    a = dict(activity)
    a["participants"] = kept
    if a.get("status") == "full":
        a["status"] = "open"
    return a, True, "已退出，名额已释放"


def can_cancel(activity, today=None):
    """活动发起前是否还能取消（发起人取消整个活动）。"""
    today = today or date.today()
    if activity.get("status") in ("cancelled", "expired"):
        return False, "活动已取消或过期"
    if is_expired(activity, today):
        return False, "活动已过期"
    return True, ""


def settle_expenses(expense_items, participant_count):
    """费用分摊：返回 (总额, 每人应付, 明细)。

    expense_items: [{"name": "车费", "amount": 120, "payer": "叮当"}]
    """
    total = 0
    detail = []
    for item in expense_items or []:
        amount = float(item.get("amount") or 0)
        total += amount
        detail.append({
            "name": item.get("name", "费用"),
            "amount": amount,
            "payer": item.get("payer", ""),
        })
    n = max(1, int(participant_count or 1))
    return total, round(total / n, 2), detail