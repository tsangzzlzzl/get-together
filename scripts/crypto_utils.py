#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
一路同行 - 联系方式加解密与脱敏工具模块

设计（Issue #3）：
- 存储：activities.json 中联系人字段拆为 contact_masked（脱敏展示）+ contact_encrypted（密文）
- 加密：优先使用 cryptography 库的 Fernet（AES128-CBC + HMAC-SHA256 认证加密，可逆）
- 降级：cryptography 不可用时退化为 base64(XOR(sha256(key), plaintext))，
  密文带 WEAK:: 前缀并打印 stderr 警告（不静默降级）；生产环境请安装 cryptography：
      pip install cryptography
- 密钥：环境变量 CONTACT_ENCRYPTION_KEY（Fernet key，base64 urlsafe 32 字节）
  生成方式：python -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"
"""

import base64
import hashlib
import os
import re
import sys

__all__ = [
    "ContactCryptoError",
    "HAVE_CRYPTOGRAPHY",
    "get_fernet",
    "encrypt_contact",
    "decrypt_contact",
    "mask_contact",
    "is_plaintext_phone",
    "PHONE_PATTERN",
]

PHONE_PATTERN = re.compile(r"^1[3-9]\d{9}$")

ENV_KEY_NAME = "CONTACT_ENCRYPTION_KEY"
_WEAK_PREFIX = "WEAK::"

try:
    from cryptography.fernet import Fernet, InvalidToken
    HAVE_CRYPTOGRAPHY = True
except ImportError:  # pragma: no cover - 环境相关
    Fernet = None
    InvalidToken = Exception
    HAVE_CRYPTOGRAPHY = False


class ContactCryptoError(Exception):
    """联系方式加解密错误（密钥缺失/格式错误/解密失败）"""


def _warn(msg):
    print(f"[crypto_utils][WARN] {msg}", file=sys.stderr)


def _get_key_material():
    """读取环境变量中的原始密钥字符串，缺失时抛错。"""
    key = os.environ.get(ENV_KEY_NAME, "").strip()
    if not key:
        raise ContactCryptoError(
            f"环境变量 {ENV_KEY_NAME} 未设置。"
            f"请先生成密钥：python -c \"from cryptography.fernet import Fernet; "
            f"print(Fernet.generate_key().decode())\"，再通过环境变量注入。"
        )
    return key


def get_fernet():
    """根据 CONTACT_ENCRYPTION_KEY 返回 Fernet 实例；库不可用时返回 None（降级模式）。"""
    key = _get_key_material()
    if not HAVE_CRYPTOGRAPHY:
        _warn("cryptography 库不可用，降级为 XOR+base64 弱加密（密文带 WEAK:: 前缀）。"
              "生产环境请安装：pip install cryptography")
        return None
    try:
        return Fernet(key.encode("utf-8"))
    except (ValueError, TypeError) as exc:
        raise ContactCryptoError(
            f"{ENV_KEY_NAME} 不是合法的 Fernet key（需 base64 urlsafe 32 字节）：{exc}"
        ) from exc


def _weak_encrypt(plaintext: str, key: str) -> str:
    digest = hashlib.sha256(key.encode("utf-8")).digest()
    data = plaintext.encode("utf-8")
    keystream = (digest * (len(data) // len(digest) + 1))[: len(data)]
    cipher = bytes(a ^ b for a, b in zip(data, keystream))
    return _WEAK_PREFIX + base64.b64encode(cipher).decode("ascii")


def _weak_decrypt(token: str, key: str) -> str:
    digest = hashlib.sha256(key.encode("utf-8")).digest()
    cipher = base64.b64decode(token[len(_WEAK_PREFIX):].encode("ascii"))
    keystream = (digest * (len(cipher) // len(digest) + 1))[: len(cipher)]
    data = bytes(a ^ b for a, b in zip(cipher, keystream))
    return data.decode("utf-8")


def encrypt_contact(value):
    """加密联系方式的字符串形式，返回可存储的密文字符串。"""
    if not isinstance(value, str):
        value = "" if value is None else str(value)
    fernet = get_fernet()
    if fernet is None:
        return _weak_encrypt(value, _get_key_material())
    return fernet.encrypt(value.encode("utf-8")).decode("ascii")


def decrypt_contact(token):
    """解密 contact_encrypted 字段，还原原始联系方式字符串。

    Fernet token 自带认证：密钥不符/密文损坏会抛 InvalidToken，统一转为
    ContactCryptoError（绝不静默返回原文或空值）。
    """
    if not isinstance(token, str) or not token:
        raise ContactCryptoError("待解密的密文为空")
    if token.startswith(_WEAK_PREFIX):
        try:
            return _weak_decrypt(token, _get_key_material())
        except (ValueError, TypeError) as exc:
            raise ContactCryptoError(f"降级密文解密失败（密钥不符或密文损坏）：{exc}") from exc
    if not HAVE_CRYPTOGRAPHY:
        raise ContactCryptoError(
            "密文为 Fernet 格式但 cryptography 库不可用，请安装：pip install cryptography"
        )
    try:
        fernet = get_fernet()
        return fernet.decrypt(token.encode("ascii")).decode("utf-8")
    except InvalidToken as exc:
        raise ContactCryptoError("解密失败：CONTACT_ENCRYPTION_KEY 与加密时不一致，或密文已损坏") from exc


def mask_contact(value):
    """脱敏展示：手机号保留前3后4；邮箱保留首字符与域名；其余保留首尾各1字符。

    None → 空串；长度不足以脱敏的短值原样返回（无敏感片段可遮）。
    """
    if value is None:
        return ""
    if not isinstance(value, str):
        value = str(value)
    if not value:
        return value
    if PHONE_PATTERN.match(value):
        return f"{value[:3]}****{value[-4:]}"
    if "@" in value:
        local, _, domain = value.partition("@")
        if len(local) <= 1:
            masked_local = local
        else:
            masked_local = local[0] + "****"
        return f"{masked_local}@{domain}"
    if len(value) <= 2:
        return value
    return f"{value[0]}****{value[-1]}"


def is_plaintext_phone(value):
    """判定是否为明文中国大陆手机号（1[3-9] 开头 11 位）。"""
    return isinstance(value, str) and bool(PHONE_PATTERN.match(value))


if __name__ == "__main__":  # pragma: no cover - 手工验证入口
    import argparse

    parser = argparse.ArgumentParser(description="联系方式加解密/脱敏工具")
    parser.add_argument("action", choices=["mask", "encrypt", "decrypt", "keygen"])
    parser.add_argument("value", nargs="?", help="待处理的值（keygen 时不需要）")
    args = parser.parse_args()
    if args.action == "keygen":
        if HAVE_CRYPTOGRAPHY:
            print(Fernet.generate_key().decode("ascii"))
        else:
            print("cryptography 库不可用，无法生成 Fernet key", file=sys.stderr)
            sys.exit(1)
    elif args.action == "mask":
        print(mask_contact(args.value))
    elif args.action == "encrypt":
        print(encrypt_contact(args.value))
    else:
        print(decrypt_contact(args.value))