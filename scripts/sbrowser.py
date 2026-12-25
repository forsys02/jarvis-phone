#!/usr/bin/env python3
"""삼성 브라우저 원큐. 주소 열기·읽어주기까지만.

실측 (2026-12-25 퀀텀6): 주소창 위, 아래 바 뒤로/앞으로/홈/읽어주기/
북마크/탭/도구. 주소는 인자로만 받는다.
"""
import os, sys
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from one_cue_core import *

def main():
    p = base_parser("sbrowser")
    p.add_argument("--url", help="열 주소 (인자)")
    p.add_argument("--read-aloud", action="store_true", help="읽어주기 버튼")
    a = p.parse_args()
    single_flight("sbrowser")
    batch = open_app("com.sec.android.app.sbrowser")
    if a.url:
        batch += [step("tap_text", text="주소"), step("wait", ms=800),
                  step("type", text=a.url), step("key", key="enter"),
                  step("wait", ms=3500)]
    if a.read_aloud:
        batch += [step("tap_text", text="읽어주기"), step("wait", ms=1500)]
    batch += verify_snapshot() + finish(a.home_at_end)
    emit("sbrowser", batch, "페이지 제목 구조로 확인 후 보고")
if __name__ == "__main__":
    main()
