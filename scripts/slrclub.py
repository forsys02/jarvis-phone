#!/usr/bin/env python3
"""SLR클럽(커뮤니티 모음) 원큐. 게시판 열기·읽기까지만, 글쓰기·댓글 금지.

실측 (2026-12-25 퀀텀6): 첫 화면은 북마크한 게시판 목록(사이트명+게시판명
두 줄), 아래 탭 북마크/사용자메모/방문기록/편집/더 보기. 게시판 이름은
인자로 받아 텍스트로 누른다. 개인 북마크 이름 하드코딩 금지.
"""
import os, sys
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from one_cue_core import *

def main():
    p = base_parser("slrclub")
    p.add_argument("--board", help="열 게시판 이름 (인자, 목록에 보이는 글자 그대로)")
    p.add_argument("--tab", choices=["북마크", "방문기록"], default="북마크")
    a = p.parse_args()
    single_flight("slrclub")
    batch = open_app("com.nullable.slrclub")
    batch += [step("tap_text", text=a.tab, optional=True), step("wait", ms=1000)]
    if a.board:
        batch += [step("tap_text", text=a.board), step("wait", ms=3000)]
    batch += verify_snapshot() + finish(a.home_at_end)
    emit("slrclub", batch, "목록 제목들을 구조로 읽어 보고, 글쓰기·댓글·추천 금지")
if __name__ == "__main__":
    main()
