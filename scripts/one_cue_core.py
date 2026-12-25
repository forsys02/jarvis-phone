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
- 개인 값은 인자/환경변수로만. 하드코딩 금지.

앱별 py는 이 코어로 batch를 조립만 하고, 실행은 릴레이 batch 한 번이다.
dry-run 기본: batch JSON을 출력만 한다. 실제 전송은 호출자 몫이다.
"""
import argparse, fcntl, json, os, sys, time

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

def search_enter(query, search_label="검색", results_hint=None):
    """검색 엔터 확인 게이트: 입력→엔터→결과 신호 대기."""
    steps = [step("tap_text", text=search_label),
             step("type", text=query),
             step("key", key="enter"),
             step("wait", ms=1500)]
    if results_hint:
        steps.append(step("wait_text", text=results_hint, timeout_ms=8000))
    steps.append(step("snapshot", observe="diff"))
    return steps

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

def emit(app, batch, note=""):
    guard_batch(batch)
    print(json.dumps({"app": app, "batch": batch, "note": note,
                      "timing_plan": timing_plan(batch),
                      "ts": int(time.time())}, ensure_ascii=False, indent=2))

def base_parser(app):
    p = argparse.ArgumentParser(description=f"{app} 원큐")
    p.add_argument("--dry-run", action="store_true", default=True)
    p.add_argument("--home-at-end", action="store_true",
                   help="완료 시점에만 홈 키")
    return p
