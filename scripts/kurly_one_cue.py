#!/usr/bin/env python3
"""컬리 항목당 원큐: 검색·선택·담기를 폰 안에서 한 번에.

항목 1개 = 릴레이 왕복 1회(adb_one_cue). dump로 화면 구조를 읽고
좌표를 계산해 탭까지 폰 안에서 끝낸다. snapshot 눈 판단 0회,
체크포인트는 wait/tap/시트/배지 검증 지점만 센다(정상 경로 5개).
구매·결제·삭제 op는 릴레이·APK 양쪽에서 거부된다.

계산(실측 기준): dump 1회 약 2.5초, 정상 경로 dump 5~7회,
탭·입력 약 2초, 릴레이 왕복 약 3~7초 → 항목당 약 18~27초.
이전 방식(체크포인트 42·눈 판단 40·5개 약 8분=개당 약 96초) 대비
왕복은 개당 수십 회에서 1회로, 눈 판단은 0회로 줄어든다.
"""
import argparse, json, os, sys, time, urllib.request, uuid

PKG = "com.dbs.kurly.m2"

def build_ops(term):
    return [
        {"op": "open_app", "package": PKG},
        {"op": "sleep", "ms": 2500},
        # 검색 탭/검색창: 라벨이 있으면 dump 좌표, 없으면 상단 검색창 좌표
        {"op": "tap_xy", "x": 747, "y": 2192},
        {"op": "sleep", "ms": 1500},
        {"op": "tap_xy", "x": 630, "y": 182},
        {"op": "sleep", "ms": 800},
        {"op": "type_text", "text": term, "focus_x": 534, "focus_y": 182},
        {"op": "keyevent", "code": 66},
        {"op": "wait_text", "text": "담기", "exact": True, "timeout_ms": 20000},
        {"op": "cart_badge"},  # 담기 전 개수(검색 화면 배지)
        {"op": "tap_text", "text": "담기", "exact": True, "index": 0, "timeout_ms": 8000},
        {"op": "sleep", "ms": 1800},
        # 시트 마감: 옵션 확인/최소구매수량 알림(수량 + 구조 탐지)/담기
        # 완료까지 폰 안에서. 실패 시 screen_texts가 돌아와 snapshot 불필요.
        {"op": "sheet_finish", "timeout_ms": 60000},
        {"op": "keyevent", "code": 4},
        {"op": "sleep", "ms": 1500},
        {"op": "cart_badge"},  # 담기 후 개수
    ]

def main():
    p = argparse.ArgumentParser()
    p.add_argument("terms", nargs="+")
    p.add_argument("--relay-url", default=os.environ.get("RELAY_URL", "http://127.0.0.1:8787"))
    p.add_argument("--pair-file", default=os.path.expanduser("~/jarvis-phone-relay/pair.json"))
    p.add_argument("--dry-run", action="store_true")
    a = p.parse_args()
    token = json.load(open(a.pair_file))["muse_token"]
    for term in a.terms:
        ops = build_ops(term)
        if a.dry_run:
            print(term, json.dumps(ops, ensure_ascii=False)); continue
        body = {"action": "adb_one_cue", "payload": {"ops": ops},
                "idempotency_key": uuid.uuid4().hex, "ttl_seconds": 180}
        t = time.time()
        req = urllib.request.Request(a.relay_url.rstrip("/") + "/tasks",
            data=json.dumps(body).encode(), method="POST",
            headers={"Authorization": "Bearer " + token,
                     "Content-Type": "application/json"})
        tid = json.load(urllib.request.urlopen(req, timeout=15))["id"]
        while time.time() - t < 200:
            req = urllib.request.Request(
                f"{a.relay_url.rstrip('/')}/tasks/{tid}?timeout=10",
                headers={"Authorization": "Bearer " + token})
            d = json.load(urllib.request.urlopen(req, timeout=15))
            if d.get("status") in ("done", "completed", "failed", "expired"):
                r = (d.get("result") or {}).get("steps", [{}])[0]
                print(term, "ok=", r.get("ok"),
                      "phone_s=", round(r.get("total_elapsed_ms", 0) / 1000, 1),
                      "roundtrip_s=", round(time.time() - t, 1),
                      "dumps=", r.get("dumps"),
                      "checkpoints=", r.get("checkpoints"),
                      "snapshot=", r.get("snapshot_count"))
                for st in r.get("steps", []):
                    if "min_qty_branches" in st or "cart_badge" in st:
                        print(" ", json.dumps(st, ensure_ascii=False))
                if not r.get("ok"):
                    print(json.dumps(r.get("steps"), ensure_ascii=False))
                break

if __name__ == "__main__":
    main()
