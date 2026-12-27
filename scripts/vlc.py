#!/usr/bin/env python3
"""VLC 원큐. 재생버튼/파일찾기/검색 동선.

실측 (2026-12-25 퀀텀6): 하단 동영상/오디오/찾기/재생목록 탭, 찾기에서 파일 탐색.
값은 전부 인자. 예상 밖 화면(로그인·권한)이면 멈추고 보고,
권한 팝업은 공통 코어 규칙대로 앱 사용 중일 때만 허용 자동.
"""
import os, sys
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from one_cue_core import *

def main():
    p = base_parser("vlc")
    p.add_argument("--tab", choices=["동영상","오디오","찾기","재생목록"], default="찾기")
    p.add_argument("--query", help="파일/폴더 이름 (인자)")
    a = p.parse_args()
    single_flight("vlc")
    batch = open_app("org.videolan.vlc")
    batch += [step("tap_text", text=a.tab, step_id="tab_open", when_package="org.videolan.vlc", when_text=["동영상", "오디오", "찾기", "재생목록"]), step("wait", ms=1500)]
    if a.query:
        batch += [step("tap_text", text=a.query, step_id="file_open", when_package="org.videolan.vlc", when_text=[a.tab, a.query]), step("wait", ms=1500)]
    batch += verify_snapshot() + finish(a.home_at_end)
    emit("vlc", batch, "파일 찾기·재생까지만, 삭제 금지")
if __name__ == "__main__":
    main()
