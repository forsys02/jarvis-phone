#!/usr/bin/env python3
"""scripts/catalog.json의 raw 링크·sha256이 실제 파일과 맞는지 검증."""
import hashlib, json, sys
from pathlib import Path
ROOT = Path(__file__).resolve().parent.parent
cat = json.loads((ROOT / "scripts/catalog.json").read_text(encoding="utf-8"))
bad = []
for s in cat["scripts"]:
    p = ROOT / s["path"]
    if not p.exists():
        bad.append(s["id"] + ": 파일 없음 " + s["path"]); continue
    h = hashlib.sha256(p.read_bytes()).hexdigest()
    if h != s["sha256"]:
        bad.append(s["id"] + ": sha256 불일치")
    if not s["raw_url"].endswith("/" + s["path"]):
        bad.append(s["id"] + ": raw 링크 경로 불일치")
print("스크립트 카탈로그 %d개 %s" % (len(cat["scripts"]), "OK" if not bad else "실패"))
for b in bad: print(" -", b)
sys.exit(1 if bad else 0)
