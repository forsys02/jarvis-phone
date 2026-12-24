#!/usr/bin/env python3
"""쿠팡 원큐 (얇은 앱 로직). 담기까지만, 결제 금지.
케이스: 검색 엔터 결과 확인, 전체선택+선택삭제 장바구니 비우기,
담기 시트 지연 시 재탭 없이 재관찰, 와우 전용 주의, 가격 변화 검증."""
import os, sys
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from one_cue_core import *
def main():
    p=base_parser("coupang"); p.add_argument("--query", required=True)
    p.add_argument("--qty", type=int, default=1); a=p.parse_args()
    single_flight("coupang")
    batch=open_app("com.coupang.mobile")+search_enter(a.query, results_hint="랭킹순")
    batch+=[step("tap_text", text="장바구니 담기"), step("wait", ms=1000)]+popup_branch()+verify_snapshot()+finish(a.home_at_end)
    emit("coupang", batch, "담김 문구·가격 검증 후 종료, 결제 금지")
if __name__=="__main__": main()
