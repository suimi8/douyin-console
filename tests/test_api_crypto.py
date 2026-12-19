# -*- coding: utf-8 -*-
import base64
import json
import secrets
import time
import unittest
from fastapi.testclient import TestClient
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import padding
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

import console.api as apimod
from console.api_crypto import get_crypto_manager


class TestApiCryptoE2E(unittest.TestCase):
    def setUp(self):
        self.client = TestClient(apimod.app)
        self.mgr = get_crypto_manager()
        # 获取公钥
        resp = self.client.get("/api/security/public_key")
        self.assertEqual(resp.status_code, 200)
        spki_bytes = base64.b64decode(resp.json()["spki"])
        self.pub_key = serialization.load_der_public_key(spki_bytes)

    def _encrypt_envelope(self, payload_dict: dict, ts: float = None):
        aes_key = secrets.token_bytes(32)
        enc_aes_key = self.pub_key.encrypt(
            aes_key,
            padding.OAEP(
                mgf=padding.MGF1(algorithm=hashes.SHA256()),
                algorithm=hashes.SHA256(),
                label=None,
            ),
        )
        iv = secrets.token_bytes(12)
        payload_bytes = json.dumps(payload_dict).encode("utf-8")
        ciphertext = AESGCM(aes_key).encrypt(iv, payload_bytes, None)

        envelope = {
            "_enc": True,
            "k": base64.b64encode(enc_aes_key).decode("ascii"),
            "iv": base64.b64encode(iv).decode("ascii"),
            "d": base64.b64encode(ciphertext).decode("ascii"),
            "t": ts if ts is not None else time.time(),
        }
        return envelope, aes_key

    def test_public_key_available_anonymously(self):
        resp = self.client.get("/api/security/public_key")
        self.assertEqual(resp.status_code, 200)
        self.assertTrue(resp.json().get("ok"))
        self.assertEqual(resp.json().get("algo"), "RSA-OAEP-256+AES-256-GCM")

    def test_encrypted_login_roundtrip(self):
        envelope, aes_key = self._encrypt_envelope({
            "username": "admin",
            "password": "admin123456"
        })
        resp = self.client.post("/api/auth/login", json=envelope)
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.headers.get("x-encrypted-response"), "1")
        data = resp.json()
        self.assertTrue(data.get("_enc"))

        # 客户端解密
        resp_iv = base64.b64decode(data["iv"])
        resp_cipher = base64.b64decode(data["d"])
        plain_bytes = AESGCM(aes_key).decrypt(resp_iv, resp_cipher, None)
        plain = json.loads(plain_bytes.decode("utf-8"))
        self.assertTrue(plain.get("ok"))
        self.assertEqual(plain.get("user", {}).get("username"), "admin")

    def test_replay_attack_rejected_if_timestamp_expired(self):
        # 150 秒前的请求
        old_time = time.time() - 150
        envelope, _ = self._encrypt_envelope({"username": "suimi", "password": "wrong"}, ts=old_time)
        resp = self.client.post("/api/auth/login", json=envelope)
        self.assertEqual(resp.status_code, 400)
        self.assertIn("防重放拦截", resp.json().get("detail", ""))

    def test_tampered_ciphertext_rejected(self):
        envelope, _ = self._encrypt_envelope({"username": "suimi", "password": "wrong"})
        # 篡改密文字节
        envelope["d"] = envelope["d"][:-4] + "AAAA"
        resp = self.client.post("/api/auth/login", json=envelope)
        self.assertEqual(resp.status_code, 400)
        self.assertIn("解密失败", resp.json().get("detail", ""))
