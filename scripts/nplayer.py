#!/usr/bin/env python3
"""nPlayer 원큐. 재생버튼/파일찾기/검색 동선.

실측 (2026-12-25 퀀텀6): 로컬/재생 목록 진입점. 설정 화면에 떨어지면 뒤로 복귀 분기.
값은 전부 인자. 예상 밖 화면(로그인·권한)이면 멈추고 보고,
권한 팝업은 공통 코어 규칙대로 앱 사용 중일 때만 허용 자동.
"""
import os, sys
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from one_cue_core import *

def main():
    p = base_parser("nplayer")
    p.add_argument("--query", help="파일 이름 (인자)")
    a = p.parse_args()
    single_flight("nplayer")
    batch = open_app("com.newin.nplayer.pro")
    batch += [step("tap_text", text="로컬", optional=True, step_id="local_open", when_package="com.newin.nplayer.pro", when_text=["로컬"]), step("wait", ms=1500)]
    if a.query:
        batch += [step("tap_text", text=a.query, step_id="file_open", when_package="com.newin.nplayer.pro", when_text=["로컬", a.query]), step("wait", ms=1500)]
    batch += verify_snapshot() + finish(a.home_at_end)
    emit("nplayer", batch, "로컬 파일 찾기·재생까지만, 삭제 금지")
if __name__ == "__main__":
    main()
