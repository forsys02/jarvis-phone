#!/usr/bin/env python3
"""디시인사이드 원큐 (눈감고 귀열고 expect). 갤러리 검색·읽기까지만.

실측 (2026-12-25 퀀텀6): 첫 화면 글자 "디시인사이드", 공지 팝업은
예외 루틴이 닫는다. 갤러리 이름은 인자로만 받는다."""
import os, sys
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from one_cue_core import *

def build(gallery=None):
    steps = [open_expect("com.dcinside.app.android", ["디시인사이드"],
                         branches=popup_branches("디시인사이드"))]
    if gallery:
        steps.append(tap_expect("갤러리 & 통합검색",
                                ["검색", "최근 검색"], timeout_ms=12000,
                                step_id="search_open",
                                when_package="com.dcinside.app.android",
                                when_text=["디시인사이드", "갤러리 & 통합검색"]))
        steps.append(search_expect(gallery, ["디시인사이드"],
                                   timeout_ms=15000, step_id="search_submit",
                                   when_package="com.dcinside.app.android",
                                   when_text=["최근 검색"]))
    return steps

def main():
    p = base_parser("dcinside")
    p.add_argument("--gallery", help="검색할 갤러리 이름 (인자)")
    a = p.parse_args()
    single_flight("dcinside")
    emit_program("dcinside", "디시인사이드 (expect)", build(a.gallery),
                 "게시물 제목만 읽어 보고, 글쓰기·댓글 금지", args=a)
if __name__ == "__main__": main()
