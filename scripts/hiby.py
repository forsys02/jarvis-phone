#!/usr/bin/env python3
"""HiBy Music 원큐. 재생버튼/파일찾기/검색 동선.

실측 (2026-12-25 퀀텀6): Local music library, Search, Play or pause/Next track 버튼 실측.
값은 전부 인자. 예상 밖 화면(로그인·권한)이면 멈추고 보고,
권한 팝업은 공통 코어 규칙대로 앱 사용 중일 때만 허용 자동.
"""
import os, sys
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from one_cue_core import *

def main():
    p = base_parser("hiby")
    p.add_argument("--query", help="곡 검색어 (인자)")
    p.add_argument("--control", choices=["play-pause","next"], help="재생 제어")
    a = p.parse_args()
    single_flight("hiby")
    batch = open_app("com.hiby.music")
    if a.query:
        batch += search_enter(a.query, search_label="Search", package="com.hiby.music")
    if a.control == "play-pause":
        batch += [step("tap_text", text="Play or pause", step_id="play_pause", when_package="com.hiby.music", when_text=(None if a.query else ["Search", "Play or pause"])), step("wait", ms=800)]
    elif a.control == "next":
        batch += [step("tap_text", text="Next track", step_id="next_track", when_package="com.hiby.music", when_text=(None if a.query else ["Search", "Next track"])), step("wait", ms=800)]
    batch += verify_snapshot() + finish(a.home_at_end)
    emit("hiby", batch, "검색·재생/일시정지/다음곡까지만")
if __name__ == "__main__":
    main()
