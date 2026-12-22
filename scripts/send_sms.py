#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
一路同行 - 短信提醒发送模块
支持阿里云短信服务，使用 Python 标准库（无需额外安装依赖）

用法：
  python scripts/send_sms.py --recipients '[{"phone":"188xxx","name":"叮当"}]' \
      --activity "玄武湖散步" --time "2026-07-24 14:00" --location "南京玄武湖" [--dry-run] [--config config/sms_config.json]

配置来源（按优先级）：
  1) --config 指定的 JSON 文件
  2) 环境变量：SMS_ACCESS_KEY_ID / SMS_ACCESS_KEY_SECRET / SMS_SIGN_NAME / SMS_TEMPLATE_CODE
     （--config 因此为可选；纯环境变量方式可用于容器/CI）

配置文件格式：
{
  "provider": "aliyun",
  "aliyun": {
    "access_key_id": "你的AccessKey ID",
    "access_key_secret": "你的AccessKey Secret",
    "sign_name": "一路同行",
    "template_code": "SMS_XXXXXXXXX"
  },
  "default_template": "【{sign}】{name}，你参加的「{activity}」将于{time}在{location}开始，记得准时参加哦！"
}
注意：模板占位符支持 `{name}` 与 `${name}` 两种写法，脚本会统一替换。
"""

import sys
import os
import re
import json
import hmac
import hashlib
import base64
import urllib.request
import urllib.parse
import uuid
from datetime import datetime

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
try:
    from crypto_utils import ContactCryptoError, decrypt_contact  # noqa: E402
except Exception:  # pragma: no cover - 加密模块缺失时降级为仅支持明文
    ContactCryptoError = Exception  # type: ignore
    decrypt_contact = None  # type: ignore

ENV_ACCESS_KEY_ID = "ALIYUN_ACCESS_KEY_ID"
ENV_ACCESS_KEY_SECRET = "ALIYUN_ACCESS_KEY_SECRET"
ENV_ACCESS_KEY_ID_COMPAT = "SMS_ACCESS_KEY_ID"
ENV_ACCESS_KEY_SECRET_COMPAT = "SMS_ACCESS_KEY_SECRET"
ENV_SIGN_NAME = "SMS_SIGN_NAME"
ENV_TEMPLATE_CODE = "SMS_TEMPLATE_CODE"

# 占位 AccessKey（如 LTAI5tXXXXXXXX）判定：真实 AK 后续为随机字母数字
_PLACEHOLDER_AK_PATTERN = re.compile(r"^LTAI5tX{4,}$", re.IGNORECASE)

DEFAULT_TEMPLATE = "【{sign}】{name}，你参加的「{activity}」将于{time}在{location}开始，记得准时参加哦！"
PHONE_PATTERN = re.compile(r"^1[3-9]\d{9}$")


def normalize_phone(raw):
    """将各种写法的手机号归一化为 11 位纯数字；无法归一化返回 None。

    支持：+86 13800001111 / 86-138-0000-1111 / 138 0000 1111 / (138)00001111
    """
    if raw is None:
        return None
    s = str(raw).strip()
    # 去除非数字字符（保留开头的 + 用于识别国家码）
    digits = re.sub(r"[^\d+]", "", s)
    if digits.startswith("+"):
        digits = digits[1:]
    # 去掉 86 国家码前缀（仅当总长度为 13）
    if len(digits) == 13 and digits.startswith("86"):
        digits = digits[2:]
    # 去掉前导 0（部分输入法习惯）
    digits = digits.lstrip("0")
    if PHONE_PATTERN.match(digits):
        return digits
    return None


def load_config(config_path):
    """读取配置：文件优先，缺失时回退环境变量。返回 (config, source)。"""
    config = {}
    source = None
    if config_path:
        with open(config_path, "r", encoding="utf-8") as f:
            config = json.load(f)
        source = f"file:{config_path}"
    else:
        env_id = os.environ.get(ENV_ACCESS_KEY_ID) or os.environ.get(ENV_ACCESS_KEY_ID_COMPAT)
        env_secret = os.environ.get(ENV_ACCESS_KEY_SECRET) or os.environ.get(ENV_ACCESS_KEY_SECRET_COMPAT)
        aliyun = {
            "access_key_id": env_id or "",
            "access_key_secret": env_secret or "",
            "sign_name": os.environ.get(ENV_SIGN_NAME, "一路同行"),
            "template_code": os.environ.get(ENV_TEMPLATE_CODE, ""),
        }
        if env_id and env_secret:
            config = {"provider": "aliyun", "aliyun": aliyun}
            source = "env"
        else:
            config = {"provider": "aliyun", "aliyun": aliyun,
                      "default_template": DEFAULT_TEMPLATE}
            source = "env(empty)"
    config.setdefault("default_template", DEFAULT_TEMPLATE)
    return config, source


def _clean_credential(value):
    """空串与占位文案视为缺失（如「你的AccessKey ID」、LTAI5tXXXX）。"""
    if value is None:
        return ""
    value = str(value).strip()
    if not value or value.startswith("你的") or _PLACEHOLDER_AK_PATTERN.match(value):
        return ""
    return value


def resolve_aliyun_credentials(config):
    """解析阿里云凭证：环境变量优先（ALIYUN_*，兼容 SMS_*），配置文件兜底。

    返回 (access_key_id, access_key_secret, source)，source 为 env/config/None。
    """
    env_id = _clean_credential(os.environ.get(ENV_ACCESS_KEY_ID)) or _clean_credential(os.environ.get(ENV_ACCESS_KEY_ID_COMPAT))
    env_secret = _clean_credential(os.environ.get(ENV_ACCESS_KEY_SECRET)) or _clean_credential(os.environ.get(ENV_ACCESS_KEY_SECRET_COMPAT))
    if env_id and env_secret:
        return env_id, env_secret, "env"
    if env_id or env_secret:
        print(json.dumps({
            "error": f"环境变量需同时设置：{ENV_ACCESS_KEY_ID} / {ENV_ACCESS_KEY_SECRET}（或兼容名 {ENV_ACCESS_KEY_ID_COMPAT} / {ENV_ACCESS_KEY_SECRET_COMPAT}）"
        }, ensure_ascii=False))
        sys.exit(1)

    aliyun = config.get("aliyun", {}) if isinstance(config, dict) else {}
    cfg_id = _clean_credential(aliyun.get("access_key_id"))
    cfg_secret = _clean_credential(aliyun.get("access_key_secret"))
    if cfg_id and cfg_secret:
        return cfg_id, cfg_secret, "config"
    return "", "", None


def percent_encode(s):
    """URL 编码（阿里云特殊规则）"""
    s = str(s)
    res = urllib.parse.quote(s, safe="")
    res = res.replace("+", "%20")
    res = res.replace("*", "%2A")
    res = res.replace("%7E", "~")
    return res


def build_signature(params, secret, method="POST"):
    """构建阿里云 API 签名（POP 签名算法）"""
    sorted_keys = sorted(params.keys())
    canonicalized_query = "&".join([
        f"{percent_encode(k)}={percent_encode(params[k])}"
        for k in sorted_keys
    ])
    string_to_sign = f"{method}&{percent_encode('/')}&{percent_encode(canonicalized_query)}"
    h = hmac.new(
        (secret + "&").encode("utf-8"),
        string_to_sign.encode("utf-8"),
        hashlib.sha1,
    )
    return base64.b64encode(h.digest()).decode("utf-8")


def render_template(template, template_param, sign_name):
    """渲染模板：同时支持 ${key} 与 {key} 两种占位符（含 ${sign} 与 {sign}）。"""
    text = template.replace("${sign}", sign_name).replace("{sign}", sign_name)
    # 先替换 ${key}，再替换 {key}
    for key, value in template_param.items():
        text = text.replace("${" + key + "}", str(value))
        text = text.replace("{" + key + "}", str(value))
    return text


def send_aliyun_sms(recipients, template_param, config):
    """通过阿里云短信服务逐条发送（每位收件人独立模板参数）"""
    access_key_id, access_key_secret, source = resolve_aliyun_credentials(config)
    if source is None:
        print(json.dumps({
            "error": f"阿里云凭证缺失：请设置环境变量 {ENV_ACCESS_KEY_ID} / {ENV_ACCESS_KEY_SECRET}，"
                     f"或在配置文件 aliyun 节点填入 access_key_id / access_key_secret"
        }, ensure_ascii=False))
        sys.exit(1)

    results = []
    for r in recipients:
        phone = r["phone"]
        params = {
            "AccessKeyId": access_key_id,
            "Action": "SendSms",
            "Format": "JSON",
            "PhoneNumbers": phone,
            "RegionId": "cn-hangzhou",
            "SignName": aliyun_config["sign_name"],
            "SignatureMethod": "HMAC-SHA1",
            "SignatureNonce": str(uuid.uuid4()),
            "SignatureVersion": "1.0",
            "TemplateCode": aliyun_config["template_code"],
            "TemplateParam": json.dumps(template_param, ensure_ascii=False),
            "Timestamp": datetime.utcnow().strftime("%Y-%m-%dT%H:%M:%SZ"),
            "Version": "2017-05-25",
        }
        params["Signature"] = build_signature(params, access_key_secret)
        encoded_params = urllib.parse.urlencode(params).encode("utf-8")
        req = urllib.request.Request(
            "https://dysmsapi.aliyuncs.com/",
            data=encoded_params,
            headers={"Content-Type": "application/x-www-form-urlencoded"},
        )
        try:
            with urllib.request.urlopen(req, timeout=10) as resp:
                result = json.loads(resp.read().decode("utf-8"))
                results.append({
                    "phone": phone,
                    "name": r.get("name", ""),
                    "success": result.get("Code") == "OK",
                    "code": result.get("Code"),
                    "message": result.get("Message", ""),
                })
        except Exception as e:  # noqa: BLE001 - 网络异常统一降级为失败记录
            results.append({
                "phone": phone,
                "name": r.get("name", ""),
                "success": False,
                "code": "NETWORK_ERROR",
                "message": str(e),
            })
    return results


def send_sms_dry_run(recipients, template_param_by_phone, config):
    """模拟发送：逐人打印预览，便于核对真实发送效果（不调用 API）。"""
    template = config.get("default_template", DEFAULT_TEMPLATE)
    sign_name = config.get("aliyun", {}).get("sign_name", "一路同行")
    results = []
    for r in recipients:
        phone = r["phone"]
        text = render_template(template, template_param_by_phone[phone], sign_name)
        print(f"[DRY RUN] 短信发送至 {phone}（{r.get('name', '')}）：{text}")
        results.append({
            "phone": phone,
            "name": r.get("name", ""),
            "success": True,
            "code": "DRY_RUN",
            "message": text,
        })
    return results


def resolve_recipient_phone(recipient):
    """解析单个收件人的手机号：优先密文字段 phone_encrypted，兼容明文 phone。

    返回 (原始手机号字符串或 None, 姓名)。密文解密失败时直接退出（避免静默漏发）。
    """
    name = recipient.get("name", "伙伴")
    encrypted = recipient.get("phone_encrypted")
    if encrypted:
        if decrypt_contact is None:
            print(json.dumps({"error": "收件人使用 phone_encrypted，但缺少 crypto_utils 模块"}, ensure_ascii=False))
            sys.exit(2)
        try:
            return decrypt_contact(encrypted), name
        except ContactCryptoError as exc:
            print(json.dumps({"error": f"收件人 {name} 手机号解密失败：{exc}"}, ensure_ascii=False))
            sys.exit(2)
    return recipient.get("phone"), name


def main():
    import argparse
    parser = argparse.ArgumentParser(description="一路同行短信提醒")
    parser.add_argument("--config", required=False,
                        help="短信配置文件路径（可省略，改用环境变量 ALIYUN_ACCESS_KEY_ID / ALIYUN_ACCESS_KEY_SECRET）")
    parser.add_argument("--recipients", required=False,
                        help='收件人 JSON 数组 [{"phone":"188xxx","name":"叮当"}] 或 [{"phone_encrypted":"gAAAA...","name":"叮当"}]')
    parser.add_argument("--recipients-file", required=False,
                        help="收件人 JSON 文件路径（与 --recipients 二选一；文件方式便于自动化与含引号的场景）")
    parser.add_argument("--activity", required=True, help="活动名称")
    parser.add_argument("--time", required=True, help="活动时间")
    parser.add_argument("--location", required=True, help="活动地点")
    parser.add_argument("--dry-run", action="store_true", help="模拟发送，不真实调用API")
    args = parser.parse_args()

    config, config_source = load_config(args.config)

    # 解析收件人（文件优先）
    try:
        if args.recipients_file:
            with open(args.recipients_file, "r", encoding="utf-8") as f:
                recipients_raw = json.load(f)
        elif args.recipients:
            recipients_raw = json.loads(args.recipients)
        else:
            raise ValueError("必须提供 --recipients 或 --recipients-file")
        if not isinstance(recipients_raw, list):
            raise ValueError("recipients 必须是数组")
    except Exception as e:  # noqa: BLE001
        print(json.dumps({"error": f"收件人解析失败: {e}"}, ensure_ascii=False))
        sys.exit(1)

    # 归一化 + 去重 + 无效记录
    normalized = []
    invalid = []
    duplicates = []
    seen = set()
    for r in recipients_raw:
        raw, name = resolve_recipient_phone(r)
        phone = normalize_phone(raw)
        if not phone:
            invalid.append({"input": raw, "name": name, "reason": "号码格式无效"})
            continue
        if phone in seen:
            duplicates.append({"input": raw, "normalized": phone, "name": name})
            continue
        seen.add(phone)
        normalized.append({"phone": phone, "name": name, "input": raw})

    if not normalized:
        print(json.dumps({
            "error": "没有有效的手机号码",
            "invalid": invalid,
            "duplicates": duplicates,
            "config_source": config_source,
        }, ensure_ascii=False, indent=2))
        sys.exit(1)

    # 逐人构建模板参数（修复：每位收件人使用自己的称呼）
    template_param_by_phone = {
        r["phone"]: {
            "name": r["name"],
            "activity": args.activity,
            "time": args.time,
            "location": args.location,
        }
        for r in normalized
    }

    if args.dry_run:
        results = send_sms_dry_run(normalized, template_param_by_phone, config)
    else:
        provider = config.get("provider", "aliyun")
        if provider != "aliyun":
            print(json.dumps({"error": f"不支持的服务商: {provider}"}, ensure_ascii=False))
            sys.exit(1)
        ak_id, ak_secret, cred_source = resolve_aliyun_credentials(config)
        if cred_source is None:
            print(json.dumps({
                "error": f"缺少短信凭据：请设置环境变量 {ENV_ACCESS_KEY_ID} / {ENV_ACCESS_KEY_SECRET}，"
                         f"或在 --config 文件 aliyun 节点填写",
                "config_source": config_source,
            }, ensure_ascii=False, indent=2))
            sys.exit(1)
        results = []
        for r in normalized:
            results.extend(send_aliyun_sms([r], template_param_by_phone[r["phone"]], config))

    success_count = sum(1 for r in results if r["success"])
    fail_count = len(results) - success_count

    output = {
        "total": len(results),
        "success": success_count,
        "fail": fail_count,
        "invalid": invalid,
        "duplicates": duplicates,
        "config_source": config_source,
        "results": results,
    }
    print(json.dumps(output, ensure_ascii=False, indent=2))

    # 退出码：发送失败 → 非 0；仅有无效/重复号码（已显式列出）不算失败
    sys.exit(0 if fail_count == 0 else 1)


if __name__ == "__main__":
    main()