#!/usr/bin/env python3
"""MX Player 원큐. 재생버튼/파일찾기/검색 동선.

실측 (2026-12-25 퀀텀6): 폴더 목록+검색 아이콘. 폴더 이름은 인자.
값은 전부 인자. 예상 밖 화면(로그인·권한)이면 멈추고 보고,
권한 팝업은 공통 코어 규칙대로 앱 사용 중일 때만 허용 자동.
"""
import os, sys
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from one_cue_core import *

def main():
    p = base_parser("mxplayer")
    p.add_argument("--folder", help="열 폴더 이름 (인자)")
    p.add_argument("--query", help="파일 검색어 (인자)")
    a = p.parse_args()
    single_flight("mxplayer")
    batch = open_app("com.mxtech.videoplayer.pro")
    if a.folder:
        batch += [step("tap_text", text=a.folder, step_id="folder_open", when_package="com.mxtech.videoplayer.pro", when_text=[a.folder]), step("wait", ms=1500)]
    if a.query:
        batch += search_enter(a.query, search_label="검색", package="com.mxtech.videoplayer.pro")
    batch += verify_snapshot() + finish(a.home_at_end)
    emit("mxplayer", batch, "폴더 열기·검색·재생까지만, 삭제 금지")
if __name__ == "__main__":
    main()
