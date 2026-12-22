#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
一路同行 - 活动数据校验脚本（纯标准库）

用途：提交/演示前快速发现 activities.json 的字段缺失、格式错误、标签越界等问题。
用法：
  python scripts/validate_data.py [--data data/activities.json] [--fix-dates]

--fix-dates：把测试数据的日期整体平移到「今天/明天/后天」附近，便于按当天演示。
"""

import sys
import json
import re
import os
import argparse
from datetime import date, datetime, timedelta

# 与 skill/SKILL.md「兴趣标签体系」保持一致（七大类）；运行时优先读取 config/tags.json（R9 配置抽离）
FALLBACK_TAGS = {
    # 运动户外
    "跑步", "爬山", "骑行", "徒步", "露营", "滑雪", "游泳", "球类", "健身", "滑板",
    # 自然观光
    "赏花", "看海", "日出", "日落", "公园", "动物园", "植物园", "古镇", "观光", "旅游",
    # 美食探店
    "美食", "探店", "咖啡", "夜市", "烘焙", "火锅",
    # 人文艺术
    "展览", "博物馆", "美术馆", "话剧", "书店", "摄影",
    # 演出赛事
    "演唱会", "音乐节", "体育赛事", "电竞比赛", "漫展", "脱口秀", "体育",
    # 休闲娱乐
    "游乐园", "主题公园", "KTV", "桌游", "剧本杀", "密室",
    # 社交聚会
    "聚会", "野餐", "Citywalk", "桌游局",
}

REQUIRED_FIELDS = ["id", "location", "city", "date", "time", "activity_desc", "tags", "status"]
VALID_STATUS = {"open", "full", "expired", "cancelled"}
DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
TIME_RE = re.compile(r"^\d{2}:\d{2}$")
PHONE_RE = re.compile(r"^1[3-9]\d{9}$")


def load_data(path):
    with open(path, "r", encoding="utf-8") as f:
        raw = json.load(f)
    if isinstance(raw, dict) and "activities" in raw:
        return raw["activities"], raw
    if isinstance(raw, dict):
        # 兼容 {"act_xxx": {...}} 形式
        return list(raw.values()), raw
    return raw, raw


def load_tag_whitelist(path=None):
    """优先从 config/tags.json 读取标签白名单；缺失时回退内置集合。"""
    path = path or os.path.join("config", "tags.json")
    try:
        with open(path, "r", encoding="utf-8") as f:
            cfg = json.load(f)
        tags = {t for v in cfg.get("categories", {}).values() for t in v}
        return tags or set(FALLBACK_TAGS)
    except Exception:
        return set(FALLBACK_TAGS)


def validate(activities, tag_whitelist=None):
    tag_whitelist = tag_whitelist or set(FALLBACK_TAGS)
    errors = []
    warnings = []
    ids = set()

    for idx, a in enumerate(activities, 1):
        aid = a.get("id") or f"<第{idx}条无id>"
        for f in REQUIRED_FIELDS:
            if a.get(f) in (None, "", []):
                errors.append(f"{aid}: 缺少必填字段 `{f}`")
        if aid in ids:
            errors.append(f"{aid}: id 重复")
        ids.add(aid)

        d = a.get("date", "")
        if d and not DATE_RE.match(str(d)):
            errors.append(f"{aid}: date 格式应为 YYYY-MM-DD，实际 `{d}`")
        elif d:
            try:
                datetime.strptime(d, "%Y-%m-%d")
            except ValueError:
                errors.append(f"{aid}: date 不是合法日期 `{d}`")

        t = a.get("time", "")
        if t and not TIME_RE.match(str(t)):
            errors.append(f"{aid}: time 格式应为 HH:MM，实际 `{t}`")

        tags = a.get("tags") or []
        if not isinstance(tags, list) or not tags:
            errors.append(f"{aid}: tags 必须是非空数组")
        else:
            for tag in tags:
                if tag not in tag_whitelist:
                    errors.append(f"{aid}: 标签 `{tag}` 不在标签体系内（见 skill/SKILL.md「兴趣标签体系」）")

        status = a.get("status")
        if status and status not in VALID_STATUS:
            errors.append(f"{aid}: status `{status}` 不合法（允许：{'/'.join(sorted(VALID_STATUS))}）")

        mp = a.get("max_participants")
        if mp is not None and (not isinstance(mp, int) or mp <= 0):
            errors.append(f"{aid}: max_participants 必须为正整数或 null，实际 `{mp}`")

        if a.get("date") and DATE_RE.match(str(a.get("date"))):
            try:
                if datetime.strptime(a["date"], "%Y-%m-%d").date() < date.today():
                    warnings.append(f"{aid}: 活动日期 {a['date']} 已过期（匹配时会被过滤）")
            except ValueError:
                pass

        # 联系方式：不允许明文 contact；展示用 contact_masked
        for p in [a.get("creator", {})] + (a.get("participants") or []):
            p = p or {}
            if "contact" in p and p.get("contact"):
                errors.append(f"{aid}: 存在明文 `contact` 字段，请用 scripts/migrate_contacts.py 迁移为 contact_masked/contact_encrypted")
            masked = p.get("contact_masked", "")
            if masked and "*" not in str(masked):
                warnings.append(f"{aid}: contact_masked 看起来未脱敏：`{masked}`")

        # 参与者数不得超过上限
        participants = a.get("participants") or []
        if mp and len(participants) > mp:
            errors.append(f"{aid}: 参与者 {len(participants)} 人超过上限 {mp}")

    return errors, warnings


def shift_dates(activities):
    """把日期平移到今天/明天/后天，便于按当天演示。"""
    today = date.today()
    shifted = []
    for i, a in enumerate(activities):
        old = a.get("date")
        if old and DATE_RE.match(str(old)):
            na = dict(a)
            na["date"] = (today + timedelta(days=i % 3)).isoformat()
            activities[i] = na          # 关键：替换回列表
            shifted.append((old, na["date"]))
        else:
            shifted.append((old, old))
    return activities, shifted


def main():
    # Windows 控制台常见 GBK 编码，打印 ✅/⚠️ 会 UnicodeEncodeError → 统一切 UTF-8
    try:
        if sys.stdout.encoding and sys.stdout.encoding.lower() not in ("utf-8", "utf8"):
            sys.stdout.reconfigure(encoding="utf-8", errors="replace")
            sys.stderr.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass

    parser = argparse.ArgumentParser(description="活动数据校验")
    parser.add_argument("--data", default=os.path.join("data", "activities.json"))
    parser.add_argument("--fix-dates", action="store_true", help="把测试日期平移到今天/明天/后天")
    args = parser.parse_args()

    activities, raw = load_data(args.data)

    if args.fix_dates:
        activities, shifted = shift_dates(activities)
        if isinstance(raw, dict) and "activities" in raw:
            raw["activities"] = activities
        elif isinstance(raw, list):
            raw = activities
        else:
            raw = activities
        with open(args.data, "w", encoding="utf-8") as f:
            json.dump(raw, f, ensure_ascii=False, indent=2)
            f.write("\n")
        print(f"已平移日期 {len(shifted)} 条 → {args.data}")

    errors, warnings = validate(activities, load_tag_whitelist())

    print(f"\n校验文件：{args.data}")
    print(f"活动条数：{len(activities)}")
    if warnings:
        print(f"\n⚠️ 警告 {len(warnings)} 项（不阻断）：")
        for w in warnings:
            print("  - " + w)
    if errors:
        print(f"\n❌ 错误 {len(errors)} 项（需修复）：")
        for e in errors:
            print("  - " + e)
        sys.exit(1)
    print("\n✅ 校验通过")
    sys.exit(0)


if __name__ == "__main__":
    main()