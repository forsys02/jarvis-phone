#!/usr/bin/env python3
"""jetAudio 원큐 — 삼성뮤직 없는 기기의 셔플 폴백.

실측 (2026-12-25, 각 3회, ADB 구조 덤프 포함):
- 레드미12 열기+구조: 8.28/7.50/7.40초 (덤프만 4.33/3.62/3.48초), 전체 곡 목록 화면 유지
- 퀀텀6 열기+구조: 8.34/8.30/7.40초 (덤프만 4.37/4.07/3.48초)
병목은 덤프 왕복이라 중간 snapshot 없이 wait_text로 잇는다.
셔플 동선(2026-12-25 레드미12 1,344곡 PLAYING 실측):
서랍 "음악" 전체 곡 -> 옵션 더보기 -> "모두 셔플".
이미 전체 곡 화면이면 앞 단계는 optional로 건너뛴다.
재생 제어는 앱 라벨을 찾지 않고 media_* 한 단계가 제일 빠르다.
값은 전부 인자. 삭제·구매(Buy Plus 등) 라벨은 넣지 않는다.
"""
import os, sys
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from one_cue_core import *

MEDIA = {"play-pause": "media_play_pause", "play": "media_play",
         "pause": "media_pause", "next": "media_next", "prev": "media_previous",
         "stop": "media_stop"}

def main():
    p = base_parser("jetaudio")
    p.add_argument("--shuffle-all", action="store_true", help="모든 음악 셔플")
    p.add_argument("--control", choices=sorted(MEDIA), help="media_* 한 단계 제어")
    a = p.parse_args()
    single_flight("jetaudio")
    if a.control and not a.shuffle_all:
        emit("jetaudio", [step(MEDIA[a.control])], "media 제어 한 단계")
        return
    batch = open_app("com.jetappfactory.jetaudio")
    if a.shuffle_all:
        batch += [step("tap_text", text="음악", optional=True, step_id="music_list", when_package="com.jetappfactory.jetaudio", when_text=["음악"]),
                  step("wait", ms=800),
                  step("tap_text", text="옵션 더보기", optional=True),
                  step("tap_text", text="더보기", optional=True),
                  step("wait_text", text="모두 셔플", timeout_ms=5000),
                  step("tap_text", text="모두 셔플", step_id="shuffle_all", when_package="com.jetappfactory.jetaudio", when_text=["모두 셔플"]),
                  step("wait", ms=800)]
    if a.control:
        batch += [step(MEDIA[a.control])]
    batch += verify_snapshot() + finish(a.home_at_end)
    emit("jetaudio", batch, "셔플·재생 제어까지만, 삭제·구매 금지")

if __name__ == "__main__":
    main()
