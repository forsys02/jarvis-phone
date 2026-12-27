#!/usr/bin/env python3
"""코레일톡 원큐 (눈감고 귀열고 expect). 열차 조회까지만, 예매·결제 금지.

실측 (2026-12-25 퀀텀6): 첫 화면 출발역/도착역/가는날/열차 조회,
조회 결과 글자 "전체 열차"+"출발 빠른 순". 위치 권한 팝업이 뜨면
「앱 사용 중에만 허용」 분기. 역 이름은 인자로만 받는다."""
import os, sys
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from one_cue_core import *

def build(frm=None, to=None, lookup=False):
    steps = [open_expect("com.korail.talk", ["열차 조회", "전체 열차"], branches=[
        {"text": "전체 열차",
         "steps": [prog_step("back", ["열차 조회"])]},
        {"text": "앱 사용 중에만 허용",
         "steps": [tap_expect("앱 사용 중에만 허용", ["열차 조회"])]},
        {"text": "오늘 그만 보기",
         "steps": [tap_expect("오늘 그만 보기", ["열차 조회"])]},
        # 실측 2026-12-27: 「열차 지연 운행 안내」 공지 팝업이 첫 화면을
        # 가려 조회 expect가 타임아웃. 닫기만 눌러 홈으로 간다.
        {"text": "열차 지연 운행 안내",
         "steps": [tap_expect("닫기", ["열차 조회"])]},
    ])]
    # 역 변경 동선은 연습 미완이라 인자가 기본값과 다르면 checkpoint로
    # 멈추게 둔다(예상 밖 화면에서 뇌 판단). 조회만 expect로 굳혔다.
    if lookup:
        steps.append(tap_expect("열차 조회", ["전체 열차", "출발 빠른 순"],
                                timeout_ms=20000, step_id="lookup",
                                when_package="com.korail.talk",
                                when_text=["출발역", "도착역", "열차 조회"]))
    return steps

def main():
    p = base_parser("korail")
    p.add_argument("--from-station", dest="frm", help="출발역 (인자)")
    p.add_argument("--to-station", dest="to", help="도착역 (인자)")
    p.add_argument("--lookup", action="store_true", help="열차 조회까지 진행")
    a = p.parse_args()
    single_flight("korail")
    emit_program("korail", "코레일톡 열차 조회 (expect)",
                 build(a.frm, a.to, a.lookup),
                 "조회 결과만 보고 멈춤, 예매·결제 금지. 역 변경은 미연습",
                 args=a)
if __name__ == "__main__": main()
