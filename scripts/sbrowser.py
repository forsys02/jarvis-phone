#!/usr/bin/env python3
"""삼성 브라우저 원큐 (눈감고 귀열고 expect). 주소 열기·읽어주기까지만.

실측 (2026-12-25 퀀텀6): 아래 바 뒤로/앞으로/홈/읽어주기/북마크/탭/도구.
주소는 인자로만 받는다."""
import os, sys
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from one_cue_core import *

def build(url=None, read_aloud=False):
    steps = [open_expect("com.sec.android.app.sbrowser",
                         ["홈", "북마크", "탭"])]
    if url:
        steps.append(search_expect(url, ["홈", "북마크"], timeout_ms=20000,
                                   step_id="open_url",
                                   when_package="com.sec.android.app.sbrowser",
                                   when_text=["홈", "북마크", "탭"]))
    if read_aloud:
        # 읽어주기는 현재 페이지가 목표 주소인지 서명으로 가릴 수 없어
        # 자동진입 서명 없이 step_id만(명시 진입만).
        steps.append(tap_expect("읽어주기", ["홈", "북마크"],
                                step_id="read_aloud"))
    return steps

def main():
    p = base_parser("sbrowser")
    p.add_argument("--url", help="열 주소 (인자)")
    p.add_argument("--read-aloud", action="store_true")
    a = p.parse_args()
    single_flight("sbrowser")
    emit_program("sbrowser", "삼성 브라우저 (expect)",
                 build(a.url, a.read_aloud), "페이지 제목 확인 후 보고",
                 args=a)
if __name__ == "__main__": main()
