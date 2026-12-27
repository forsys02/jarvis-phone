#!/usr/bin/env python3
"""유튜브 원큐 (눈감고 귀열고 expect). 검색 결과 확인까지만.

실측 (2026-12-25 퀀텀6, anddea.youtube): 검색 아이콘 -> YouTube 검색
입력칸 -> search 제출 -> 결과 글자 "조회수" 감지. 자동완성 탭 금지."""
import os, sys
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from one_cue_core import *

def build(query=None, tab="홈", package="anddea.youtube"):
    steps = [open_expect(package, ["검색", "Shorts", "조회수", "취침 시간",
                                   "지우기"],
                         branches=[
        # 결과/입력 화면에서 시작하면 지우기(×)가 보인다. back으로
        # 홈으로 돌아온 뒤 본 동선을 탄다(2026-12-26 실측: 결과
        # 화면에서 검색 라벨을 누르면 "음성 검색"에 걸려 이탈한다).
        {"text": "지우기",
         "steps": [prog_step("back", ["검색", "Shorts"])]},
        # 자정 무렵 취침 시간 알림 시트가 홈을 가린다(2026-12-26
        # 스모크 실측). 다시 알림으로 미루고 홈 글자를 기다린다.
        {"text": "취침 시간",
         "steps": [tap_expect("다시 알림", ["검색", "Shorts"])]}])]
    if query:
        steps += [tap_expect("검색", ["YouTube 검색", "검색어 입력"],
                             exact=True, step_id="search_open",
                             when_package=package,
                             when_text=["Shorts", "구독"]),
                  search_expect(query, ["조회수"], target="YouTube 검색",
                                step_id="search_submit",
                                when_package=package,
                                when_text=["YouTube 검색"])]
    else:
        steps.append(tap_expect(tab, ["홈", "Shorts", "구독"],
                                step_id="tab_open", when_package=package,
                                when_text=["Shorts", "구독"]))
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
                 "결과 제목 보고 고른 뒤 재생, 구독·좋아요는 지시 있을 때만",
                 args=a)
if __name__ == "__main__": main()
