#!/usr/bin/env python3
"""쿠팡플레이 원큐. 재생버튼/파일찾기/검색 동선.

실측 (2026-12-25 퀀텀6 1080x2340): 홈/검색/프로필 하단 탭, 이어보기,
검색→첫 포스터→재생하기→PLAYING 실전 검증.
값은 전부 인자. 예상 밖 화면(로그인·권한)이면 멈추고 보고,
권한 팝업은 공통 코어 규칙대로 앱 사용 중일 때만 허용 자동.

안 됐던 부분 기록 (2026-12-25 실전):
- ADB_INPUT_TEXT로 공백 포함 제목을 보내면 셸에서 쪼개져 입력 실패.
  ADB 실행 경로는 ADB_INPUT_B64(base64)로 보내고, 입력 후 IME 복원.
- IME 복원 직후 엔터는 키보드가 닫혀 검색이 안 된다.
  검색칸을 다시 탭해 포커스를 준 뒤 엔터해야 결과 화면으로 간다.
- 검색 결과 포스터는 노드에 작품명이 없다(신규/영화 배지만 있음).
  첫 포스터는 좌표 비율 탭 + 캡쳐로 작품명 확인이 한 쌍이다.
- 작품 페이지 재생 버튼 라벨은 "재생하기". 탭 후 media_session
  PlaybackState PLAYING + position 증가로 검증한다.
- 볼륨은 STREAM_MUSIC index 기준(퀀텀6 Max 15, 80%=12).
"""
import os, sys
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from one_cue_core import *

# 검색 결과 첫 포스터 중심 비율 (1080x2340 실측 200,800)
FIRST_POSTER = {"x_ratio": 0.185, "y_ratio": 0.342}

def main():
    p = base_parser("coupang_play")
    p.add_argument("--query", help="작품 검색어 (인자)")
    p.add_argument("--resume", action="store_true", help="이어보기")
    p.add_argument("--play", action="store_true",
                   help="검색 첫 결과 포스터→재생하기까지")
    a = p.parse_args()
    single_flight("coupang_play")
    batch = open_app("com.coupang.mobile.play")
    if a.query:
        batch += search_enter(a.query, search_label="검색",
                              results_hint="TV & 영화", package="com.coupang.mobile.play")
        if a.play:
            batch += [step("tap", label="검색 첫 포스터", step_id="first_poster", **FIRST_POSTER),
                      step("wait", ms=4000),
                      step("tap_text", text="재생하기", step_id="play", when_package="com.coupang.mobile.play", when_text=["재생하기"]),
                      step("wait", ms=6000)]
    elif a.resume:
        batch += [step("tap_text", text="이어보기", step_id="resume_watch", when_package="com.coupang.mobile.play", when_text=["이어보기", "검색"]), step("wait", ms=2000)]
    batch += verify_snapshot() + finish(a.home_at_end)
    emit("coupang_play", batch,
         "검색·이어보기·재생까지만, 결제 금지. 재생이면 캡쳐로 작품명 확인, "
         "media_session PLAYING+position으로 검증 후 보고")
if __name__ == "__main__":
    main()
