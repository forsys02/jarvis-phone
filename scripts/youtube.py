#!/usr/bin/env python3
"""유튜브 원큐. 검색 엔터 결과 확인·재생까지만.

실측 (2026-12-25 퀀텀6): 위쪽 검색 아이콘, 아래 탭 홈/Shorts/구독/알림/
내 페이지. 검색어는 인자. 자동완성 탭 금지, 엔터로 결과 확인 후 고른다.
"""
import os, sys
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from one_cue_core import *

def main():
    p = base_parser("youtube")
    p.add_argument("--query", help="검색어 (인자)")
    p.add_argument("--tab", choices=["홈", "Shorts", "구독", "알림"], default="홈")
    p.add_argument("--package", default="anddea.youtube",
                   help="유튜브 앱 패키지 (기본 anddea.youtube, 정식판은 com.google.android.youtube)")
    a = p.parse_args()
    single_flight("youtube")
    batch = open_app(a.package)
    if a.query:
        batch += search_enter(a.query, search_label="검색")
    else:
        batch += [step("tap_text", text=a.tab), step("wait", ms=2000)]
    batch += verify_snapshot() + finish(a.home_at_end)
    emit("youtube", batch, "결과 제목·길이를 보고 고른 뒤 재생, 구독·좋아요는 지시 있을 때만")
if __name__ == "__main__":
    main()
