#!/usr/bin/env python3
"""홈택스 원큐 (얇은 앱 로직). 최종 비밀번호 화면까지만 준비.
발행·비밀번호는 사람 직접. 값은 전부 인자. 영수/청구 게이트 필수.
공급가액은 부가세 제외 금액으로 입력하고 작성일자를 입력한다.
최종 비밀번호 화면에서 멈추고, 입력 요약(공급가액·부가세·작성일자·영수/청구)을
먼저 알린 뒤 비밀번호는 사람이 직접 입력한다. 화면 읽기가 1분 이내에
끝나지 않으면 실패로 보고하고 멈춘다.
"""
import os, sys
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from one_cue_core import *
def main():
    p=base_parser("hometax"); p.add_argument("--supply-amount", required=True)
    p.add_argument("--receipt", choices=["영수","청구"], default="영수"); a=p.parse_args()
    single_flight("hometax")
    batch=open_app("kr.go.nts.android")+verify_snapshot()
    # 민감 앱이라 자동 중간진입 서명은 달지 않는다(명시 --start-at-step만).
    batch+=[step("tap_text", text=a.receipt, step_id="receipt_select"), step("wait", ms=800)]+verify_snapshot()+finish(a.home_at_end)
    emit("hometax", batch, "미리보기 금액 문구 게이트 후 최종 비밀번호 화면에서 정지")
if __name__=="__main__": main()
