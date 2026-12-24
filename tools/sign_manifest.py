#!/usr/bin/env python3
"""MANIFEST.json 서명·검증 (RSA-3072 PKCS#1 v1.5 + SHA-256, RS256).

릴레이 자동업데이트와 bootstrap_relay.py는 이 서명이 맞을 때만
MANIFEST를 신뢰한다. 서명 대상 payload는 MANIFEST top-level에서
서명 계열 필드(signature/signature_b64/signed_payload_b64)를 뺀
전체를 sort_keys, separators=(",", ":"), ensure_ascii=False로
직렬화한 바이트다. signature_alg와 signing_key_fingerprint는
payload 안에 포함된다.

MANIFEST에는 하위호환으로 top-level 필드를 그대로 두고
signed_payload_b64, signature_b64, signature_alg="RS256",
signing_key_fingerprint를 추가한다. 검증자는 payload 안 값만
신뢰하고 top-level 값이 payload와 다르면 거부한다.

사용:
  python3 tools/sign_manifest.py            # docs/MANIFEST.json 서명
  python3 tools/sign_manifest.py --verify   # 검증만 (실패 시 exit 1)
  python3 tools/sign_manifest.py --key PATH --manifest PATH

개인키 기본 경로: ~/.config/nyangson/release-signing-key.pem (600).
키 값은 출력하지 않는다. 서명은 openssl dgst -sha256 -sign을 쓰고,
검증은 표준 라이브러리만으로 한다(pow + DigestInfo 대조).
"""
import argparse
import base64
import hashlib
import hmac
import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DEFAULT_MANIFEST = ROOT / "docs" / "MANIFEST.json"
DEFAULT_KEY = Path.home() / ".config" / "nyangson" / "release-signing-key.pem"

# 공개키 모듈러스는 공개값이라 상수로 고정한다(relay.py/bootstrap과 동일).
SIGNING_KEY_FINGERPRINT = \
    "25528c1463c93d5620cc378aa59ec54338780c44fd97060206018412a1dcdb1e"
SIGNING_PUBLIC_EXPONENT = 65537
SIGNING_PUBLIC_MODULUS = int(
    "d16096c69f208787d028c0786a35f7bf0fcb5a614f15b10fcc49f0eb3f095a15774a658bd5331eee5e4669ba95c18f9c4bd35e0372e18e8b4b1ee391ae0574461a248c8898a32198cff244844d0638b498f8616a6815fac6c29c2314b402c3b1463f2da718040499945a67de09e1e28cb1bf5d8c6da6adf01266feb0d9966f5fc70ba7d3446318c786e0cba8b46c1ebce5e683eaff710d40517baf66382ecf1c54a785182d743c8a4a3da2cdec7e9caf00659122a122899e87030bf32e114318a1563c9e9335cfa5b8634e82b243fe91c11712917c0e20fb16411ea0b1d64b4a6e9c170e54db0f7858ee2a32c6b6895f6c3e63c9863f7e6f3f33663c4f717ca3226c175bc29f387600f1c96dc7f66bd7cdff7fe078eeb3f94a17e2f6833ed2df51e579f89fd9fbb20b9ea630cd414fc41bec1d6a1527d6c30865acfab2a6e6ba0412303bd1ff4fc5154c8c7debb58111a7fdd85fe84e5d559aad09e3bd655abf7d744a936c014de5a316fd9f268a1b9ea31c8c50f82adf6d05de99cd42d4b883",
    16)
_SIGNATURE_FIELDS = ("signature", "signature_b64", "signed_payload_b64")
_SHA256_DIGEST_INFO_PREFIX = bytes.fromhex(
    "3031300d060960864801650304020105000420")


def manifest_payload_bytes(manifest):
    payload = {k: v for k, v in manifest.items()
               if k not in _SIGNATURE_FIELDS}
    return json.dumps(payload, sort_keys=True, separators=(",", ":"),
                      ensure_ascii=False).encode("utf-8")


def verify_manifest(manifest, modulus=None, exponent=None,
                    fingerprint=None):
    """서명이 맞으면 payload dict, 아니면 None.

    modulus/exponent/fingerprint 인자는 테스트에서 임시 키로 검증할
    때만 바꾼다. 기본값은 고정된 제작자 공개키다."""
    if not isinstance(manifest, dict):
        return None
    modulus = SIGNING_PUBLIC_MODULUS if modulus is None else modulus
    exponent = SIGNING_PUBLIC_EXPONENT if exponent is None else exponent
    fingerprint = (SIGNING_KEY_FINGERPRINT if fingerprint is None
                   else fingerprint)
    if manifest.get("signature_alg") != "RS256":
        return None
    if fingerprint and manifest.get("signing_key_fingerprint") != fingerprint:
        return None
    try:
        payload_bytes = base64.b64decode(
            manifest["signed_payload_b64"], validate=True)
        signature = base64.b64decode(manifest["signature_b64"],
                                     validate=True)
        payload = json.loads(payload_bytes.decode("utf-8"))
    except Exception:
        return None
    if not isinstance(payload, dict):
        return None
    if manifest_payload_bytes(manifest) != payload_bytes:
        return None
    if payload.get("signature_alg") != "RS256":
        return None
    if fingerprint and payload.get("signing_key_fingerprint") != fingerprint:
        return None
    key_len = (modulus.bit_length() + 7) // 8
    if len(signature) != key_len:
        return None
    sig_int = int.from_bytes(signature, "big")
    if sig_int >= modulus:
        return None
    encoded = pow(sig_int, exponent, modulus).to_bytes(key_len, "big")
    digest_info = (_SHA256_DIGEST_INFO_PREFIX
                   + hashlib.sha256(payload_bytes).digest())
    if len(encoded) < len(digest_info) + 11:
        return None
    padding_len = len(encoded) - len(digest_info) - 3
    expected = b"\x00\x01" + b"\xff" * padding_len + b"\x00" + digest_info
    if not hmac.compare_digest(encoded, expected):
        return None
    return payload


def key_fingerprint(key_path):
    """개인키에서 공개키 DER SHA256 지문을 구한다(키 값 출력 없음)."""
    proc = subprocess.run(
        ["openssl", "pkey", "-in", str(key_path), "-pubout",
         "-outform", "DER"], capture_output=True, timeout=30)
    if proc.returncode != 0 or not proc.stdout:
        raise RuntimeError("signing_key_unreadable")
    return hashlib.sha256(proc.stdout).hexdigest()


def sign_manifest(manifest, key_path):
    """manifest dict에 서명 필드를 채운 새 dict를 반환한다."""
    signed = {k: v for k, v in manifest.items()
              if k not in _SIGNATURE_FIELDS}
    signed["signature_alg"] = "RS256"
    signed["signing_key_fingerprint"] = key_fingerprint(key_path)
    payload_bytes = manifest_payload_bytes(signed)
    proc = subprocess.run(
        ["openssl", "dgst", "-sha256", "-sign", str(key_path)],
        input=payload_bytes, capture_output=True, timeout=30)
    if proc.returncode != 0 or not proc.stdout:
        raise RuntimeError("manifest_signing_failed")
    signed["signed_payload_b64"] = base64.b64encode(
        payload_bytes).decode("ascii")
    signed["signature_b64"] = base64.b64encode(proc.stdout).decode("ascii")
    return signed


def main(argv=None):
    ap = argparse.ArgumentParser(description="MANIFEST 서명·검증 (RS256)")
    ap.add_argument("--manifest", default=str(DEFAULT_MANIFEST))
    ap.add_argument("--key", default=str(DEFAULT_KEY))
    ap.add_argument("--verify", action="store_true",
                    help="서명하지 않고 검증만 한다")
    args = ap.parse_args(argv)
    manifest_path = Path(args.manifest).expanduser()
    try:
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        print(json.dumps({"ok": False, "error": type(exc).__name__}))
        return 1
    if args.verify:
        payload = verify_manifest(manifest)
        ok = payload is not None
        print(json.dumps({
            "ok": ok,
            "signing_key_fingerprint":
                manifest.get("signing_key_fingerprint"),
            "relay_version": (payload or {}).get("relay_version"),
        }, ensure_ascii=False))
        return 0 if ok else 1
    key_path = Path(args.key).expanduser()
    if not key_path.exists():
        print(json.dumps({"ok": False, "error": "signing_key_missing"}))
        return 1
    try:
        signed = sign_manifest(manifest, key_path)
    except (RuntimeError, subprocess.SubprocessError, OSError) as exc:
        print(json.dumps({"ok": False, "error": str(exc)}))
        return 1
    if verify_manifest(signed) is None:
        # 고정 공개키와 다른 키로 서명하면 릴레이가 거부한다. 쓰지 않는다.
        print(json.dumps({"ok": False,
                          "error": "signed_manifest_does_not_verify_"
                                   "against_pinned_key"}))
        return 1
    fd, tmp_name = tempfile.mkstemp(dir=str(manifest_path.parent),
                                    suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(signed, f, ensure_ascii=False, indent=2)
            f.write("\n")
        os.replace(tmp_name, manifest_path)
    except BaseException:
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        raise
    print(json.dumps({
        "ok": True, "manifest": str(manifest_path),
        "signing_key_fingerprint": signed["signing_key_fingerprint"],
        "relay_version": signed.get("relay_version"),
    }, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
