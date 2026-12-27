#!/usr/bin/env python3
"""아파트너 방문차량 예약 — 눈감고 귀열고(Unix expect) program 예제.

정상 경로는 덤프 없이 예측 실행으로 달리고, 단계마다 다음 분기에
나올 글자를 expect 패턴으로 적어둔다. 패턴 중 먼저 감지된 것으로
분기하고(광고/업데이트 팝업), 제한 시간 안에 안 나오면 그때만
예외 루틴 -> checkpoint(snapshot/diff + 뇌 호출)로 간다.

개인 값(차량번호/연락처/단지명/계정)은 코드에 넣지 않는다.
전부 인자로 받는다. 출력은 program_run payload JSON이다.

사용:
  python3 apartner-guest-parking-program.py \
      --plate 12가3456 --contact 01000000000 --date 2027-01-03
  # 취소까지 포함하려면 --cancel-after
"""
import argparse
import datetime
import json


def tap(label=None, x=None, y=None, **kw):
    payload = {}
    if label:
        payload["label"] = label
    if x is not None:
        payload.update({"x": x, "y": y})
    payload.update(kw)
    return {"action": "tap", "payload": payload}


def day_cell(d):
    """날짜 피커 셀 좌표(1080 너비 실측: x=240+99*열, y=1071+113*행)."""
    first = datetime.date(d.year, d.month, 1)
    idx = (first.weekday() + 1) % 7 + d.day - 1  # 일요일=0
    return 240 + 99 * (idx % 7), 1071 + 113 * (idx // 7)


def build(plate, contact, date, purpose="지인/가족방문", cancel_after=False,
          today=None):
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
        {"action": "open_app", "payload": {
            "package": "kr.co.azsmart.apartner",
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
            ]}},
        {**tap("방문차량", exact=True,
               expect_texts=["방문예약내역", "방문차량 예약하기"],
               expect_mode="all", expect_timeout_ms=8000),
         "on_error": "continue"},
        tap("방문차량 예약하기", expect_texts=["입차예정일", "출차예정일"],
            expect_mode="all", expect_timeout_ms=8000),
        # 날짜: 빈 폼 입차 -> 이어진 출차 피커. 글자 감지로만 넘어간다.
        tap("입차예정일", expect_texts=["취소", "확인"],
            expect_mode="all", expect_timeout_ms=8000),
    ]
    for i in range(max(0, months_ahead)):
        # 날짜 셀 content-desc가 "07 2월 2027" 형식이라 달 전환을
        # 그 글자로 감지한다(실측). 제목 텍스트는 노드에 없다.
        y = today.year + (today.month + i) // 12
        m = (today.month + i) % 12 + 1
        steps.append(tap("다음 달", expect_texts=[f"{m}월 {y}"],
                         expect_timeout_ms=8000))
    steps += [
        tap(f"{target.day:02d} {target.month}월 {target.year}", exact=True,
            expect_texts=["확인"], expect_timeout_ms=5000),
        tap("확인", exact=True, expect_texts=["취소", "확인"],
            expect_mode="all", expect_timeout_ms=8000),  # 입차 확인
        tap(f"{target.day:02d} {target.month}월 {target.year}", exact=True,
            expect_texts=["확인"], expect_timeout_ms=5000),
        tap("확인", exact=True, expect_texts=["방문차량 번호"],
            expect_timeout_ms=8000),  # 출차 확인 -> 폼 복귀
        tap("예) 19가1235 또는 서울19가1235",
            expect_texts=["방문차량 번호"], expect_timeout_ms=5000),
        {"action": "type", "payload": {
            "value": plate, "target": "예) 19가1235 또는 서울19가1235",
            "clear": True, "expect_texts": [plate],
            "expect_timeout_ms": 8000}},
        tap("휴대폰 번호를 입력해주세요",
            expect_texts=["방문차량 연락처"], expect_timeout_ms=5000),
        {"action": "type", "payload": {
            "value": contact, "target": "휴대폰 번호를 입력해주세요",
            "clear": True, "expect_texts": [contact[-4:]],
            "expect_timeout_ms": 8000}},
        tap("방문목적을 선택해주세요", expect_texts=[purpose],
            expect_timeout_ms=8000),
        tap(purpose, exact=True, expect_texts=["예약하기"],
            expect_timeout_ms=8000),
        # send/expect 핵심 분기: 예약하기 -> 완료되었습니다
        tap("예약하기", exact=True, expect_texts=["완료되었습니다"],
            expect_timeout_ms=20000),
        # 목록 헤더보다 행 데이터가 늦게 붙는다(실측). 날짜 행까지 감지.
        tap("확인", expect_texts=["방문예약내역", date.replace("-", ".")],
            expect_mode="all", expect_timeout_ms=10000),
    ]
    if cancel_after:
        steps += [
            tap(date.replace("-", "."), exact=True,
                expect_texts=["예약취소"], expect_timeout_ms=8000),
            tap("예약취소", expect_texts=["취소하시겠어요"],
                expect_timeout_ms=8000),
            tap("확인", exact=True, expect_texts=["방문예약내역"],
                expect_timeout_ms=8000),  # 취소 팝업 확인
        ]
    return {
        "format": "nyangson-program/1",
        "id": "apartner-guest-parking",
        "name": "아파트너 방문차량 예약 (눈감고 귀열고)",
        "on_error": "checkpoint",
        "steps": steps,
    }


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--plate", required=True, help="방문차량 번호")
    ap.add_argument("--contact", required=True, help="연락처 숫자만")
    ap.add_argument("--date", required=True, help="입차=출차 YYYY-MM-DD")
    ap.add_argument("--purpose", default="지인/가족방문")
    ap.add_argument("--cancel-after", action="store_true")
    args = ap.parse_args()
    program = build(args.plate, args.contact, args.date, args.purpose,
                    args.cancel_after)
    print(json.dumps({"action": "program_run",
                      "payload": {"program": program, "observe": "none"}},
                     ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
