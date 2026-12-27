#!/usr/bin/env python3
"""홈택스 전자세금계산서 연습 템플릿 (개인정보 없음).

최종 비밀번호 화면까지만 준비하고 발행은 사람이 직접 한다.
값은 환경변수로만 넣는다: BIZ_NO, SUPPLY_AMOUNT, SUPPLY_DATE.
연습 모드: 저장/발행 직전 취소 지점까지만 가고 되돌린다.
"""
import os, sys

BIZ_NO = os.environ.get("BIZ_NO", "<사업자번호>")
AMOUNT = os.environ.get("SUPPLY_AMOUNT", "<공급가액>")
DATE = os.environ.get("SUPPLY_DATE", "<공급일자 DD>")
PRACTICE = os.environ.get("PRACTICE", "1") == "1"

# 중간진입: (step_id, action, 설명, when_package, when_text). 폰이 현재
# 화면 서명으로 step을 판단해 가장 늦은 섹션에서 합류한다(resume_auto).
# 위험 단계(담기/발행 직전)는 서명 없이 명시 진입만.
STEPS = [
    ("login_check", "snapshot", "홈택스 로그인 상태 확인 (인증서 비밀번호는 사람 직접)", None, None),
    ("menu_open", "search", "전자세금계산서 작성 메뉴 진입", None, None),
    ("biz_input", "type", f"공급받는자 사업자번호 입력: {BIZ_NO}", None, None),
    ("amount_input", "type", f"공급가액 입력: {AMOUNT} (품명/수량 비움, 세액 자동계산 확인)", None, None),
    ("receipt_select", "tap", "영수/청구 선택 — 기본값 확인 후 미리보기 문구로 검증", None, None),
    ("date_input", "type", f"공급일자만 수정: {DATE} (작성일자 불가침)", None, None),
    ("preview_gate", "wait_text", "미리보기에서 합계·영수/청구 문구 검증 신호 확인", None, None),
    ("stop", "stop", "최종 비밀번호 화면에서 멈춤 — 발행은 사람 직접", None, None),
]  # 민감 앱: 자동 중간진입 서명 없음, step_id 명시 진입만

if __name__ == "__main__":
    mode = "연습(취소 지점까지)" if PRACTICE else "실전 준비(비밀번호 화면까지)"
    print(f"[{mode}] 거래처=<거래처> 합계=<공급가액+세액> 영수/청구=<선택> 공급일자={DATE}")
    for i, (sid, action, desc, pkg, when) in enumerate(STEPS, 1):
        print(f"B{i} {sid} {action}: {desc} when={pkg}/{when}")
    print("비밀번호를 입력해 주세요. (최종 검수·발행은 본인)")
