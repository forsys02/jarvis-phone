#!/usr/bin/env python3
"""쿠팡 장바구니 연습 템플릿 (개인정보 없음).

담기/빼기/주문서 금액 확인까지만. 실제 결제·주문하기 금지.
목표는 구체화한 뒤(얼마나 필요한지 → 리뷰/평점/순위 → 장바구니) 담기만 한다.
"""
import os

QUERY = os.environ.get("QUERY", "<검색어>")
PRACTICE = os.environ.get("PRACTICE", "1") == "1"

STEPS = [
    ("search", f"검색: {QUERY}"),
    ("snapshot", "후보 카드에서 가격·평점·리뷰 수 확인 (와우 전용 상품 주의)"),
    ("tap_best", "조건 맞는 상품 선택"),
    ("tap", "장바구니 담기 (가격·화면 변화로 검증, ok:true만 믿지 않기)"),
    ("snapshot", "장바구니에서 담은 항목·금액 확인, 필요하면 빼기"),
    ("stop", "주문서 금액 확인까지만 — 결제 버튼은 사람 직접"),
]

if __name__ == "__main__":
    print(f"[{'연습' if PRACTICE else '실전'}] 쿠팡 장바구니: {QUERY}")
    for i, (action, desc) in enumerate(STEPS, 1):
        print(f"C{i} {action}: {desc}")
