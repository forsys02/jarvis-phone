#!/usr/bin/env python3
"""MANIFEST 서명/검증, 위조 거부, sync 낡은 서명 제거 테스트.

실제 제작자 개인키는 쓰지 않는다. 임시 RSA-3072 키를 만들어
sign_manifest 함수와 relay/bootstrap 검증기(임시 모듈러스 주입)를
왕복 검증한다."""
import json
import re
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
sys.path.insert(0, str(Path(__file__).parent.parent / "relay"))
import bootstrap_relay
import relay as relay_mod
import sign_manifest
import sync_versions


def make_key(directory):
    key = Path(directory) / "key.pem"
    subprocess.run(
        ["openssl", "genpkey", "-algorithm", "RSA",
         "-pkeyopt", "rsa_keygen_bits:3072", "-out", str(key)],
        capture_output=True, check=True, timeout=60)
    text = subprocess.run(
        ["openssl", "pkey", "-in", str(key), "-pubout", "-text", "-noout"],
        capture_output=True, text=True, check=True, timeout=30).stdout
    modulus_hex = "".join(re.findall(r"^\s+([0-9a-f:]+)$", text, re.M))
    modulus_hex = modulus_hex.replace(":", "").lstrip("0") or "0"
    return key, int(modulus_hex, 16)


class SignManifestTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.key, cls.modulus = make_key(cls.tmp.name)
        cls.fingerprint = sign_manifest.key_fingerprint(cls.key)

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    def manifest(self):
        return {"name": "냥손 자비스", "relay_version": "0.10.31",
                "relay_sha256": "a" * 64, "bootstrap_sha256": "b" * 64,
                "supervisor_sha256": "c" * 64,
                "protocol_version": "1.0"}

    def verify_kwargs(self):
        return {"modulus": self.modulus, "fingerprint": self.fingerprint}

    def test_sign_and_verify_round_trip_all_verifiers(self):
        signed = sign_manifest.sign_manifest(self.manifest(), self.key)
        self.assertEqual(signed["signature_alg"], "RS256")
        self.assertEqual(signed["signing_key_fingerprint"],
                         self.fingerprint)
        for verify in (sign_manifest.verify_manifest,
                       relay_mod.verify_manifest_signature,
                       bootstrap_relay.verify_manifest_signature):
            payload = verify(signed, **self.verify_kwargs())
            self.assertIsNotNone(payload, verify)
            self.assertEqual(payload["relay_version"], "0.10.31")
            self.assertEqual(payload["bootstrap_sha256"], "b" * 64)
        # 고정 공개키로는 임시 키 서명을 거부한다.
        self.assertIsNone(sign_manifest.verify_manifest(signed))

    def test_tamper_and_unsigned_rejected(self):
        signed = sign_manifest.sign_manifest(self.manifest(), self.key)
        tampered = dict(signed, relay_version="9.9.9")
        self.assertIsNone(sign_manifest.verify_manifest(
            tampered, **self.verify_kwargs()))
        tampered_hash = dict(signed, relay_sha256="d" * 64)
        self.assertIsNone(relay_mod.verify_manifest_signature(
            tampered_hash, **self.verify_kwargs()))
        unsigned = self.manifest()
        self.assertIsNone(sign_manifest.verify_manifest(
            unsigned, **self.verify_kwargs()))
        stripped = {k: v for k, v in signed.items()
                    if k != "signature_b64"}
        self.assertIsNone(bootstrap_relay.verify_manifest_signature(
            stripped, **self.verify_kwargs()))

    def test_sync_strips_stale_signature_only(self):
        signed = sign_manifest.sign_manifest(self.manifest(), self.key)
        fresh = dict(signed)
        self.assertFalse(sync_versions.strip_stale_signature(fresh))
        self.assertIn("signature_b64", fresh)
        changed = dict(signed, relay_version="0.10.32")
        self.assertTrue(sync_versions.strip_stale_signature(changed))
        for field in sync_versions.SIGNATURE_FIELDS:
            self.assertNotIn(field, changed)
        self.assertEqual(changed["relay_version"], "0.10.32")

    def test_cli_verify_unsigned_and_wrong_key_refuses_write(self):
        manifest_path = Path(self.tmp.name) / "MANIFEST.json"
        manifest_path.write_text(json.dumps(self.manifest()),
                                 encoding="utf-8")
        rc = sign_manifest.main(
            ["--manifest", str(manifest_path), "--verify"])
        self.assertEqual(rc, 1)
        # 고정 공개키와 다른 키로 서명하면 쓰지 않고 실패한다.
        rc = sign_manifest.main(
            ["--manifest", str(manifest_path), "--key", str(self.key)])
        self.assertEqual(rc, 1)
        after = json.loads(manifest_path.read_text(encoding="utf-8"))
        self.assertNotIn("signature_b64", after)


if __name__ == "__main__":
    unittest.main(verbosity=2)
