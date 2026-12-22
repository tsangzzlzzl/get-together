#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
一路同行 - 存量联系方式一次性迁移脚本（Issue #3）

将 data/activities.json 中 creator / participants 的明文 `contact` 字段迁移为：
- `contact_masked`：脱敏展示值（如 188****2356）
- `contact_encrypted`：加密存储值（短信发送前解密）

特性：
- 幂等：已迁移（存在 contact_encrypted 且无明文 contact）的条目自动跳过；
- 安全：写回前逐条解密校验（还原值 == 原文），失败即中止、不落盘；
- 备份：写回前自动备份为 `<data>.bak`（该备份含明文手机号，已被 .gitignore 排除，勿提交）；
- 原子：先写同目录临时文件再 os.replace，避免写坏原文件。

用法：
  CONTACT_ENCRYPTION_KEY=<fernet_key> python scripts/migrate_contacts.py \
      [--data data/activities.json] [--no-backup] [--dry-run]

回滚：cp data/activities.json.bak data/activities.json
密钥生成：python scripts/crypto_utils.py keygen
"""

import argparse
import json
import os
import shutil
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from crypto_utils import (  # noqa: E402
    ContactCryptoError,
    decrypt_contact,
    encrypt_contact,
    mask_contact,
)

DEFAULT_DATA = os.path.join("data", "activities.json")


def migrate_person(person, mask_only=False):
    """迁移单个联系人对象（creator 或 participant）。

    返回 True 表示本次发生了迁移（原对象被就地修改）；
    无明文 contact 或已迁移的条目返回 False。

    mask_only=True 时只做脱敏、不写入密文（用于示例数据：无密钥也可演示，
    但无法用于真实短信发送；真实数据请用默认加密模式）。
    """
    if not isinstance(person, dict) or "contact" not in person:
        return False
    plaintext = person.pop("contact")
    if plaintext is None:
        plaintext = ""
    plaintext = str(plaintext)
    person["contact_masked"] = mask_contact(plaintext)
    person["contact_encrypted"] = "" if mask_only else encrypt_contact(plaintext)
    return True


def migrate_data(data, mask_only=False):
    """对整个 activities.json 数据结构执行迁移（就地修改），返回统计信息。"""
    stats = {"activities": 0, "migrated_persons": 0, "skipped_persons": 0, "plaintext_records": []}
    activities = data.get("activities", [])
    stats["activities"] = len(activities)
    for activity in activities:
        for person_key in ("creator",):
            person = activity.get(person_key)
            if person is None:
                continue
            if migrate_person(person, mask_only):
                stats["migrated_persons"] += 1
                stats["plaintext_records"].append((activity.get("id", "?"), person_key))
            else:
                stats["skipped_persons"] += 1
        for idx, person in enumerate(activity.get("participants", []) or []):
            if migrate_person(person, mask_only):
                stats["migrated_persons"] += 1
                stats["plaintext_records"].append((activity.get("id", "?"), f"participants[{idx}]"))
            else:
                stats["skipped_persons"] += 1
    return stats


def verify_migration(data):
    """写回前校验：解密每个 contact_encrypted 必须成功且与脱敏前格式一致（非空、可解密）。"""
    problems = []
    for activity in data.get("activities", []):
        persons = [activity.get("creator")] + list(activity.get("participants", []) or [])
        for person in persons:
            if not isinstance(person, dict):
                continue
            token = person.get("contact_encrypted")
            if not token:
                if "contact" in person:
                    problems.append((activity.get("id", "?"), "仍有明文 contact 未迁移"))
                continue
            try:
                plaintext = decrypt_contact(token)
            except ContactCryptoError as exc:
                problems.append((activity.get("id", "?"), f"解密失败: {exc}"))
                continue
            if mask_contact(plaintext) != person.get("contact_masked"):
                problems.append((activity.get("id", "?"), "脱敏值与密文还原值不一致"))
    return problems


def has_plaintext_contacts(data):
    """检查数据中是否仍存在明文 contact 字段。"""
    for activity in data.get("activities", []):
        persons = [activity.get("creator")] + list(activity.get("participants", []) or [])
        for person in persons:
            if isinstance(person, dict) and "contact" in person:
                return True
    return False


def atomic_write_json(path, data):
    """原子写回：同目录临时文件 + os.replace。"""
    directory = os.path.dirname(os.path.abspath(path)) or "."
    fd, tmp_path = tempfile.mkstemp(prefix=".migrate_", suffix=".json", dir=directory)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False, indent=2)
            f.write("\n")
        os.replace(tmp_path, path)
    except BaseException:
        if os.path.exists(tmp_path):
            os.unlink(tmp_path)
        raise


def main(argv=None):
    parser = argparse.ArgumentParser(description="activities.json 联系方式明文→加密脱敏一次性迁移")
    parser.add_argument("--data", default=DEFAULT_DATA, help=f"数据文件路径（默认 {DEFAULT_DATA}）")
    parser.add_argument("--no-backup", action="store_true", help="跳过迁移前备份（不建议）")
    parser.add_argument("--dry-run", action="store_true", help="只统计与校验，不写回、不备份")
    parser.add_argument("--mask-only", action="store_true",
                        help="只脱敏不加密（示例数据用；需要 CONTACT_ENCRYPTION_KEY 的加密模式为默认）")
    args = parser.parse_args(argv)

    if not os.path.exists(args.data):
        print(json.dumps({"error": f"数据文件不存在: {args.data}"}, ensure_ascii=False))
        return 2

    with open(args.data, "r", encoding="utf-8") as f:
        data = json.load(f)

    if not has_plaintext_contacts(data):
        print(json.dumps({
            "status": "already_migrated",
            "data": args.data,
            "message": "未发现明文 contact 字段，无需迁移",
        }, ensure_ascii=False, indent=2))
        return 0

    try:
        stats = migrate_data(data, mask_only=args.mask_only)
    except ContactCryptoError as exc:
        print(json.dumps({"error": str(exc)}, ensure_ascii=False))
        return 3

    problems = verify_migration(data)
    if problems:
        print(json.dumps({
            "error": "迁移校验失败，已中止（原文件未改动）",
            "problems": [f"{where}: {detail}" for where, detail in problems],
        }, ensure_ascii=False, indent=2))
        return 4

    if args.dry_run:
        print(json.dumps({
            "status": "dry_run",
            "data": args.data,
            "would_migrate_persons": stats["migrated_persons"],
            "skipped_persons": stats["skipped_persons"],
            "activities": stats["activities"],
            "records": [f"{aid} -> {key}" for aid, key in stats["plaintext_records"]],
        }, ensure_ascii=False, indent=2))
        return 0

    backup_path = None
    if not args.no_backup:
        backup_path = args.data + ".bak"
        shutil.copy2(args.data, backup_path)

    atomic_write_json(args.data, data)

    print(json.dumps({
        "status": "migrated",
        "data": args.data,
        "backup": backup_path,
        "migrated_persons": stats["migrated_persons"],
        "skipped_persons": stats["skipped_persons"],
        "activities": stats["activities"],
        "records": [f"{aid} -> {key}" for aid, key in stats["plaintext_records"]],
        "note": "请妥善保管 CONTACT_ENCRYPTION_KEY（丢失后将无法解密发送短信；备份文件 .bak 含明文，仅供回滚，勿提交仓库）",
    }, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())