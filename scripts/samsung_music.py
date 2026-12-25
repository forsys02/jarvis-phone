#!/usr/bin/env python3
"""삼성 뮤직 원큐. 재생버튼/파일찾기/검색 동선.

실측 (2026-12-25 퀀텀6): 플레이리스트/곡/앨범/아티스트/폴더 탭, 이전/재생/다음, 검색 탭 실측.
값은 전부 인자. 예상 밖 화면(로그인·권한)이면 멈추고 보고,
권한 팝업은 공통 코어 규칙대로 앱 사용 중일 때만 허용 자동.
"""
import os, sys
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from one_cue_core import *

def main():
    p = base_parser("samsung_music")
    p.add_argument("--tab", choices=["플레이리스트","곡","앨범","아티스트","폴더"], default="곡")
    p.add_argument("--query", help="곡 검색어 (인자)")
    p.add_argument("--control", choices=["play","prev","next"], help="재생 제어")
    a = p.parse_args()
    single_flight("samsung_music")
    batch = open_app("com.sec.android.app.music")
    if a.query:
        batch += search_enter(a.query, search_label="검색")
    else:
        batch += [step("tap_text", text=a.tab), step("wait", ms=1500)]
    if a.control:
        label = {"play":"재생","prev":"이전","next":"다음"}[a.control]
        batch += [step("tap_text", text=label), step("wait", ms=800)]
    batch += verify_snapshot() + finish(a.home_at_end)
    emit("samsung_music", batch, "검색·재생 제어까지만, 삭제 금지")
if __name__ == "__main__":
    main()
