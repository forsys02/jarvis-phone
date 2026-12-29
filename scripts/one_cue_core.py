#!/usr/bin/env python3
"""원큐 공통 코어 — 앱별 py가 공유하는 로직만 둔다.

케이스 취합 (2026-12-24 쿠팡·컬리·카카오톡·홈택스 연습):
- 검색은 항상 엔터 쳐서 결과를 확인한다. 자동완성만 보고 담지 않는다.
- 예외는 분기로 굳힌다: 팝업/수량0/최소구매수량 확인 후 복귀,
  자동완성 오버레이, type_verify_failed 재입력 1회 후 중단.
- 홈 키는 작업 완료 시점에만. 중간에 바탕화면으로 빠지지 않는다.
- 단일 비행: 같은 폰에 동시 실행 금지 (락 파일).
- 검증은 구조(snapshot) + 캡쳐 폴백 쌍으로, 값으로 보고한다.
- 예상 밖 화면이면 멈추고 보고. 결제·삭제·발행·비밀번호는 넣지 않는다.
- 시스템 권한 팝업은 묻지 말고 자동 허용: "앱 사용 중일 때만 허용"
  (표기 변형 포함) 우선, 없을 때만 "허용". "이번만 허용"은 금지.
- 예외 루틴(exception_resolve): 예상 화면이 안 나오면 뇌 호출 전에
  팝업인가 권한인가 자동 분기한다. 광고팝업은 "x일간 열지 않기"
  체크박스를 먼저 체크하고 닫는다. APK가 단계 실패 시 자동으로 먼저
  시도+원래 단계 1회 재시도하고, 그래도 안 되면 checkpoint로 넘긴다.
- 개인 값은 인자/환경변수로만. 하드코딩 금지.

앱별 py는 이 코어로 batch를 조립만 하고, 실행은 릴레이 batch 한 번이다.
dry-run 기본: batch JSON을 출력만 한다. 실제 전송은 호출자 몫이다.
"""
import argparse, fcntl, json, os, re, sys, time

DANGER_LABELS = ("결제하기", "주문하기", "구매하기", "발행하기", "송금")

# 권한 팝업 자동 허용 우선순위(묻지 않음). 이번만 허용은 다시 떠서 금지.
PERMISSION_ALLOW_PREFERENCE = (
    "앱 사용 중일 때만 허용", "앱 사용 중에만 허용",
    "while using the app", "허용", "allow",
)
PERMISSION_ONLY_THIS_TIME = ("이번만 허용", "only this time")

def choose_permission_allow(visible_labels):
    """보이는 라벨 중 자동 허용할 것을 우선순위로 고른다. 없으면 None."""
    seen = {str(x).strip().lower() for x in visible_labels or ()}
    for label in PERMISSION_ALLOW_PREFERENCE:
        if label in seen:
            return label
    return None

def permission_branch(visible_labels):
    """권한 팝업 분기 단계. 고를 게 없으면 빈 목록(멈추고 보고)."""
    label = choose_permission_allow(visible_labels)
    if label is None:
        return []
    return [step("tap_text", text=label, exact=True),
            step("wait", ms=800)]

def single_flight(name):
    """같은 앱 동시 실행 방지. 락을 못 잡으면 즉시 중단."""
    path = f"/tmp/one_cue_{name}.lock"
    fh = open(path, "w")
    try:
        fcntl.flock(fh, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        sys.exit(f"single-flight: {name} 이미 실행 중")
    return fh

def step(action, **kw):
    d = {"action": action}
    d.update({k: v for k, v in kw.items() if v is not None})
    return d

def open_app(package, wait_ms=10000):
    return [step("open_app", package=package),
            step("wait_package", package=package, timeout_ms=wait_ms)]

def search_enter(query, search_label="검색", results_hint=None, package=None):
    """검색 엔터 확인 게이트: 입력→엔터→결과 신호 대기.
    package를 주면 검색 진입 단계에 중간진입 서명을 단다."""
    # search 액션 한 단계가 입력+IME 엔터 제출까지 한다(key 단계 없음).
    search = step("search", value=query, target=search_label,
                  step_id="search_submit")
    if package:
        search["when_package"] = package
        search["when_text"] = [search_label]
    steps = [search,
             step("wait", ms=1500)]
    if results_hint:
        steps.append(step("wait_text", text=results_hint, timeout_ms=8000))
    steps.append(step("snapshot", observe="diff"))
    return steps

# 예외 루틴 분류(APK HandService.classifyException과 같은 규칙).
# 뇌가 snapshot 라벨만 보고도 같은 판정을 내릴 수 있게 코어에도 둔다.
DONT_SHOW_RE = re.compile(
    r".*(일간|일\s*동안|오늘\s*하루|하루\s*동안|일주일|다시|더\s*이상|오늘은)"
    r".*(열지\s*않기|보지\s*않기|표시하지\s*않기|표시하지\s*않음"
    r"|뜨지\s*않기|그만\s*보기|안\s*보기|표시\s*안\s*함)"
    r"|.*(don't show again|do not show again|not show today)",
    re.IGNORECASE)
POPUP_SIGNALS = ("광고", "이벤트", "공지", "혜택", "쿠폰", "프로모션",
                 "업데이트", "알림 받", "푸시 알림", "마케팅", "출석",
                 "룰렛", "팝업", "세일", "할인", "특가", "멤버십", "무료배송", "적립",
                 "promotion", "special offer")
POPUP_CLOSE_LABELS = ("닫기", "나중에", "다음에 하기", "다음에", "건너뛰기",
                      "그만 보기", "오늘은 그만", "괜찮아요", "괜찮습니다",
                      "아니요", "아니오", "close", "skip", "later",
                      "not now", "no thanks")

def classify_exception(visible_labels, package=""):
    """예상 밖 화면 분류: permission|ad_popup|popup|none.
    none이면 아무것도 누르지 말고 checkpoint(뇌 판단)로 넘긴다."""
    if package and "permissioncontroller" in package:
        return "permission"
    labels = [str(x).strip() for x in visible_labels or ()]
    dont_show = any(DONT_SHOW_RE.match(t) for t in labels)
    signal = any(sig in t.lower() for t in labels for sig in POPUP_SIGNALS)
    close = any(t.lower() in POPUP_CLOSE_LABELS or any(len(c)>=2 and c in t.lower() and len(t)<=12 for c in POPUP_CLOSE_LABELS) for t in labels)
    if dont_show:
        return "ad_popup"
    if signal and (close or "확인" in labels):
        return "popup"
    return "none"

def expect_step(action, expect_texts, expect_mode="any",
                expect_timeout_ms=8000, **kw):
    """눈감고 귀열고 단계: 다음 분기에 나올 글자를 미리 적어두고
    감지되면 즉시 넘어간다. 고정 sleep 없음. 타임아웃이면 예외
    루틴 -> checkpoint(그때만 snapshot/diff + 뇌 호출)로 간다.
    실측(2026-12-25): 잠금화면이면 open_app_foreground_timeout
    (current=com.android.systemui, 예외 kind=none)이라 program 전에
    화면 깨우기+잠금 해제를 먼저 확인한다."""
    texts = [str(t).strip() for t in expect_texts if str(t).strip()]
    if not 1 <= len(texts) <= 8:
        raise ValueError("expect_texts 1~8개")
    if expect_mode not in ("any", "all"):
        raise ValueError("expect_mode any|all")
    return step(action, expect_texts=texts, expect_mode=expect_mode,
                expect_timeout_ms=int(expect_timeout_ms), **kw)

# ---- program(nyangson-program/1) expect 빌더 ----
# 앱별 py는 이걸로 program을 조립해 program_run payload를 출력한다.
# 정상 경로 덤프 0회, 분기 글자 감지 즉시 진행, 타임아웃만 checkpoint.
# 주의 실측: expect_mode=all에 expect_branches를 붙이면 분기 글자까지
# 전부 요구해 영원히 안 맞는다. 분기가 있으면 mode=any로 쓴다.

def sec(step, step_id, when_package=None, when_text=None):
    """단계에 step_id를 달고, 섹션 진입점이면 화면 서명을 단다.

    중간진입(phase9 resume): resume_auto면 폰이 현재 패키지+보이는
    글자를 1회 수집해 뒤 단계부터 역순으로 when_package+when_text가
    전부 맞는 가장 늦은 섹션에서 합류한다. 서명은 그 화면에서만
    보이는 글자로 보수적으로 잡는다(늦은 섹션이 이기므로, 잘못
    맞으면 필요한 앞 단계를 건너뛴다). 위험/민감 단계에는 서명을
    달지 않는다(명시 --start-at-step 진입만)."""
    step = dict(step)
    step["step_id"] = step_id
    if when_text:
        texts = [str(t).strip() for t in when_text if str(t).strip()]
        if not 1 <= len(texts) <= 8:
            raise ValueError("when_text 1~8개")
        if when_package:
            step["when_package"] = when_package
        step["when_text"] = texts
    return step

def prog_step(action, expect_texts=None, expect_timeout_ms=12000,
              step_id=None, when_package=None, when_text=None, **payload):
    if expect_texts:
        payload["expect_texts"] = list(expect_texts)
        payload["expect_timeout_ms"] = int(expect_timeout_ms)
    s = {"action": action, "payload": payload}
    return sec(s, step_id, when_package, when_text) if step_id else s

def tap_expect(label, expect_texts, timeout_ms=12000, **kw):
    return prog_step("tap", expect_texts, timeout_ms, label=label, **kw)

def open_expect(package, expect_texts, branches=None, timeout_ms=20000,
                step_id="open_app"):
    payload = {"package": package, "expect_texts": list(expect_texts),
               "expect_mode": "any", "expect_timeout_ms": int(timeout_ms)}
    if branches:
        payload["expect_branches"] = branches
    # open_app에는 서명을 달지 않는다: 어느 화면이든 기본 진입점이다.
    return sec({"action": "open_app", "payload": payload}, step_id)

def popup_branches(home_text):
    """광고/공지 팝업 분기: 오늘 그만 보기 우선, 없으면 닫기."""
    return [
        {"text": "오늘 그만 보기",
         "steps": [tap_expect("오늘 그만 보기", [home_text])]},
        {"text": "보지 않기",
         "steps": [tap_expect("닫기", [home_text], optional=True)]},
        {"text": "안 보기",
         "steps": [tap_expect("닫기", [home_text], optional=True)]},
        {"text": "팝업 닫기",
         "steps": [tap_expect("팝업 닫기", [home_text], optional=True)]},
    ]

def search_expect(query, expect_texts, target=None, timeout_ms=15000,
                  step_id=None, when_package=None, when_text=None,
                  branches=None, **kw):
    """검색 한큐: 입력+제출은 APK search 액션(IME 엔터+키보드 엔터 키).
    자동완성 탭 금지, 결과 글자 감지로만 넘어간다."""
    payload = {"value": query, "expect_texts": list(expect_texts),
               "expect_timeout_ms": int(timeout_ms)}
    if target:
        payload["target"] = target
    if branches:
        payload["expect_mode"] = "any"
        payload["expect_branches"] = branches
    payload.update(kw)
    s = {"action": "search", "payload": payload}
    return sec(s, step_id, when_package, when_text) if step_id else s


def scroll_find_expect(query, mode="locate", state=None, max_scrolls=60,
                       direction="down", both_ways=True, memory=True,
                       expect_texts=None, timeout_ms=60000,
                       step_id=None, when_package=None, when_text=None):
    """긴 목록 스크롤 찾기 한큐: 찾을 단어를 한 번 지정하면 폰이
    스크롤-체크를 반복해 찾는다(뇌 왕복 없음). mode=locate는 탭 없이
    화면 가운데 세우기, toggle은 행 스위치를 state(on/off, 생략=반전)로
    맞추고 검증, tap은 찾으면 탭. 양방향 탐색+끝 감지 기본, 위치
    기억(앱+질의별 방향·스크롤 횟수)으로 연습할수록 빨라진다."""
    action = {"locate": "scroll_find", "toggle": "scroll_find_toggle",
              "tap": "scroll_find_tap"}[mode]
    payload = {"query": query, "max_scrolls": int(max_scrolls),
               "direction": direction, "both_ways": bool(both_ways),
               "memory": bool(memory)}
    if state:
        payload["state"] = state
    if expect_texts:
        payload["expect_texts"] = list(expect_texts)
        payload["expect_timeout_ms"] = int(timeout_ms)
    s = {"action": action, "payload": payload}
    return sec(s, step_id, when_package, when_text) if step_id else s

_parsed_args = None

def emit_program(app_id, name, steps, note="", resume_auto=True,
                 start_at_step=None, args=None):
    if args is None:
        args = _parsed_args
    if args is not None:  # base_parser의 --no-resume-auto/--start-at-step
        resume_auto = not getattr(args, "no_resume_auto", False)
        start_at_step = getattr(args, "start_at_step", None)
    seen = set()
    for s in steps:
        label = str((s.get("payload") or {}).get("label", ""))
        if any(d in label for d in DANGER_LABELS):
            raise ValueError(f"danger label in program: {label}")
        sid = s.get("step_id")
        if sid:
            if sid in seen:
                raise ValueError(f"duplicate step_id: {sid}")
            seen.add(sid)
    if start_at_step and not str(start_at_step).isdigit() \
            and start_at_step not in seen:
        raise ValueError(f"unknown start_at_step: {start_at_step}")
    program = {"format": "nyangson-program/1", "id": app_id,
               "name": name, "on_error": "checkpoint", "steps": steps,
               "resume_auto": bool(resume_auto)}
    if start_at_step:
        program["start_at_step"] = (int(start_at_step)
                                    if str(start_at_step).isdigit()
                                    else start_at_step)
    print(json.dumps({"action": "program_run",
                      "payload": {"program": program, "observe": "none"},
                      "note": note}, ensure_ascii=False, indent=2))
    return program

def exception_resolve_step(max_rounds=3):
    """예외 루틴 한 단계. 앱 열기 직후/예상 화면 게이트 앞에 끼워 넣으면
    광고팝업·권한 창을 뇌 왕복 없이 치운다. 처리할 게 없으면
    resolved=false, kind=none으로 그냥 통과한다."""
    if not 1 <= int(max_rounds) <= 3:
        raise ValueError("max_rounds 1~3")
    return step("exception_resolve", max_rounds=int(max_rounds))

def popup_branch(confirm_label="확인"):
    """팝업/수량0/최소구매수량: 확인 탭 후 원래 흐름 복귀용 분기 단계."""
    return [step("tap_text", text=confirm_label, optional=True),
            step("wait", ms=800)]

def verify_snapshot():
    return [step("snapshot", observe="diff")]

def finish(home=False):
    """홈 키는 완료 시점에만, 명시했을 때만."""
    return [step("home")] if home else []

def guard_batch(batch):
    for s in batch:
        text = str(s.get("text", ""))
        if any(d in text for d in DANGER_LABELS):
            raise ValueError(f"danger label in batch: {text}")
        if text.strip().lower() in PERMISSION_ONLY_THIS_TIME:
            raise ValueError(f"permission only-this-time forbidden: {text}")
    if len(batch) > 50:
        raise ValueError("batch 50단계 초과")
    return batch

def timing_plan(batch):
    """속도가 눈에 익게: 고정 대기 합·단계 수·snapshot 수를 같이 낸다.
    실제 구간 시간은 batch 결과 elapsed_ms로 보고, 고정 대기가 크면
    wait_text 신호로 바꿀 후보로 본다."""
    fixed = sum(int(s.get("ms", 0)) for s in batch if s.get("action") == "wait")
    return {"steps": len(batch), "fixed_wait_ms": fixed,
            "snapshots": sum(1 for s in batch if s.get("action") == "snapshot"),
            "signal_waits": sum(1 for s in batch
                                if s.get("action") in ("wait_text", "wait_package"))}

def annotate_batch(batch):
    """batch 단계에 step_id를 보장하고 안전한 중간진입 서명을 보탠다.

    폰(resume_auto)은 현재 패키지+보이는 글자로 뒤 단계부터 역순
    스캔해 when_package+when_text가 전부 맞는 가장 늦은 섹션에서
    합류한다. 자동 서명은 wait_text(그 화면 도달 증거)에만 단다.
    tap 단계 서명은 각 앱 스크립트가 실측 라벨로 명시한다.
    위험 라벨 단계에는 서명을 달지 않는다."""
    seen = set()
    pkg = None
    for i, s in enumerate(batch):
        sid = s.get("step_id") or f"s{i+1:02d}_{s.get('action','step')}"
        if sid in seen:
            raise ValueError(f"duplicate step_id: {sid}")
        seen.add(sid)
        s["step_id"] = sid
        if s.get("action") == "open_app" and s.get("package"):
            pkg = s["package"]
        wt = s.get("when_text")
        if not wt:
            s.pop("when_package", None)
        if wt:
            texts = [str(t).strip() for t in wt if str(t).strip()]
            if not 1 <= len(texts) <= 8:
                raise ValueError("when_text 1~8개")
            s["when_text"] = texts
            if pkg and not s.get("when_package"):
                s["when_package"] = pkg
        elif s.pop("no_auto_when", False):
            pass
        elif s.get("action") == "wait_text" and pkg and s.get("text"):
            if not any(d in str(s["text"]) for d in DANGER_LABELS):
                s["when_package"] = pkg
                s["when_text"] = [str(s["text"])]
    return batch

def emit(app, batch, note="", args=None):
    guard_batch(batch)
    annotate_batch(batch)
    if args is None:
        args = _parsed_args
    resume_auto = True
    start_at_step = None
    if args is not None:
        resume_auto = not getattr(args, "no_resume_auto", False)
        start_at_step = getattr(args, "start_at_step", None)
    if start_at_step and not str(start_at_step).isdigit() \
            and start_at_step not in {s["step_id"] for s in batch}:
        raise ValueError(f"unknown start_at_step: {start_at_step}")
    payload = {"steps": batch, "resume_auto": bool(resume_auto)}
    if start_at_step:
        payload["start_at_step"] = (int(start_at_step)
                                    if str(start_at_step).isdigit()
                                    else start_at_step)
    print(json.dumps({"app": app, "action": "batch", "payload": payload,
                      "batch": batch, "resume_auto": bool(resume_auto),
                      "start_at_step": payload.get("start_at_step"),
                      "note": note, "timing_plan": timing_plan(batch),
                      "ts": int(time.time())}, ensure_ascii=False, indent=2))

class _Parser(argparse.ArgumentParser):
    def parse_args(self, *a, **kw):
        global _parsed_args
        _parsed_args = super().parse_args(*a, **kw)
        return _parsed_args

def base_parser(app):
    p = _Parser(description=f"{app} 원큐")
    p.add_argument("--dry-run", action="store_true", default=True)
    p.add_argument("--home-at-end", action="store_true",
                   help="완료 시점에만 홈 키")
    p.add_argument("--no-resume-auto", action="store_true",
                   help="중간진입 자동 합류 끄기(처음부터 실행)")
    p.add_argument("--start-at-step",
                   help="명시 중간진입: step_id 또는 단계 번호")
    return p
