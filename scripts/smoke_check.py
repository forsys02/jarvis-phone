#!/usr/bin/env python3
"""냥손 스모크 체크 — 자주 쓰는 시나리오를 안전한 지점까지 자동 주행.

안정화 기간(새 액션 추가 동결) 회귀 감지용. 기존 expect 원큐
program을 재사용하고, 전부 안전한 취소 지점까지만 간다:
구매·결제·삭제·비밀번호 없음, 장바구니 담기 없음, 아파트너는
목록 화면 존재 확인만(예약 생성/취소/수정 없음).

사용:
  NYANGSON_TOKEN_FILE=~/.config/nyangson/<기기>-muse-token \
      python3 smoke_check.py [--only coupang,kurly] [--json]
릴레이 주소는 NYANGSON_RELAY_URL (기본 http://127.0.0.1:8787).
토큰 값은 파일에서만 읽고 출력하지 않는다. 개인 값 하드코딩 없음
(검색어는 일반 명사 기본값, 인자로 교체 가능).
종료 코드: 전부 통과 0, 하나라도 실패 1.
"""
import argparse, glob, json, os, sys, time, urllib.request, uuid

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import coupang, dcinside, korail, kurly, sbrowser, slrclub, youtube
from one_cue_core import open_expect, popup_branches, tap_expect


def program(app_id, name, steps):
    # 스모크는 답해줄 사람이 없는 자동 주행이라 checkpoint 대기가
    # 실패 1건당 120초를 먹고 릴레이 TTL(150초) 만료로 찍혔다
    # (2027-01-01 SLR 152.6초). 실패하면 바로 멈춰 값으로 보고한다.
    return {"format": "nyangson-program/1", "id": app_id, "name": name,
            "on_error": "stop", "steps": steps,
            "resume_auto": True}


def stop_on_error(prog):
    prog = dict(prog)
    prog["on_error"] = "stop"
    return prog


def apartner_list_steps():
    # 목록 존재 확인만. 예약 행을 누르지 않는다(취소 동선 진입 금지).
    return [
        open_expect("kr.co.azsmart.apartner", ["방문차량"],
                    branches=popup_branches("방문차량")),
        tap_expect("방문차량", ["방문예약내역", "방문차량 예약하기"],
                   step_id="goto_list",
                   when_package="kr.co.azsmart.apartner",
                   when_text=["방문차량"]),
    ]


def scenarios(query):
    """(id, 이름, 종류, payload) — 종류 program|action."""
    return [
        ("settings_status", "설정 상태 조회", "action",
         ("settings_status", {})),
        ("file_list", "허용 폴더 파일 목록", "action",
         ("file_list", {})),
        ("coupang", "쿠팡 검색(담기 없음)", "program",
         program("coupang", "쿠팡 검색 smoke",
                 coupang.build(query, practice=True))),
        ("kurly", "컬리 검색(담기 없음)", "program",
         stop_on_error(kurly.build_program(query, practice=True))),
        ("korail", "코레일 열차 조회", "program",
         program("korail", "코레일 조회 smoke",
                 korail.build(lookup=True))),
        ("youtube", "유튜브 검색", "program",
         program("youtube", "유튜브 검색 smoke",
                 youtube.build(query=query))),
        ("slrclub", "SLR 탭 이동", "program",
         program("slrclub", "SLR 탭 smoke",
                 slrclub.build(tab="방문기록"))),
        ("sbrowser", "삼성브라우저 열기", "program",
         program("sbrowser", "삼성브라우저 smoke", sbrowser.build())),
        ("dcinside", "디시 열기", "program",
         program("dcinside", "디시 smoke", dcinside.build())),
        ("apartner", "아파트너 목록 확인만", "program",
         program("apartner", "아파트너 목록 smoke",
                 apartner_list_steps())),
    ]


class Relay:
    def __init__(self, base, token):
        self.base, self.token = base.rstrip("/"), token

    def _req(self, method, path, body=None, timeout=15):
        req = urllib.request.Request(
            self.base + path,
            data=json.dumps(body).encode() if body is not None else None,
            method=method,
            headers={"Authorization": "Bearer " + self.token,
                     "Content-Type": "application/json"})
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return json.load(r)

    def run(self, action, payload, deadline_sec=150):
        body = {"action": action, "payload": payload,
                "idempotency_key": uuid.uuid4().hex,
                "ttl_seconds": deadline_sec}
        tid = self._req("POST", "/tasks", body)["id"]
        end = time.time() + deadline_sec
        while time.time() < end:
            d = self._req("GET", f"/tasks/{tid}?timeout=10")
            if d.get("status") in ("done", "completed", "failed",
                                   "expired"):
                return d
        raise TimeoutError(f"task timeout {tid}")


def load_token(path):
    if not path:
        cands = sorted(glob.glob(os.path.expanduser(
            "~/.config/nyangson/*-muse-token")))
        path = cands[0] if cands else None
    if not path:
        sys.exit("NYANGSON_TOKEN_FILE 필요")
    with open(os.path.expanduser(path), encoding="utf-8") as f:
        raw = f.read().strip()
    try:
        return json.loads(raw)["muse_token"]
    except Exception:
        return raw


def summarize(d, wall):
    r = d.get("result") or {}
    steps = r.get("steps") or []
    elapsed = sum(s.get("elapsed_ms", 0) for s in steps
                  if isinstance(s, dict))
    # 덤프 = snapshot/observation이 실려 온 단계 수. 정상 expect
    # 경로는 0, checkpoint로 빠지면 그만큼 늘어난다.
    dumps = sum(1 for s in steps if isinstance(s, dict)
                and (s.get("observation") or s.get("snapshot")))
    ok = d.get("status") in ("done", "completed") and r.get("ok", True)
    err = ""
    if not ok:
        err = str(r.get("error") or d.get("error")
                  or r.get("checkpoint") or d.get("status"))[:200]
    return {"ok": bool(ok), "wall_sec": round(wall, 1),
            "step_sec": round(elapsed / 1000, 1), "dumps": dumps,
            "error": err}


def preflight(relay, base):
    """작업 시작 전 권한 사전점검(2026-12-29 구름이 조언).

    접근성·배터리 예외는 릴레이 /status 온라인 기기 값, 다른 앱
    위에 표시·화면 켜짐은 settings_status 값으로 한 번에 본다.
    자동시작(MIUI op 10008)·백그라운드 팝업(op 10021)은 릴레이로
    못 읽어 unknown으로 보고만 한다(ADB appops로 확인). 빠진 게
    있으면 이름 목록을 돌려주고 호출자가 즉시 멈춘다. 설치·
    업데이트 뒤에도 같은 점검을 다시 돌린다(덮어쓰기 설치가
    overlay를 ignore로 되돌리는 것 실측)."""
    vals = {}
    try:
        headers = {}
        adm = os.path.expanduser("~/.config/nyangson/admin-token")
        if os.path.exists(adm):
            headers["Authorization"] = "Bearer " + open(
                adm, encoding="utf-8").read().strip()
        req = urllib.request.Request(base.rstrip("/") + "/status",
                                     headers=headers)
        st = json.load(urllib.request.urlopen(req, timeout=10))
        on = [d for d in st.get("devices", []) if d.get("online")]
        vals["online"] = len(on)
        if on:
            vals["accessibility"] = on[0].get("accessibility_enabled")
            vals["battery_exempt"] = on[0].get("battery_exempt")
            vals["apk_version"] = on[0].get("apk_version")
    except Exception as e:
        vals["status_error"] = repr(e)[:120]
    try:
        d = relay.run("settings_status", {}, deadline_sec=60)
        step = ((d.get("result") or {}).get("steps") or [{}])[0]
        vals["overlay_granted"] = step.get("overlay_granted")
        vals["screen_on"] = step.get("screen_on")
        # 파일 접근은 재설치로 SAF 허용이 날아갈 수 있어 값으로만
        # 보고한다(폴더 재허용은 사람 손 필요, 전체 스모크를 막지 않음).
        vals["file_feature_enabled"] = step.get("file_feature_enabled")
        vals["file_granted"] = step.get("file_granted")
        vals["file_write_granted"] = step.get("file_write_granted")
    except Exception as e:
        vals["settings_error"] = repr(e)[:120]
    vals["autostart"] = "unknown(ADB appops 10008/10021 확인)"
    print("PREFLIGHT " + json.dumps(vals, ensure_ascii=False))
    missing = []
    if not vals.get("online"):
        missing.append("online")
    for k in ("accessibility", "battery_exempt", "overlay_granted",
              "screen_on"):
        if vals.get(k) is not True:
            missing.append(k)
    return missing


def main():
    p = argparse.ArgumentParser(description="냥손 스모크 체크")
    p.add_argument("--query", default="물티슈", help="검색 시나리오 검색어")
    p.add_argument("--only", help="쉼표 구분 시나리오 id만 실행")
    p.add_argument("--json", action="store_true")
    p.add_argument("--relay-url",
                   default=os.environ.get("NYANGSON_RELAY_URL",
                                          "http://127.0.0.1:8787"))
    p.add_argument("--no-preflight", action="store_true",
                   help="권한 사전점검 생략(기본은 점검 후 빠지면 중단)")
    p.add_argument("--token-file",
                   default=os.environ.get("NYANGSON_TOKEN_FILE"))
    a = p.parse_args()
    relay = Relay(a.relay_url, load_token(a.token_file))
    if not a.no_preflight:
        missing = preflight(relay, a.relay_url)
        if missing:
            print("PREFLIGHT FAIL missing=" + ",".join(missing))
            return 2
    todo = scenarios(a.query)
    if a.only:
        keep = set(a.only.split(","))
        todo = [s for s in todo if s[0] in keep]
    rows = []
    for sid, name, kind, payload in todo:
        t = time.time()
        try:
            if kind == "program":
                d = relay.run("program_run",
                              {"program": payload, "observe": "none"})
            else:
                d = relay.run(payload[0], payload[1])
            row = summarize(d, time.time() - t)
        except Exception as e:  # 릴레이/네트워크 실패도 표에 남긴다
            row = {"ok": False, "wall_sec": round(time.time() - t, 1),
                   "step_sec": 0, "dumps": 0, "error": repr(e)[:200]}
        row.update(id=sid, name=name)
        rows.append(row)
        print(f"{'PASS' if row['ok'] else 'FAIL'} {sid} "
              f"{row['wall_sec']}s dumps={row['dumps']} {row['error']}",
              flush=True)
    passed = sum(r["ok"] for r in rows)
    print(f"\n| 시나리오 | 결과 | 벽시계 | 단계합 | 덤프 |")
    print("|---|---|---|---|---|")
    for r in rows:
        print(f"| {r['name']} | {'통과' if r['ok'] else '실패'} "
              f"| {r['wall_sec']}초 | {r['step_sec']}초 | {r['dumps']} |")
    print(f"\n{passed}/{len(rows)} 통과")
    if a.json:
        print(json.dumps(rows, ensure_ascii=False))
    return 0 if passed == len(rows) else 1


if __name__ == "__main__":
    sys.exit(main())
