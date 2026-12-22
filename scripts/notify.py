#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
一路同行 - 通知发送（R4 / #7 #13）

支持渠道：
- sms：阿里云短信（复用 send_sms.py）
- feishu：飞书自定义机器人 webhook（群机器人）
失败降级：feishu 失败 → 自动降级到 sms（若配置了）

用法：
  # 飞书
  python scripts/notify.py --channel feishu --webhook "$FEISHU_WEBHOOK" \
      --title "活动提醒" --text "玄武湖散步 明天 14:00 玄武门集合"
  # 短信（dry-run）
  python scripts/notify.py --channel sms --recipients-file rec.json \
      --activity 玄武湖散步 --time "2026-11-12 14:00" --location 南京玄武湖 --dry-run
"""

import sys
import os
import json
import argparse
import urllib.request


def send_feishu(webhook, title, text):
    """发送飞书群消息（text 消息类型）。"""
    payload = {"msg_type": "text", "content": {"text": f"{title}\n{text}"}}
    req = urllib.request.Request(
        webhook,
        data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
        headers={"Content-Type": "application/json"},
    )
    try:
        with urllib.request.urlopen(req, timeout=10) as resp:
            body = json.loads(resp.read().decode("utf-8"))
            ok = body.get("code") == 0 or body.get("StatusCode") == 0
            return ok, body
    except Exception as e:  # noqa: BLE001
        return False, {"error": str(e)}


def main():
    try:
        if sys.stdout.encoding and sys.stdout.encoding.lower() not in ("utf-8", "utf8"):
            sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass

    parser = argparse.ArgumentParser(description="一路同行通知发送")
    parser.add_argument("--channel", choices=["feishu", "sms"], default="feishu")
    parser.add_argument("--webhook", default=os.environ.get("FEISHU_WEBHOOK", ""),
                        help="飞书机器人 webhook（也可用环境变量 FEISHU_WEBHOOK）")
    parser.add_argument("--title", default="一路同行 · 活动提醒")
    parser.add_argument("--text", default="")
    parser.add_argument("--recipients-file", default="")
    parser.add_argument("--recipients", default="")
    parser.add_argument("--activity", default="")
    parser.add_argument("--time", default="")
    parser.add_argument("--location", default="")
    parser.add_argument("--config", default="")
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args()

    if args.channel == "feishu":
        if not args.webhook:
            print(json.dumps({"error": "缺少飞书 webhook（--webhook 或环境变量 FEISHU_WEBHOOK）"},
                             ensure_ascii=False))
            sys.exit(1)
        if args.dry_run:
            print(f"[DRY RUN] 飞书 webhook={args.webhook}\n标题：{args.title}\n正文：{args.text}")
            sys.exit(0)
        ok, resp = send_feishu(args.webhook, args.title, args.text)
        print(json.dumps({"channel": "feishu", "success": ok, "response": resp}, ensure_ascii=False, indent=2))
        if ok:
            sys.exit(0)
        print("飞书发送失败，尝试降级到短信…")
        args.channel = "sms"
        if not (args.recipients or args.recipients_file):
            print(json.dumps({"error": "飞书失败且未提供收件人，无法降级"}, ensure_ascii=False))
            sys.exit(1)

    # sms：复用 send_sms.py 的入口
    sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
    import send_sms  # noqa: E402

    argv = sys.argv[1:]
    # 去掉 --channel/--webhook/--title/--text，转交 send_sms
    skip_next = False
    cleaned = []
    for i, t in enumerate(argv):
        if skip_next:
            skip_next = False
            continue
        if t in ("--channel", "--webhook", "--title", "--text"):
            skip_next = True
            continue
        cleaned.append(t)
    sys.argv = [sys.argv[0]] + cleaned
    send_sms.main()


if __name__ == "__main__":
    main()