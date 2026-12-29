#!/usr/bin/env python3
"""쿠팡 원큐 (눈감고 귀열고 expect). 담기까지만, 결제 금지.

실측 (2026-12-25 퀀텀6, APK 0.11.20): 검색 탭 -> 검색어 입력 ->
search 제출 -> 결과 글자 "쿠팡 랭킹순" 감지. 3회 연습 단계 합
4.1~4.9초, 덤프 0회, 뇌 개입 0회. 광고 팝업은 예외 루틴이
"7일간 보지 않기" 체크+닫기로 치운다.
--practice면 검색 결과까지만(안전한 취소 지점)."""
import os, sys
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from one_cue_core import *

def build(query, practice=False):
    steps = [
        open_expect("com.coupang.mobile", ["검색", "마이쿠팡"],
                    branches=popup_branches("검색")),
        tap_expect("검색", ["검색어 입력"], step_id="search_open",
                   when_package="com.coupang.mobile",
                   when_text=["마이쿠팡", "검색"]),
        # 네트워크 오류 화면(2026-12-29 레드미 실측): 제출 뒤
        # "네트워크 연결이 원활하지 않습니다"+다시 시도하기가 뜨면
        # 재시도 탭 후 검색을 한 번 더 제출한다. checkpoint 120초
        # 대기로 빠지지 않게 분기로 닫는다.
        # IME 엔터가 제출 안 되면 자동완성 목록에 검색어 행이 남는다
        # (2026-12-29 레드미 실측: 결과 화면에 "쿠팡 랭킹순"이 없고
        # 무료배송·도착 문구가 결과 서명). 검색어 행 탭으로 제출한다.
        search_expect(query, ["쿠팡 랭킹순", "무료배송",
                              "네트워크 연결이 원활하지 않습니다"],
                      target="검색어 입력",
                      step_id="search_submit",
                      when_package="com.coupang.mobile",
                      when_text=["검색어 입력"],
                      timeout_ms=8000, on_error="continue",
                      branches=[{"text":
                          "네트워크 연결이 원활하지 않습니다",
                          "steps": [
                              tap_expect("다시 시도하기",
                                         ["검색어 입력"],
                                         optional=True),
                              search_expect(query, ["쿠팡 랭킹순",
                                                    "무료배송"],
                                            target="검색어 입력")]}]),
        # IME 엔터 미제출 시 자동완성 검색어 행을 눌러 제출한다.
        # 이미 결과 화면이면 무료배송 expect가 바로 맞아 통과한다.
        tap_expect(query, ["쿠팡 랭킹순", "무료배송"], exact=True,
                   optional=True, step_id="search_fallback",
                   when_package="com.coupang.mobile",
                   when_text=[query]),
    ]
    if not practice:
        steps.append(tap_expect("장바구니 담기",
                                ["장바구니에 담겼", "담겼어요", "장바구니 가기"],
                                timeout_ms=15000, step_id="add_to_cart",
                                when_package="com.coupang.mobile",
                                when_text=["무료배송", query]))
    return steps

def main():
    p = base_parser("coupang"); p.add_argument("--query", required=True)
    p.add_argument("--qty", type=int, default=1)
    p.add_argument("--practice", action="store_true",
                   help="검색 결과까지만(담지 않음)")
    a = p.parse_args()
    single_flight("coupang")
    emit_program("coupang", "쿠팡 검색/담기 (expect)",
                 build(a.query, a.practice),
                 "담김 문구 감지 후 종료, 결제 금지. 와우 전용 상품 주의",
                 args=a)
if __name__ == "__main__": main()
