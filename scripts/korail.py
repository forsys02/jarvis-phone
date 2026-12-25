#!/usr/bin/env python3
"""코레일톡 원큐. 열차 조회까지만, 예매·결제 버튼 금지.

실측 (2026-12-25 퀀텀6): 첫 화면 출발역/도착역/가는날/인원/좌석/열차 조회,
아래 탭 홈/이동·편의/여행/나의 티켓/전체메뉴. 위치 권한 팝업이 뜨면
「앱 사용 중에만 허용」을 누른다. 역 이름은 인자로만 받는다.
"""
import os, sys
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from one_cue_core import *

def main():
    p = base_parser("korail")
    p.add_argument("--from-station", dest="frm", help="출발역 (인자)")
    p.add_argument("--to-station", dest="to", help="도착역 (인자)")
    p.add_argument("--lookup", action="store_true", help="열차 조회까지 진행")
    a = p.parse_args()
    single_flight("korail")
    batch = open_app("com.korail.talk")
    batch += [step("tap_text", text="앱 사용 중에만 허용", optional=True),
              step("wait", ms=1200)]
    if a.frm:
        batch += [step("tap_text", text="출발역"), step("wait", ms=1000),
                  step("type", text=a.frm), step("key", key="enter"),
                  step("wait", ms=1500)]
    if a.to:
        batch += [step("tap_text", text="도착역"), step("wait", ms=1000),
                  step("type", text=a.to), step("key", key="enter"),
                  step("wait", ms=1500)]
    if a.lookup:
        batch += [step("tap_text", text="열차 조회"), step("wait", ms=4000)]
    batch += verify_snapshot() + finish(a.home_at_end)
    emit("korail", batch, "조회 결과 시간·열차만 보고하고 멈춤, 예매·결제 금지")
if __name__ == "__main__":
    main()
