#!/usr/bin/env python3
"""음악앱 통합 원큐 — 눈에 익는 한 줄 진입점.

속도 순서 (2026-12-25 실측, 앱 열기+ADB 구조 덤프 3회):
- media_* / media_shuffle_all 한 단계: 앱 안 열고 냥손이 실제 재생앱으로 처리 (제일 빠름)
- 삼성뮤직 열기+구조 7.23/7.29/8.57초, jetAudio 7.40~8.34초, HiBy 7.50~7.95초
  (덤프만 2.79~4.37초 — 병목은 앱이 아니라 구조 왕복)
그래서 기본은 한 단계 액션이고, 앱 동선(--player)은 검색·탭이 필요할 때만.
셔플은 media_shuffle_all: 삼성뮤직 고정 우선 -> jetAudio -> HiBy/AIMP/MIUI -> 직접 재생.
값은 전부 인자. 삭제·결제 금지.
"""
import os, sys
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from one_cue_core import *

MEDIA = {"play-pause": "media_play_pause", "play": "media_play",
         "pause": "media_pause", "next": "media_next", "prev": "media_previous",
         "stop": "media_stop", "ff": "media_fast_forward", "rew": "media_rewind",
         "vol-up": "media_volume_up", "vol-down": "media_volume_down",
         "mute": "media_volume_mute"}
PLAYERS = {"samsung": "com.sec.android.app.music",
           "jetaudio": "com.jetappfactory.jetaudio",
           "hiby": "com.hiby.music"}

def main():
    p = base_parser("music")
    p.add_argument("--shuffle-all", action="store_true", help="모든 음악 셔플 한 단계")
    p.add_argument("--control", choices=sorted(MEDIA), help="media_* 한 단계 제어")
    p.add_argument("--volume", type=int, help="볼륨 %% 0~100 한 단계")
    p.add_argument("--player", choices=sorted(PLAYERS),
                   help="앱 동선이 필요할 때만 여는 재생앱")
    p.add_argument("--query", help="--player samsung 검색어 (엔터 결과 확인)")
    a = p.parse_args()
    single_flight("music")
    batch = []
    if a.shuffle_all:
        batch += [step("media_shuffle_all")]
    if a.volume is not None:
        batch += [step("volume_set", percent=max(0, min(100, a.volume)))]
    if a.control:
        batch += [step(MEDIA[a.control])]
    if a.player:
        batch += open_app(PLAYERS[a.player])
        if a.query and a.player == "samsung":
            batch += search_enter(a.query, search_label="검색", package=PLAYERS[a.player])
        elif a.query and a.player == "hiby":
            batch += search_enter(a.query, search_label="Search", package=PLAYERS[a.player])
        batch += verify_snapshot()
    if not batch:
        p.error("--shuffle-all/--control/--volume/--player 중 하나는 필요")
    batch += finish(a.home_at_end)
    emit("music", batch, "셔플·재생 제어·검색까지만, 삭제·결제 금지")

if __name__ == "__main__":
    main()
