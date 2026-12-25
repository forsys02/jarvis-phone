#!/usr/bin/env python3
"""디시인사이드 원큐. 갤러리 검색·읽기까지만, 글쓰기·댓글·추천 금지.

실측 (2026-12-25 퀀텀6): 위쪽 갤러리 & 통합검색, 추천 갤러리 칩, 실북갤
순위, 추천 게시물 목록. 갤러리 이름은 인자로만 받는다.
"""
import os, sys
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from one_cue_core import *

def main():
    p = base_parser("dcinside")
    p.add_argument("--gallery", help="검색할 갤러리 이름 (인자)")
    a = p.parse_args()
    single_flight("dcinside")
    batch = open_app("com.dcinside.app.android")
    if a.gallery:
        batch += search_enter(a.gallery, search_label="갤러리 & 통합검색")
    batch += verify_snapshot() + finish(a.home_at_end)
    emit("dcinside", batch, "게시물 제목만 읽어 보고, 글쓰기·댓글 금지")
if __name__ == "__main__":
    main()
