#!/usr/bin/env python3
"""뮤즈앱 원큐. 공간 열기·방송 시작/종료까지만.

실측 (2026-12-25 퀀텀6 1080x2340, com.facebook.aura):
- 사이드 패널(왼쪽 위 버튼)은 네이티브 노드라 공간 이름을 텍스트로 누른다.
- 공간 본문은 웹뷰라 접근성 노드에 버튼 글자가 안 나온다. 그래서 방송
  시작/종료는 좌표 비율로 누르고 스크린샷으로 ON AIR/대기 중을 검증한다.
- 방송 시작 버튼 실측 중심 (205,665)/1080x2340 = 비율 (0.190, 0.284).
  같은 자리가 방송 중에는 방송 종료 버튼이다 (토글).
- 공간 이름·슬러그는 인자로만 받는다. 개인 공간 이름 하드코딩 금지.
"""
import os, sys
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from one_cue_core import *

PKG = "com.facebook.aura"
# 방송 시작/종료 토글 버튼 중심 비율 (1080x2340 실측)
RADIO_TOGGLE = {"x_ratio": 0.190, "y_ratio": 0.284, "ref_w": 1080, "ref_h": 2340}

def main():
    p = base_parser("muse")
    p.add_argument("--space", help="사이드 패널에서 열 공간 이름 (인자)")
    p.add_argument("--radio", choices=["start", "stop"],
                   help="새벽 DJ 라디오 방송 시작/종료 (같은 자리 토글)")
    p.add_argument("--chat", action="store_true", help="기본 채팅 열기")
    a = p.parse_args()
    single_flight("muse")
    batch = open_app(PKG)
    batch += [step("tap_text", text="사이드 패널 열기", step_id="side_panel", when_package=PKG, when_text=["사이드 패널 열기"]), step("wait", ms=1200)]
    if a.chat:
        batch += [step("tap_text", text="기본 채팅", step_id="chat_open", when_package=PKG, when_text=["기본 채팅"]), step("wait", ms=2500)]
    elif a.space:
        batch += [step("tap_text", text=a.space, step_id="space_open", when_package=PKG, when_text=[a.space]), step("wait", ms=4000)]
    if a.radio:
        # 웹뷰 버튼이라 노드 없음: 좌표 비율 탭 + 캡쳐 검증이 한 쌍이다.
        batch += [step("tap", label="방송 시작/종료 토글", step_id="radio_toggle", **RADIO_TOGGLE),
                  step("wait", ms=6000), step("snapshot", observe="diff")]
    batch += verify_snapshot() + finish(a.home_at_end)
    emit("muse", batch,
         "방송이면 스크린샷으로 ON AIR(시작)/대기 중(종료) 확인 후 보고. "
         "이미 원하는 상태면 토글을 누르지 않는다")
if __name__ == "__main__":
    main()
