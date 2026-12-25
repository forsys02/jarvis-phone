#!/usr/bin/env python3
"""유튜브 원큐 (눈감고 귀열고 expect). 검색 결과 확인까지만.

실측 (2026-12-25 퀀텀6, anddea.youtube): 검색 아이콘 -> YouTube 검색
입력칸 -> search 제출 -> 결과 글자 "조회수" 감지. 자동완성 탭 금지."""
import os, sys
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from one_cue_core import *

def build(query=None, tab="홈", package="anddea.youtube"):
    steps = [open_expect(package, ["검색", "Shorts", "조회수"], branches=[
        {"text": "조회수",
         "steps": [prog_step("back", ["검색", "Shorts"])]}])]
    if query:
        steps += [tap_expect("검색", ["YouTube 검색", "검색어 입력"]),
                  search_expect(query, ["조회수"], target="YouTube 검색")]
    else:
        steps.append(tap_expect(tab, ["홈", "Shorts", "구독"]))
    return steps

def main():
    p = base_parser("youtube")
    p.add_argument("--query", help="검색어 (인자)")
    p.add_argument("--tab", choices=["홈", "Shorts", "구독", "알림"], default="홈")
    p.add_argument("--package", default="anddea.youtube")
    a = p.parse_args()
    single_flight("youtube")
    emit_program("youtube", "유튜브 검색 (expect)",
                 build(a.query, a.tab, a.package),
                 "결과 제목 보고 고른 뒤 재생, 구독·좋아요는 지시 있을 때만")
if __name__ == "__main__": main()
