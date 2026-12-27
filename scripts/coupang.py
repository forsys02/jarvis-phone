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
        search_expect(query, ["쿠팡 랭킹순"], target="검색어 입력",
                      step_id="search_submit",
                      when_package="com.coupang.mobile",
                      when_text=["검색어 입력"]),
    ]
    if not practice:
        steps.append(tap_expect("장바구니 담기",
                                ["장바구니에 담겼", "담겼어요", "장바구니 가기"],
                                timeout_ms=15000, step_id="add_to_cart",
                                when_package="com.coupang.mobile",
                                when_text=["쿠팡 랭킹순", query]))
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
