#!/usr/bin/env python3
"""삼성 뮤직 원큐. 재생버튼/파일찾기/검색/셔플 동선.

실측 (2026-12-25 퀀텀6, 열기+ADB 구조 덤프 3회): 7.23/7.29/8.57초,
덤프만 2.79/2.97/4.31초. 병목은 덤프 왕복이라 중간 snapshot 없이
wait_text 신호로 잇고, 재생 제어는 media_* 한 단계로 보낸다.
탭: 플레이리스트/곡/앨범/아티스트/폴더(+마이 뮤직·멜론), 검색, 다음.
셔플: 곡 탭 -> "셔플 재생" (2026-12-25 S23 FE PLAYING 실측).
값은 전부 인자. 예상 밖 화면(로그인·권한)이면 멈추고 보고,
권한 팝업은 공통 코어 규칙대로 앱 사용 중일 때만 허용 자동.
"""
import os, sys
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from one_cue_core import *

MEDIA = {"play": "media_play", "pause": "media_pause",
         "play-pause": "media_play_pause", "prev": "media_previous",
         "next": "media_next", "stop": "media_stop"}

def main():
    p = base_parser("samsung_music")
    p.add_argument("--tab", choices=["플레이리스트", "곡", "앨범", "아티스트", "폴더"], default="곡")
    p.add_argument("--query", help="곡 검색어 (인자)")
    p.add_argument("--shuffle-all", action="store_true", help="곡 탭 셔플 재생")
    p.add_argument("--control", choices=sorted(MEDIA), help="media_* 한 단계 제어")
    a = p.parse_args()
    single_flight("samsung_music")
    if a.control and not (a.query or a.shuffle_all):
        emit("samsung_music", [step(MEDIA[a.control])], "media 제어 한 단계")
        return
    batch = open_app("com.sec.android.app.music")
    if a.query:
        batch += search_enter(a.query, search_label="검색", package="com.sec.android.app.music")
    elif a.shuffle_all:
        batch += [step("tap_text", text="곡", step_id="songs_tab", when_package="com.sec.android.app.music", when_text=["플레이리스트", "곡", "앨범"]),
                  step("wait_text", text="셔플 재생", timeout_ms=8000),
                  step("tap_text", text="셔플 재생", step_id="shuffle_play", when_package="com.sec.android.app.music", when_text=["곡", "셔플 재생"]),
                  step("wait", ms=800)]
    else:
        batch += [step("tap_text", text=a.tab, step_id="tab_open", when_package="com.sec.android.app.music", when_text=["플레이리스트", "곡", "앨범"]),
                  step("wait_text", text=a.tab, timeout_ms=5000)]
    if a.control:
        batch += [step(MEDIA[a.control])]
    batch += verify_snapshot() + finish(a.home_at_end)
    emit("samsung_music", batch, "검색·셔플·재생 제어까지만, 삭제 금지")

if __name__ == "__main__":
    main()
