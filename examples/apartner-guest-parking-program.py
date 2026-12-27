#!/usr/bin/env python3
"""아파트너 방문차량 예약 — 눈감고 귀열고(Unix expect) program 예제.

정상 경로는 덤프 없이 예측 실행으로 달리고, 단계마다 다음 분기에
나올 글자를 expect 패턴으로 적어둔다. 패턴 중 먼저 감지된 것으로
분기하고(광고/업데이트 팝업), 제한 시간 안에 안 나오면 그때만
예외 루틴 -> checkpoint(snapshot/diff + 뇌 호출)로 간다.

개인 값(차량번호/연락처/단지명/계정)은 코드에 넣지 않는다.
전부 인자로 받는다. 출력은 program_run payload JSON이다.

중간진입(resume, phase9): 단계마다 step_id를 달고, 섹션 진입
단계에는 when_package/when_text(그 화면에서만 보이는 글자 서명)를
단다. resume_auto면 폰이 현재 패키지+보이는 글자를 1회 수집해
뒤 단계부터 역순으로 서명이 전부 맞는 가장 늦은 섹션에서 합류한다.
하나 어그러져 중간에 끊겨도 처음부터가 아니라 현재 화면 섹션부터
다시 탄다. 명시 진입은 --start-at-step <step_id|번호>.

섹션 서명 설계(역순 스캔이라 늦은 섹션이 이긴다):
  goto_list     홈 「방문차량」 (목록/폼은 더 늦은 섹션이 이김)
  reserve_start 목록 「방문예약내역」+「방문차량 예약하기」
  form_date     빈 폼 「입차예정일」+「출차예정일」 (날짜 채우면 사라짐)
  next_month_N  피커가 그 달일 때만 있는 날짜 셀 desc 「01 M월 YYYY」
  pick_entry_day 목표 달 피커의 목표일 셀 desc (출차 피커에서 합류해도
                같은 날 확인 -> 폼 복귀 후 checkpoint에서 plate_input
                으로 재진입하면 되므로 손해가 없다)
  plate_input   날짜 채운 폼: 목표일(YYYY-MM-DD)+번호 플레이스홀더
  contact_input 번호 입력 후: 목표일+차량번호
  purpose_select 연락처 입력 후: 연락처 끝4+목적 플레이스홀더
  submit        완성 폼: 목표일+차량번호+목적+「예약하기」
  confirm_done  「완료되었습니다」
취소 섹션은 자동진입 서명을 달지 않는다(기존 예약 오취소 방지).
step_id만 있어 --start-at-step으로 명시 진입만 가능하다.

사용:
  python3 apartner-guest-parking-program.py \
      --plate 12가3456 --contact 01000000000 --date 2027-01-03
  # 취소까지 포함하려면 --cancel-after
  # 자동 중간진입 끄기 --no-resume-auto, 명시 진입 --start-at-step plate_input
"""
import argparse
import datetime
import json


PACKAGE = "kr.co.azsmart.apartner"


def tap(label=None, x=None, y=None, **kw):
    payload = {}
    if label:
        payload["label"] = label
    if x is not None:
        payload.update({"x": x, "y": y})
    payload.update(kw)
    return {"action": "tap", "payload": payload}


def sec(step, step_id, when_text=None):
    """단계에 step_id를 달고, 섹션 진입점이면 화면 서명을 단다."""
    step = dict(step)
    step["step_id"] = step_id
    if when_text:
        step["when_package"] = PACKAGE
        step["when_text"] = list(when_text)
    return step


def day_cell(d):
    """날짜 피커 셀 좌표(1080 너비 실측: x=240+99*열, y=1071+113*행)."""
    first = datetime.date(d.year, d.month, 1)
    idx = (first.weekday() + 1) % 7 + d.day - 1  # 일요일=0
    return 240 + 99 * (idx % 7), 1071 + 113 * (idx // 7)


def build(plate, contact, date, purpose="지인/가족방문", cancel_after=False,
          today=None, resume_auto=True, start_at_step=None):
    target = datetime.date.fromisoformat(date)
    today = today or datetime.date.today()
    months_ahead = (target.year - today.year) * 12 + (target.month - today.month)
    steps = [
        # spawn: 앱 열기. 시작 상태가 홈일 수도, 이미 방문예약 목록일
        # 수도 있다(2026-12-27 실측: 목록 화면에는 정확한 「방문차량」
        # 라벨이 없고 「방문차량 예약」 제목+「방문차량 예약하기」 버튼만
        # 있어 substring 탭이 checkpoint로 빠졌다). 그래서 목록 신호
        # (방문예약내역)도 expect에 넣고, 다음 단계는 exact 탭 +
        # on_error=continue로 둔다: 홈이면 메뉴를 눌러 목록으로 가고,
        # 이미 목록이면 exact 라벨이 없어 실패 -> 뇌 호출 없이 다음
        # 단계(방문차량 예약하기)로 바로 넘어간다.
        sec({"action": "open_app", "payload": {
            "package": PACKAGE,
            "expect_texts": ["방문예약내역", "방문차량"],
            "expect_mode": "any",
            "expect_timeout_ms": 15000,
            "expect_branches": [
                {"text": "오늘 그만 보기", "steps": [
                    tap("오늘 그만 보기",
                        expect_texts=["방문예약내역", "방문차량"],
                        expect_timeout_ms=8000)]},
                {"text": "선택 업데이트", "steps": [
                    tap("업데이트", expect_texts=["업데이트", "열기"],
                        expect_timeout_ms=15000)]},
            ]}}, "open_app"),
        sec({**tap("방문차량", exact=True,
                   expect_texts=["방문예약내역", "방문차량 예약하기"],
                   expect_mode="all", expect_timeout_ms=8000),
             "on_error": "continue"},
            "goto_list", ["방문차량"]),
        sec(tap("방문차량 예약하기", expect_texts=["입차예정일", "출차예정일"],
                expect_mode="all", expect_timeout_ms=8000),
            "reserve_start", ["방문예약내역", "방문차량 예약하기"]),
        # 날짜: 빈 폼 입차 -> 이어진 출차 피커. 글자 감지로만 넘어간다.
        sec(tap("입차예정일", expect_texts=["취소", "확인"],
                expect_mode="all", expect_timeout_ms=8000),
            "form_date", ["입차예정일", "출차예정일"]),
    ]
    for i in range(max(0, months_ahead)):
        # 날짜 셀 content-desc가 "07 2월 2027" 형식이라 달 전환을
        # 그 글자로 감지한다(실측). 제목 텍스트는 노드에 없다.
        y = today.year + (today.month + i) // 12
        m = (today.month + i) % 12 + 1
        cy = today.year + (today.month + i - 1) // 12
        cm = (today.month + i - 1) % 12 + 1
        steps.append(sec(
            tap("다음 달", expect_texts=[f"{m}월 {y}"],
                expect_timeout_ms=8000),
            f"next_month_{i + 1}", [f"01 {cm}월 {cy}"]))
    steps += [
        sec(tap(f"{target.day:02d} {target.month}월 {target.year}", exact=True,
                expect_texts=["확인"], expect_timeout_ms=5000),
            "pick_entry_day",
            [f"{target.day:02d} {target.month}월 {target.year}"]),
        sec(tap("확인", exact=True, expect_texts=["취소", "확인"],
                expect_mode="all", expect_timeout_ms=8000),
            "confirm_entry_day"),  # 입차 확인
        sec(tap(f"{target.day:02d} {target.month}월 {target.year}", exact=True,
                expect_texts=["확인"], expect_timeout_ms=5000),
            "pick_exit_day"),
        sec(tap("확인", exact=True, expect_texts=["방문차량 번호"],
                expect_timeout_ms=8000),
            "confirm_exit_day"),  # 출차 확인 -> 폼 복귀
        sec(tap("예) 19가1235 또는 서울19가1235",
                expect_texts=["방문차량 번호"], expect_timeout_ms=5000),
            "plate_input", [date, "예) 19가1235 또는 서울19가1235"]),
        sec({"action": "type", "payload": {
            "value": plate, "target": "예) 19가1235 또는 서울19가1235",
            "clear": True, "expect_texts": [plate],
            "expect_timeout_ms": 8000}}, "plate_type"),
        sec(tap("휴대폰 번호를 입력해주세요",
                expect_texts=["방문차량 연락처"], expect_timeout_ms=5000),
            "contact_input", [date, plate]),
        sec({"action": "type", "payload": {
            "value": contact, "target": "휴대폰 번호를 입력해주세요",
            "clear": True, "expect_texts": [contact[-4:]],
            "expect_timeout_ms": 8000}}, "contact_type"),
        sec(tap("방문목적을 선택해주세요", expect_texts=[purpose],
                expect_timeout_ms=8000),
            "purpose_select", [contact[-4:], "방문목적을 선택해주세요"]),
        sec(tap(purpose, exact=True, expect_texts=["예약하기"],
                expect_timeout_ms=8000), "purpose_pick"),
        # send/expect 핵심 분기: 예약하기 -> 완료되었습니다
        sec(tap("예약하기", exact=True, expect_texts=["완료되었습니다"],
                expect_timeout_ms=20000),
            "submit", [date, plate, purpose, "예약하기"]),
        # 목록 헤더보다 행 데이터가 늦게 붙는다(실측). 날짜 행까지 감지.
        sec(tap("확인", expect_texts=["방문예약내역", date.replace("-", ".")],
                expect_mode="all", expect_timeout_ms=10000),
            "confirm_done", ["완료되었습니다"]),
    ]
    if cancel_after:
        # 취소 섹션은 자동진입 서명 없음(기존 예약 오취소 방지).
        steps += [
            sec(tap(date.replace("-", "."), exact=True,
                    expect_texts=["예약취소"], expect_timeout_ms=8000),
                "cancel_open"),
            sec(tap("예약취소", expect_texts=["취소하시겠어요"],
                    expect_timeout_ms=8000), "cancel_tap"),
            sec(tap("확인", exact=True, expect_texts=["방문예약내역"],
                    expect_timeout_ms=8000),
                "cancel_confirm"),  # 취소 팝업 확인
        ]
    program = {
        "format": "nyangson-program/1",
        "id": "apartner-guest-parking",
        "name": "아파트너 방문차량 예약 (눈감고 귀열고)",
        "on_error": "checkpoint",
        "resume_auto": bool(resume_auto),
        "steps": steps,
    }
    if start_at_step is not None:
        program["start_at_step"] = start_at_step
    return program


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--plate", required=True, help="방문차량 번호")
    ap.add_argument("--contact", required=True, help="연락처 숫자만")
    ap.add_argument("--date", required=True, help="입차=출차 YYYY-MM-DD")
    ap.add_argument("--purpose", default="지인/가족방문")
    ap.add_argument("--cancel-after", action="store_true")
    ap.add_argument("--no-resume-auto", action="store_true",
                    help="현재 화면 섹션 자동 중간진입 끄기")
    ap.add_argument("--start-at-step", default=None,
                    help="명시 진입 step_id 또는 단계 번호")
    args = ap.parse_args()
    start = args.start_at_step
    if start is not None and start.isdigit():
        start = int(start)
    program = build(args.plate, args.contact, args.date, args.purpose,
                    args.cancel_after,
                    resume_auto=not args.no_resume_auto,
                    start_at_step=start)
    print(json.dumps({"action": "program_run",
                      "payload": {"program": program, "observe": "none"}},
                     ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
