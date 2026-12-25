#!/usr/bin/env python3
"""쿠팡플레이 원큐. 재생버튼/파일찾기/검색 동선.

실측 (2026-12-25 퀀텀6): 홈/검색/프로필 하단 탭, 이어보기 실측.
값은 전부 인자. 예상 밖 화면(로그인·권한)이면 멈추고 보고,
권한 팝업은 공통 코어 규칙대로 앱 사용 중일 때만 허용 자동.
"""
import os, sys
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from one_cue_core import *

def main():
    p = base_parser("coupang_play")
    p.add_argument("--query", help="작품 검색어 (인자)")
    p.add_argument("--resume", action="store_true", help="이어보기")
    a = p.parse_args()
    single_flight("coupang_play")
    batch = open_app("com.coupang.mobile.play")
    if a.query:
        batch += search_enter(a.query, search_label="검색")
    elif a.resume:
        batch += [step("tap_text", text="이어보기"), step("wait", ms=2000)]
    batch += verify_snapshot() + finish(a.home_at_end)
    emit("coupang_play", batch, "검색·이어보기·재생까지만, 결제 금지")
if __name__ == "__main__":
    main()
