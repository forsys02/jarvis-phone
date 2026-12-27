#!/usr/bin/env python3
"""Spotify 원큐. 재생버튼/파일찾기/검색 동선.

실측 (2026-12-25 퀀텀6): 로그인 화면이면 멈춤(계정 입력은 사람 직접), 로그인 후 검색 동선.
값은 전부 인자. 예상 밖 화면(로그인·권한)이면 멈추고 보고,
권한 팝업은 공통 코어 규칙대로 앱 사용 중일 때만 허용 자동.
"""
import os, sys
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from one_cue_core import *

def main():
    p = base_parser("spotify")
    p.add_argument("--query", help="곡 검색어 (인자)")
    a = p.parse_args()
    single_flight("spotify")
    batch = open_app("com.spotify.music")
    batch += [step("wait_text", text="로그인", timeout_ms=3000, optional=True)]
    if a.query:
        batch += search_enter(a.query, search_label="검색", package="com.spotify.music")
    batch += verify_snapshot() + finish(a.home_at_end)
    emit("spotify", batch, "검색·재생까지만, 로그인·결제 금지")
if __name__ == "__main__":
    main()
