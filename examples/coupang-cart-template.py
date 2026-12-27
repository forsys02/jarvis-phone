#!/usr/bin/env python3
"""쿠팡 장바구니 연습 템플릿 (개인정보 없음).

담기/빼기/주문서 금액 확인까지만. 실제 결제·주문하기 금지.
목표는 구체화한 뒤(얼마나 필요한지 → 리뷰/평점/순위 → 장바구니) 담기만 한다.
"""
import os

QUERY = os.environ.get("QUERY", "<검색어>")
PRACTICE = os.environ.get("PRACTICE", "1") == "1"

# 중간진입: (step_id, action, 설명, when_package, when_text). 폰이 현재
# 화면 서명으로 step을 판단해 가장 늦은 섹션에서 합류한다(resume_auto).
# 위험 단계(담기/발행 직전)는 서명 없이 명시 진입만.
STEPS = [
    ("search_open", "search", f"검색: {QUERY}", "com.coupang.mobile", ["마이쿠팡", "검색"]),
    ("candidates", "snapshot", "후보 카드에서 가격·평점·리뷰 수 확인 (와우 전용 상품 주의)", "com.coupang.mobile", ["쿠팡 랭킹순", QUERY]),
    ("pick_product", "tap_best", "조건 맞는 상품 선택", "com.coupang.mobile", ["쿠팡 랭킹순", QUERY]),
    ("add_to_cart", "tap", "장바구니 담기 (가격·화면 변화로 검증, ok:true만 믿지 않기)", None, None),
    ("cart_check", "snapshot", "장바구니에서 담은 항목·금액 확인, 필요하면 빼기", "com.coupang.mobile", ["장바구니"]),
    ("stop", "stop", "주문서 금액 확인까지만 — 결제 버튼은 사람 직접", None, None),
]

if __name__ == "__main__":
    print(f"[{'연습' if PRACTICE else '실전'}] 쿠팡 장바구니: {QUERY}")
    for i, (sid, action, desc, pkg, when) in enumerate(STEPS, 1):
        print(f"C{i} {sid} {action}: {desc} when={pkg}/{when}")
