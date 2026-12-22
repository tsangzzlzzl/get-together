#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""一路同行 - 联系方式加解密与脱敏工具模块（tests for crypto_utils）"""

import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "scripts"))

import crypto_utils
from crypto_utils import (
    ContactCryptoError,
    decrypt_contact,
    encrypt_contact,
    is_plaintext_phone,
    mask_contact,
)

# 测试用 Fernet key（仅测试数据，非生产密钥，base64 urlsafe 32 字节）
TEST_KEY = "9WtWKyAS_s8onjV-kS7JCG07-rsfrrwr0l2wrQtT6OA="
try:
    from cryptography.fernet import Fernet
    HAVE_FERNET = True
except ImportError:  # pragma: no cover
    HAVE_FERNET = False


class TestRoundTrip(unittest.TestCase):
    def test_phone_round_trip(self):
        os.environ["CONTACT_ENCRYPTION_KEY"] = TEST_KEY
        phone = "18888652356"
        token = encrypt_contact(phone)
        self.assertNotEqual(token, phone)
        self.assertNotIn(phone, token)
        self.assertEqual(decrypt_contact(token), phone)

    def test_email_round_trip(self):
        os.environ["CONTACT_ENCRYPTION_KEY"] = TEST_KEY
        email = "dangdang@email.com"
        token = encrypt_contact(email)
        self.assertNotIn(email, token)
        self.assertEqual(decrypt_contact(token), email)

    def test_empty_and_short_values(self):
        os.environ["CONTACT_ENCRYPTION_KEY"] = TEST_KEY
        for value in ["", "a", "12"]:
            token = encrypt_contact(value)
            self.assertEqual(decrypt_contact(token), value)

    def test_unicode_round_trip(self):
        os.environ["CONTACT_ENCRYPTION_KEY"] = TEST_KEY
        value = "昵称-叮当✨"
        self.assertEqual(decrypt_contact(encrypt_contact(value)), value)


class TestMaskContact(unittest.TestCase):
    def test_mask_phone(self):
        self.assertEqual(mask_contact("18888652356"), "188****2356")
        self.assertEqual(mask_contact("13700003331"), "137****3331")

    def test_mask_email(self):
        self.assertEqual(mask_contact("dangdang@email.com"), "d****@email.com")
        self.assertEqual(mask_contact("a@b.cn"), "a@b.cn")  # 单字符 local part 原样

    def test_mask_short_or_empty(self):
        self.assertEqual(mask_contact(""), "")
        self.assertEqual(mask_contact("ab"), "ab")
        self.assertEqual(mask_contact("abc"), "a****c")

    def test_mask_non_string(self):
        self.assertEqual(mask_contact(None), "")
        self.assertEqual(mask_contact(12345), "1****5")


class TestKeyHandling(unittest.TestCase):
    def test_missing_key_raises(self):
        os.environ.pop("CONTACT_ENCRYPTION_KEY", None)
        with self.assertRaises(ContactCryptoError):
            encrypt_contact("18888652356")
        with self.assertRaises(ContactCryptoError):
            decrypt_contact("anything")

    def test_blank_key_raises(self):
        os.environ["CONTACT_ENCRYPTION_KEY"] = "   "
        with self.assertRaises(ContactCryptoError):
            encrypt_contact("18888652356")

    def test_wrong_key_decrypt_raises(self):
        if not HAVE_FERNET:
            self.skipTest("cryptography 不可用（降级模式下错误 key 同样应报错）")
        os.environ["CONTACT_ENCRYPTION_KEY"] = TEST_KEY
        token = encrypt_contact("18888652356")
        other_key = Fernet.generate_key().decode("ascii")
        os.environ["CONTACT_ENCRYPTION_KEY"] = other_key
        with self.assertRaises(ContactCryptoError):
            decrypt_contact(token)

    def test_invalid_fernet_key_format_raises(self):
        if not HAVE_FERNET:
            self.skipTest("cryptography 不可用")
        os.environ["CONTACT_ENCRYPTION_KEY"] = "not-a-fernet-key!!"
        with self.assertRaises(ContactCryptoError):
            encrypt_contact("18888652356")

    def test_decrypt_garbage_raises(self):
        os.environ["CONTACT_ENCRYPTION_KEY"] = TEST_KEY
        with self.assertRaises(ContactCryptoError):
            decrypt_contact("")


class TestDegradedMode(unittest.TestCase):
    """模拟 cryptography 不可用时的降级路径（WEAK:: 前缀，仍可逆）。"""

    def test_weak_round_trip_when_no_cryptography(self):
        real = crypto_utils
        saved = (real.HAVE_CRYPTOGRAPHY, real.Fernet, real.InvalidToken)
        real.HAVE_CRYPTOGRAPHY = False
        real.Fernet = None
        real.InvalidToken = Exception
        try:
            os.environ["CONTACT_ENCRYPTION_KEY"] = TEST_KEY
            token = encrypt_contact("18888652356")
            self.assertTrue(token.startswith("WEAK::"))
            self.assertNotIn("18888652356", token)
            self.assertEqual(decrypt_contact(token), "18888652356")
        finally:
            real.HAVE_CRYPTOGRAPHY, real.Fernet, real.InvalidToken = saved

    def test_weak_wrong_key_raises(self):
        real = crypto_utils
        saved = (real.HAVE_CRYPTOGRAPHY, real.Fernet, real.InvalidToken)
        real.HAVE_CRYPTOGRAPHY = False
        real.Fernet = None
        real.InvalidToken = Exception
        try:
            os.environ["CONTACT_ENCRYPTION_KEY"] = TEST_KEY
            token = encrypt_contact("18888652356")
            os.environ["CONTACT_ENCRYPTION_KEY"] = (
                "0000000000000000000000000000000000000000000="
            )
            with self.assertRaises(ContactCryptoError):
                decrypt_contact(token)
        finally:
            real.HAVE_CRYPTOGRAPHY, real.Fernet, real.InvalidToken = saved


class TestIsPlaintextPhone(unittest.TestCase):
    def test_valid_phones(self):
        for phone in ["18888652356", "13700003331", "19912345678"]:
            self.assertTrue(is_plaintext_phone(phone))

    def test_invalid_phones(self):
        for value in ["12345678901", "1888865235", "1888865235a", "", None, "d@e.com"]:
            self.assertFalse(is_plaintext_phone(value))


if __name__ == "__main__":
    unittest.main()