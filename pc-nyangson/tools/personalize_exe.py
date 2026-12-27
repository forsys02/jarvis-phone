#!/usr/bin/env python3
"""냥손PC 개인화 exe 만들기.

공간에서 비밀번호를 정하면 이 규격으로 exe 끝에 오버레이를 심어 내려준다.
릴레이(relay.py pc_exe_personalized)도 같은 규격을 쓴다. 규격이 바뀌면
앱(src/main.rs read_overlay)·릴레이·이 도구를 함께 고친다.

오버레이: [JSON payload][u32 LE payload 길이][magic b"NYPC1\\0\\0\\0"]
payload: {v, salt, pw_hash, iterations, network_mode, allow_lan,
          issued_at, expires_at}
비밀번호 원문은 넣지 않는다. pw_hash는 솔트+반복 SHA-256이다.
네트워크 기본값은 tailscale(테일넷+루프백만). lan은 명시 선택일 때만.

사용:
  python3 personalize_exe.py --exe pc-nyangson.exe --out out.exe
  python3 personalize_exe.py --exe pc-nyangson.exe --network lan
비밀번호는 환경변수 PC_NYANGSON_INSTALL_PASSWORD 또는 대화 입력으로 받는다.
명령줄 인자로 받지 않는다(프로세스 목록·셸 기록에 남기 때문).
"""
import argparse
import getpass
import hashlib
import json
import os
import secrets
import struct
import sys
import time
from pathlib import Path

MAGIC = b"NYPC1\0\0\0"
ITERATIONS = 200_000
MIN_PASSWORD = 8


def password_digest(salt, password, iterations=ITERATIONS):
    digest = hashlib.sha256(("%s|%s" % (salt, password)).encode()).digest()
    for _ in range(1, iterations):
        digest = hashlib.sha256(digest).digest()
    return digest.hex()


def strip_overlay(data):
    if len(data) >= 12 and data[-8:] == MAGIC:
        (length,) = struct.unpack("<I", data[-12:-8])
        if 0 < length <= 8192 and len(data) >= 12 + length:
            return data[: len(data) - 12 - length]
    return data


def personalize_bytes(data, password, network_mode="tailscale",
                      ttl_seconds=3600, now=None):
    if len(password or "") < MIN_PASSWORD:
        raise ValueError("password_too_short")
    if network_mode not in ("tailscale", "lan"):
        raise ValueError("bad_network_mode")
    issued = int(now if now is not None else time.time())
    salt = secrets.token_hex(16)
    payload = {
        "v": 1,
        "salt": salt,
        "pw_hash": password_digest(salt, password),
        "iterations": ITERATIONS,
        "network_mode": network_mode,
        "allow_lan": network_mode == "lan",
        "issued_at": issued,
        "expires_at": issued + int(ttl_seconds),
    }
    raw = json.dumps(payload, separators=(",", ":")).encode()
    return strip_overlay(data) + raw + struct.pack("<I", len(raw)) + MAGIC, payload


def read_overlay(data):
    if len(data) < 12 or data[-8:] != MAGIC:
        return None
    (length,) = struct.unpack("<I", data[-12:-8])
    if not (0 < length <= 8192) or len(data) < 12 + length:
        return None
    return json.loads(data[len(data) - 12 - length: len(data) - 12])


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--exe", required=True)
    ap.add_argument("--out")
    ap.add_argument("--network", choices=("tailscale", "lan"),
                    default="tailscale",
                    help="기본 tailscale(테일넷 전용), lan은 LAN 허용")
    ap.add_argument("--ttl-hours", type=float, default=1.0)
    args = ap.parse_args()

    src = Path(args.exe)
    data = src.read_bytes()
    if not data.startswith(b"MZ"):
        print("MZ 헤더가 없는 파일이라 exe로 보지 않아요", file=sys.stderr)
        return 2
    password = os.environ.get("PC_NYANGSON_INSTALL_PASSWORD") or getpass.getpass(
        "설치 비밀번호 정하기 (8자 이상): ")
    try:
        out_bytes, payload = personalize_bytes(
            data, password, args.network, int(args.ttl_hours * 3600))
    except ValueError as exc:
        print("개인화 실패:", exc, file=sys.stderr)
        return 2
    out = Path(args.out) if args.out else src.with_name(
        src.stem + "-personalized" + src.suffix)
    out.write_bytes(out_bytes)
    print(json.dumps({
        "ok": True,
        "out": str(out),
        "bytes": len(out_bytes),
        "sha256": hashlib.sha256(out_bytes).hexdigest(),
        "network_mode": payload["network_mode"],
        "allow_lan": payload["allow_lan"],
        "expires_at": payload["expires_at"],
    }, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
