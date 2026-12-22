#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
一路同行 - 活动数据导出（R10 / #42）

用法：
  python scripts/export_data.py --format json --out export/activities.json
  python scripts/export_data.py --format csv --out export/activities.csv --include-contact

默认对联系方式脱敏（138****1111）；只有显式 --include-contact 才导出完整号码。
"""

import sys
import os
import json
import csv
import argparse
from datetime import datetime


def mask_phone(phone):
    p = str(phone or "")
    return p[:3] + "****" + p[-4:] if len(p) >= 7 else p


def load_activities(path):
    with open(path, "r", encoding="utf-8") as f:
        raw = json.load(f)
    if isinstance(raw, dict) and "activities" in raw:
        return raw["activities"]
    if isinstance(raw, dict):
        return list(raw.values())
    return raw


def flatten(a, include_contact):
    creator = a.get("creator") or {}
    parts = a.get("participants") or []
    def contact(p):
        c = p.get("contact", "")
        return c if include_contact else mask_phone(c)
    return {
        "id": a.get("id"),
        "date": a.get("date"),
        "time": a.get("time"),
        "city": a.get("city"),
        "location": a.get("location"),
        "meeting_point": a.get("meeting_point"),
        "activity_desc": a.get("activity_desc"),
        "tags": "|".join(a.get("tags") or []),
        "status": a.get("status"),
        "max_participants": a.get("max_participants"),
        "participant_count": len(parts),
        "participants": "|".join(f"{p.get('name', '')}({contact(p)})" for p in parts),
        "creator": f"{creator.get('name', '')}({contact(creator)})",
        "created_at": a.get("created_at"),
    }


def main():
    try:
        if sys.stdout.encoding and sys.stdout.encoding.lower() not in ("utf-8", "utf8"):
            sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass

    parser = argparse.ArgumentParser(description="活动数据导出")
    parser.add_argument("--data", default=os.path.join("data", "activities.json"))
    parser.add_argument("--format", choices=["json", "csv"], default="json")
    parser.add_argument("--out", default="")
    parser.add_argument("--include-contact", action="store_true",
                        help="导出完整联系方式（默认脱敏）")
    args = parser.parse_args()

    activities = load_activities(args.data)
    rows = [flatten(a, args.include_contact) for a in activities]

    out = args.out or os.path.join("export", f"activities.{args.format}")
    os.makedirs(os.path.dirname(out) or ".", exist_ok=True)

    if args.format == "json":
        with open(out, "w", encoding="utf-8") as f:
            json.dump({
                "exported_at": datetime.now().strftime("%Y-%m-%dT%H:%M:%S+08:00"),
                "count": len(rows),
                "contact_exported": bool(args.include_contact),
                "activities": rows,
            }, f, ensure_ascii=False, indent=2)
            f.write("\n")
    else:
        with open(out, "w", encoding="utf-8-sig", newline="") as f:
            writer = csv.DictWriter(f, fieldnames=list(rows[0].keys()) if rows else ["id"])
            writer.writeheader()
            writer.writerows(rows)

    print(f"已导出 {len(rows)} 条活动 → {out}")
    print(f"联系方式：{'完整（注意脱敏要求）' if args.include_contact else '已脱敏'}")
    sys.exit(0)


if __name__ == "__main__":
    main()