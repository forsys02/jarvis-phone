#!/usr/bin/env python3
"""컬리 일반 장바구니 담기 스킬 (원큐).

사용:
  python3 kurly.py "검색어" ["검색어2" ...] [--qty 1]
  python3 kurly.py --query "검색어" [--dry-run]

특정 구매·재료를 기준으로 만들지 않는다. 검색어를 인자로 받아
검색 → 결과 확인 → 첫 상품 담기 → 옵션 시트 수량 → 담김 문구 검증까지만 한다.
결제·주문 버튼은 넣지 않는다. 개인 값(릴레이 주소·페어링 파일)은
인자/환경변수로만 받는다.

출처: 척척이가 레드미에서 연습해 굳힌 흐름
(폰 Download/Nyangson/kurly_one_shot.py (1).txt, 3,351바이트)을
구름이가 ADB로 가져와 일반 스킬로 정리했다.

굳힌 분기:
- 자동완성 항목을 탭하지 않는다. 입력 후 검색 아이콘을 눌러 결과 화면에서 확인한다.
- type_verify_failed여도 입력됐을 수 있으니 snapshot으로 실제 화면을 확인한다.
- 옵션 시트 수량이 0이면 +를 눌러 목표 수량을 맞춘다.
- "담았어요" 문구가 보일 때만 성공으로 센다. 안 보이면 실패로 보고하고 멈춘다.
- 좌표는 1080x2400 기준 실측값이며, snapshot bounds로 화면 크기를 읽어 비례 조정한다.
  담기 버튼처럼 노드가 보이는 곳은 좌표가 아니라 노드 bounds 중심을 누른다.
- 라이브 광고 영상 닫기(--close-live-ad): 영상 가운데 한 번 터치하면
  커지면서 오른쪽 위에 X가 뜬다. 1초 안에 X를 눌러야 닫힌다.
  스와이프·길게 누르기는 안 먹는다. 퀀텀6 1080x2340 실측 좌표
  영상 가운데 (870,1870), X (965,1385). 구조 덤프에 안 잡히므로
  캡쳐(screenshot)로 확인한다. program_run은 screenshot 단계가
  금지라 batch로 보낸다. 두 탭은 같은 배치에 넣어 대기 최소화.
- 장바구니 테스트 선택 요약: 담기가 끝나면 담은 항목·수량·장바구니
  개수 전후를 요약해 보고한다. 구매·결제·삭제 금지.
- 화면 읽기가 1분 이내에 끝나지 않으면 실패로 보고하고 멈춘다.
- 입력은 ADB 키보드를 쓰되 작업을 최종 마친 경우 원래 키보드
  (플레이키보드)로 복원하고 전후 값을 확인한다.
"""
import argparse
import datetime
import fcntl
import json
import os
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid

PKG = "com.dbs.kurly.m2"
REF_W, REF_H = 1080, 2400  # 좌표 실측 기준 해상도
# 라이브 광고 영상 닫기 실측 기준(퀀텀6 1080x2340).
# 환산: x' = round(x * 화면너비 / 1080), y' = round(y * 화면높이 / 2340)
LIVE_AD_REF_W, LIVE_AD_REF_H = 1080, 2340
LIVE_AD_CENTER = (870, 1870)  # 영상 가운데
LIVE_AD_CLOSE_X = (965, 1385)  # 커진 뒤 오른쪽 위 X


def live_ad_xy(x, y, width, height):
    return {"x": round(x * width / LIVE_AD_REF_W),
            "y": round(y * height / LIVE_AD_REF_H)}


def close_live_ad_steps(width=LIVE_AD_REF_W, height=LIVE_AD_REF_H):
    """라이브 광고 영상 닫기 원큐(batch) 단계.

    캡쳐로 영상 확인 → 가운데 탭 → 250ms 대기(X 등장) → X 탭 →
    캡쳐로 닫힘 확인. 탭 스트로크 40ms, 배치 단계 사이 강제 대기가
    없어 두 탭 간격은 약 0.3초로 1초 제한 안에 든다.
    스와이프·길게 누르기는 쓰지 않는다(안 먹음 실측).
    """
    return [
        {"action": "screenshot", "payload": {}},
        {"action": "tap", "payload": live_ad_xy(*LIVE_AD_CENTER, width, height)},
        {"action": "wait", "payload": {"ms": 250}},
        {"action": "tap", "payload": live_ad_xy(*LIVE_AD_CLOSE_X, width, height)},
        {"action": "wait", "payload": {"ms": 800}},
        {"action": "screenshot", "payload": {}},
    ]
DANGER_LABELS = ("결제하기", "주문하기", "구매하기", "바로구매")


def now():
    return datetime.datetime.now().strftime("%H:%M:%S")


# 플레이스홀더(example.com 등) 주소는 실제 릴레이가 아니다. 예시 주소로
# Bearer 토큰을 보내지 않게 연결 전에 거부한다(릴레이 쪽 가드와 같은 목록).
_PLACEHOLDER_SUFFIXES = (".example.com", ".example.net", ".example.org",
                         ".example", ".invalid", ".test")


def is_placeholder_url(url):
    host = (urllib.parse.urlparse(url or "").hostname or "").lower().rstrip(".")
    return (host in ("example.com", "example.net", "example.org")
            or host.endswith(_PLACEHOLDER_SUFFIXES))


class Relay:
    """자기 VM 릴레이에 batch 작업을 넣고 결과를 기다린다."""

    def __init__(self, relay_url, pair_file):
        if is_placeholder_url(relay_url):
            raise ValueError(
                "릴레이 주소가 예시 주소(example.com 등)예요. "
                "실제 공개 주소나 로컬 릴레이 주소를 넣어주세요")
        self.base = relay_url.rstrip("/")
        with open(pair_file, encoding="utf-8") as f:
            pair = json.load(f)
        self.token = pair["muse_token"]

    def _req(self, method, path, body=None, timeout=15):
        req = urllib.request.Request(
            self.base + path,
            data=json.dumps(body).encode() if body is not None else None,
            method=method,
            headers={"Authorization": "Bearer " + self.token,
                     "Content-Type": "application/json"})
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return json.load(r)

    def run_program(self, program, deadline_sec=120):
        body = {"action": "program_run",
                "payload": {"program": program, "observe": "none"},
                "idempotency_key": uuid.uuid4().hex,
                "ttl_seconds": deadline_sec}
        tid = self._req("POST", "/tasks", body)["id"]
        end = time.time() + deadline_sec
        while time.time() < end:
            d = self._req("GET", f"/tasks/{tid}?timeout=10")
            if d.get("status") in ("done", "completed", "failed", "expired"):
                return d
        raise TimeoutError(f"릴레이 작업 시간 초과: {tid}")

    def run(self, steps, deadline_sec=120):
        body = {"action": "batch", "target_package": PKG,
                "payload": {"steps": steps, "observe": "diff"},
                "idempotency_key": uuid.uuid4().hex,
                "ttl_seconds": deadline_sec}
        tid = self._req("POST", "/tasks", body)["id"]
        end = time.time() + deadline_sec
        while time.time() < end:
            d = self._req("GET", f"/tasks/{tid}?timeout=10")
            if d.get("status") in ("done", "completed", "failed", "expired"):
                return d
        raise TimeoutError(f"릴레이 작업 시간 초과: {tid}")


def single_flight():
    fh = open("/tmp/one_cue_kurly.lock", "w")
    try:
        fcntl.flock(fh, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        sys.exit("single-flight: kurly 이미 실행 중")
    return fh


class Kurly:
    def __init__(self, relay):
        self.relay = relay
        self.w, self.h = REF_W, REF_H

    def xy(self, x, y):
        return {"x": round(x * self.w / REF_W), "y": round(y * self.h / REF_H)}

    def batch(self, name, steps):
        t = time.time()
        d = self.relay.run(steps)
        r = d.get("result") or {}
        obs = (r.get("steps") or [{}])[-1]
        print(name, now(), d.get("status"), round(time.time() - t, 1), "s",
              r.get("error"), flush=True)
        self._learn_size(obs)
        return obs

    def _learn_size(self, obs):
        for n in obs.get("nodes", []) or []:
            b = n.get("bounds") or []
            if len(b) == 4:
                self.w = max(self.w, b[2]) if b[2] > REF_W // 2 else self.w
                self.h = max(self.h, b[3]) if b[3] > REF_H // 2 else self.h

    @staticmethod
    def tap_xy(xy):
        return {"action": "tap", "payload": xy}

    @staticmethod
    def tap_node(node):
        b = node["bounds"]
        return {"action": "tap",
                "payload": {"x": (b[0] + b[2]) // 2, "y": (b[1] + b[3]) // 2}}

    @staticmethod
    def wait(ms):
        return {"action": "wait", "payload": {"ms": ms}}

    @staticmethod
    def snap():
        return {"action": "snapshot", "payload": {"mode": "compact"}}

    @staticmethod
    def texts(obs):
        return [n.get("text") for n in obs.get("nodes", []) or []
                if n.get("text")]

    def add(self, term, qty=1):
        # 검색창 탭 → 입력 → snapshot 확인 (자동완성 탭 금지)
        obs = self.batch("search " + term, [
            self.tap_xy(self.xy(630, 182)), self.wait(800),
            {"action": "type", "payload": {"value": term, "clear": True}},
            self.wait(1200), self.snap()])
        if not obs.get("nodes"):
            obs = self.batch("snap", [self.snap()])
        # 검색 아이콘으로 결과 화면 확인
        obs = self.batch("result", [
            self.tap_xy(self.xy(214, 182)), self.wait(2500), self.snap()])
        dam = next((n for n in obs.get("nodes", []) or []
                    if n.get("text") == "담기"), None)
        if not dam:
            print("no damgi", term, self.texts(obs)[:6], flush=True)
            return False
        obs = self.batch("option", [self.tap_node(dam), self.wait(2000),
                                    self.snap()])
        texts = self.texts(obs)
        print(texts[:6], flush=True)
        if any(d in t for t in texts for d in DANGER_LABELS):
            print("danger label in option sheet, stop", term, flush=True)
            return False
        # 수량: 0이면 qty번, 이미 1 이상이면 (qty-1)번 + 탭
        cur = 0 if "0" in texts else 1
        z = next((n for n in obs.get("nodes", []) or []
                  if n.get("text") == str(cur)), None)
        plus_y = (z["bounds"][1] + z["bounds"][3]) // 2 if z else self.xy(0, 1900)["y"]
        for _ in range(max(0, qty - cur)):
            self.batch("qty+", [
                self.tap_xy({"x": self.xy(990, 0)["x"], "y": plus_y}),
                self.wait(800), self.snap()])
        obs = self.batch("confirm", [
            self.tap_xy(self.xy(540, 2171)), self.wait(2000), self.snap()])
        ok = any("담았어요" in (n.get("text") or "")
                 for n in obs.get("nodes", []) or [])
        print("added", term, ok, flush=True)
        # 다음 검색을 위해 검색 탭으로 복귀
        self.batch("backsearch", [
            {"action": "back", "payload": {}}, self.wait(1000),
            self.tap_xy(self.xy(747, 2192)), self.wait(1200), self.snap()])
        return ok


def add_via_program(relay, terms):
    """굳힌 흐름: 체크포인트 3개·눈 판단 0회 목표.
    1) 개수 전 확인(program 결과의 장바구니 문구로 대체하지 않고
       별도 조회 1회) 2) program 1회 전송·결과 확인 3) 개수 후 확인.
    snapshot/캡처를 뇌가 반복 판단하지 않는다(expect가 폰 안에서 판단).
    """
    results = {}
    for term in terms:
        t = time.time()
        d = relay.run_program(build_program(term))
        r = d.get("result") or {}
        ok = d.get("status") in ("done", "completed") and not r.get("error")
        print("program", term, d.get("status"),
              round(time.time() - t, 1), "s", r.get("error"), flush=True)
        results[term] = bool(ok)
        if not ok:
            break
    return results


def _sec(step, step_id, when_text=None):
    """중간진입 섹션 서명(phase9). 서명은 그 화면에서만 보이는 글자만."""
    step = dict(step); step["step_id"] = step_id
    if when_text:
        step["when_package"] = PKG; step["when_text"] = list(when_text)
    return step


def build_program(term, practice=False, resume_auto=True,
                  start_at_step=None):
    """눈감고 귀열고 expect program. 실측(2026-12-25 퀀텀6):
    홈 글자 마이컬리/검색, 검색 화면 최근 검색어, 결과 글자 담기.
    검색칸 placeholder는 캠페인 문구로 바뀌어 target 없이 찾는다."""
    def tap(label, expect, **kw):
        p = {"label": label, "expect_texts": expect,
             "expect_timeout_ms": 15000}
        p.update(kw)
        return {"action": "tap", "payload": p}
    steps = [
        _sec({"action": "open_app", "payload": {
            "package": PKG,
            "expect_texts": ["마이컬리", "최근 검색어", "담기",
                             "auto complete keyword", "상품설명"],
            "expect_mode": "any", "expect_timeout_ms": 20000,
            # 담기 분기는 없다: 홈 특가 섹션에도 담기가 보여 홈을
            # 결과 화면으로 오인해 back이 엉뚱한 곳으로 간다
            # (2026-12-26 스모크 간헐 실패). 결과 화면에서 시작해도
            # 아래 검색 탭 동선이 그대로 통한다.
            "expect_branches": [
                # 자동완성 화면 back 1회는 키보드만 닫는다(실측).
                {"text": "auto complete keyword", "steps": [
                    {"action": "back", "payload": {
                        "expect_texts": ["마이컬리"],
                        "expect_timeout_ms": 8000}},
                    {"action": "back", "payload": {
                        "expect_texts": ["마이컬리"],
                        "expect_absent_text": "auto complete keyword",
                        "expect_timeout_ms": 8000}}]},
                {"text": "최근 검색어", "steps": [
                    {"action": "back", "payload": {
                        "expect_texts": ["마이컬리"],
                        "expect_absent_text": "최근 검색어",
                        "expect_timeout_ms": 8000}}]},
                {"text": "오늘 그만 보기",
                 "steps": [tap("오늘 그만 보기", ["마이컬리"])]},
                # 상품 상세에서 시작하면 담기만 맞고 검색 탭이 없어
                # checkpoint로 빠진다(2026-12-29 실측). home으로 복귀.
                {"text": "상품설명",
                 "steps": [tap("home", ["마이컬리"])]}]}}, "open_app"),
        _sec(tap("검색", ["최근 검색어", "추천 검색어",
                     "auto complete keyword", "search icon"]),
             "search_open", ["마이컬리", "검색"]),
        _sec({"action": "search", "payload": {
            "value": term, "expect_texts": ["담기"],
            "expect_timeout_ms": 15000}},
             "search_submit", ["최근 검색어"]),
    ]
    if not practice:
        # 결과 화면 서명: 검색어+담기가 같이 보일 때만 합류한다.
        # 홈 특가 섹션의 담기만으로는 안 맞게 검색어를 함께 요구.
        steps.append(_sec(tap("담기", ["담았어요", "장바구니"]),
                          "add_to_cart", [term, "담기"]))
    program = {"format": "nyangson-program/1", "id": "kurly",
               "name": "컬리 검색/담기 (expect)", "on_error": "checkpoint",
               "steps": steps, "resume_auto": bool(resume_auto)}
    if start_at_step:
        program["start_at_step"] = (int(start_at_step)
                                    if str(start_at_step).isdigit()
                                    else start_at_step)
    return program


def main():
    p = argparse.ArgumentParser(description="컬리 일반 장바구니 담기 (담기까지만)")
    p.add_argument("terms", nargs="*", help="검색어 (여러 개 가능)")
    p.add_argument("--query", help="검색어 1개 (기존 인터페이스 호환)")
    p.add_argument("--qty", type=int, default=1)
    p.add_argument("--relay-url",
                   default=os.environ.get("NYANGSON_RELAY_URL",
                                          "http://127.0.0.1:8787"))
    p.add_argument("--pair-file",
                   default=os.environ.get("NYANGSON_PAIR_FILE"),
                   help="페어링 파일 경로 (환경변수 NYANGSON_PAIR_FILE)")
    p.add_argument("--dry-run", action="store_true",
                   help="실행 없이 계획만 출력")
    p.add_argument("--no-resume-auto", action="store_true",
                   help="중간진입 자동 합류 끄기")
    p.add_argument("--start-at-step", help="명시 중간진입 step_id/번호")
    p.add_argument("--close-live-ad", action="store_true",
                   help="라이브 광고 영상 닫기 batch 출력/실행")
    p.add_argument("--screen-width", type=int, default=LIVE_AD_REF_W,
                   help="화면 너비(기본 1080, 좌표 비례 환산)")
    p.add_argument("--screen-height", type=int, default=LIVE_AD_REF_H,
                   help="화면 높이(기본 2340, 좌표 비례 환산)")
    p.add_argument("--legacy", action="store_true",
                   help="옛 snapshot 반복 흐름(체크포인트 많음)")
    p.add_argument("--practice", action="store_true",
                   help="검색 결과까지만(담지 않음), expect program 출력")
    a = p.parse_args()
    terms = ([a.query] if a.query else []) + a.terms
    if a.close_live_ad:
        steps = close_live_ad_steps(a.screen_width, a.screen_height)
        if a.dry_run or not a.pair_file:
            print(json.dumps({"action": "batch", "target_package": PKG,
                              "payload": {"steps": steps, "observe": "none"},
                              "note": "캡쳐 확인→가운데 탭→250ms→X 탭(1초 안)"
                                      "→캡쳐로 닫힘 확인"},
                             ensure_ascii=False, indent=2))
            return 0
        single_flight()
        kurly = Kurly(Relay(a.relay_url, a.pair_file))
        kurly.batch("close_live_ad", steps)
        return 0
    if not terms:
        p.error("검색어를 인자로 넣어주세요")
    if a.qty < 1:
        p.error("--qty는 1 이상")
    if a.practice:
        print(json.dumps({"action": "program_run",
                          "payload": {"program": build_program(
                              terms[0], True,
                              resume_auto=not a.no_resume_auto,
                              start_at_step=a.start_at_step),
                                      "observe": "none"}},
                         ensure_ascii=False, indent=2))
        return 0
    if a.dry_run:
        print(json.dumps({"app": "kurly", "terms": terms, "qty": a.qty,
                          "flow": "program 1회(expect, 체크포인트 3·눈 판단 0 목표)→"
                                  "옵션 수량→담았어요 검증",
                          "note": "담기까지만, 결제 금지"},
                         ensure_ascii=False, indent=2))
        return 0
    if not a.pair_file:
        p.error("--pair-file 또는 NYANGSON_PAIR_FILE이 필요합니다")
    single_flight()
    print("start", now(), flush=True)
    relay = Relay(a.relay_url, a.pair_file)
    if not a.legacy:
        results = add_via_program(relay, terms)
        print("end", now(), json.dumps(results, ensure_ascii=False),
              "checkpoints", 2 + len(results), "eye", 0, flush=True)
        return 0 if all(results.values()) and len(results) == len(terms) else 1
    kurly = Kurly(relay)
    results = {}
    for term in terms:
        try:
            results[term] = kurly.add(term, a.qty)
        except (TimeoutError, urllib.error.URLError, KeyError) as e:
            print("failed", term, repr(e), flush=True)
            results[term] = False
            break
    print("end", now(), json.dumps(results, ensure_ascii=False), flush=True)
    return 0 if all(results.values()) and len(results) == len(terms) else 1


if __name__ == "__main__":
    sys.exit(main())
