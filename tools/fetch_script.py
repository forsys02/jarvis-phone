#!/usr/bin/env python3
"""카탈로그에서 스크립트를 raw 링크로 받아 sha256 검증 후 저장.

사용: python3 tools/fetch_script.py <id> [--out 경로] [--catalog 로컬catalog.json]
      python3 tools/fetch_script.py --list
기본 카탈로그는 GitHub raw의 catalog.json이라, 척척이처럼 PC가 없어도
링크 하나로 최신 스크립트를 받아 쓸 수 있다.
"""
import argparse
import hashlib
import json
import sys
import urllib.request
from pathlib import Path

CATALOG_URL = "https://raw.githubusercontent.com/forsys02/jarvis-phone/main/scripts/catalog.json"


def fetch_bytes(url):
    req = urllib.request.Request(url, headers={"User-Agent": "nyangson-fetch-script"})
    with urllib.request.urlopen(req, timeout=30) as r:
        return r.read()


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("script_id", nargs="?")
    ap.add_argument("--list", action="store_true")
    ap.add_argument("--out")
    ap.add_argument("--catalog", help="로컬 catalog.json 경로 (기본: GitHub raw)")
    args = ap.parse_args()

    raw = Path(args.catalog).read_bytes() if args.catalog else fetch_bytes(CATALOG_URL)
    catalog = json.loads(raw.decode("utf-8"))
    if args.list or not args.script_id:
        for s in catalog["scripts"]:
            print(f"{s['id']}\t{s['name']}\t{s['raw_url']}")
        return 0
    match = [s for s in catalog["scripts"] if s["id"] == args.script_id]
    if not match:
        print("카탈로그에 없음:", args.script_id)
        return 1
    s = match[0]
    data = fetch_bytes(s["raw_url"])
    digest = hashlib.sha256(data).hexdigest()
    if digest != s["sha256"]:
        print(f"sha256 불일치 — 받지 않음 (기대 {s['sha256'][:16]}…, 실제 {digest[:16]}…)")
        return 1
    out = Path(args.out) if args.out else Path.cwd() / Path(s["path"]).name
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_bytes(data)
    print(f"{s['id']} → {out} (sha256 OK, {len(data)} bytes)")
    print("사용법:", s["usage"])
    print("안전:", s["safety"])
    return 0


if __name__ == "__main__":
    sys.exit(main())
