#!/usr/bin/env python3
"""컬리 원큐 (얇은 앱 로직). 담기까지만, 결제 금지.
케이스: 수량0/최소구매수량 팝업 확인 후 수량 조정 복귀,
함께 구매 시트, 검색어 삭제 버튼, 옵션 시트 검증."""
import os, sys
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from one_cue_core import *
def main():
    p=base_parser("kurly"); p.add_argument("--query", required=True)
    p.add_argument("--qty", type=int, default=1); a=p.parse_args()
    single_flight("kurly")
    batch=open_app("com.dbs.kurly.m2")+search_enter(a.query)
    batch+=[step("tap_text", text="담기"), step("wait", ms=1000)]+popup_branch()
    for _ in range(max(0,a.qty-1)): batch.append(step("tap_text", text="수량 더하기"))
    batch+=[step("tap_text", text="장바구니 담기")]+verify_snapshot()+finish(a.home_at_end)
    emit("kurly", batch, "담김 문구 검증, 결제 금지")
if __name__=="__main__": main()
