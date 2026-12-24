# 냥손 스크립트/스킬 카탈로그 — 링크로 받아 쓰세요

**원칙: 스크립트는 파일로 주고받지 않고 GitHub에 올려 링크로 받아 쓴다.**
관제 Muse는 폰 작업 전에 이 카탈로그를 먼저 체크하고, 이미 있는 스크립트/스킬은
raw 링크로 내려받아 `catalog.json`의 sha256과 대조한 뒤 쓴다. 없는 작업만 새로 만들고,
새로 만든 스크립트는 개인정보·비밀 하드코딩 없이 여기에 등록해 다음 사람이 링크로 쓰게 한다.

- 기계용 카탈로그: https://raw.githubusercontent.com/forsys02/jarvis-phone/main/scripts/catalog.json
- 사람용 목록: https://github.com/forsys02/jarvis-phone/tree/main/scripts

| id | 용도 | 링크 | sha256 앞자리 |
|---|---|---|---|
| `kakao_notify` | 카카오톡 자기계정 알림/요약/끝말잇기 | [raw](https://raw.githubusercontent.com/forsys02/jarvis-phone/main/scripts/kakao_notify.py) · [보기](https://github.com/forsys02/jarvis-phone/blob/main/scripts/kakao_notify.py) | `ca5eae30c9a60710…` |
| `hometax-tax-invoice-template` | 홈택스 전자세금계산서 연습 템플릿 | [raw](https://raw.githubusercontent.com/forsys02/jarvis-phone/main/examples/hometax-tax-invoice-template.py) · [보기](https://github.com/forsys02/jarvis-phone/blob/main/examples/hometax-tax-invoice-template.py) | `071a8f34db9ee456…` |
| `coupang-cart-template` | 쿠팡 장바구니 연습 템플릿 | [raw](https://raw.githubusercontent.com/forsys02/jarvis-phone/main/examples/coupang-cart-template.py) · [보기](https://github.com/forsys02/jarvis-phone/blob/main/examples/coupang-cart-template.py) | `636d23faccca6490…` |

## 사용법·안전 가드

- `kakao_notify`: python3 kakao_notify.py --dry-run --friend-name '<방 제목>' --message '<문구>' — 방 제목 정확 일치 게이트 후에만 전송, 전송 말풍선 검증, IME 무변경. 친구·방·기기 값은 인자로만 넣고 하드코딩 금지
- `hometax-tax-invoice-template`: 템플릿을 읽고 자기 값은 인자/환경변수로만 넣어 실행 — 최종 비밀번호 화면까지만 준비, 발행·비밀번호는 사람 직접
- `coupang-cart-template`: 템플릿을 읽고 자기 값은 인자/환경변수로만 넣어 실행 — 담기/확인까지만, 실제 결제 금지

구매·결제·삭제·송금·비밀번호·인증번호는 어떤 스크립트도 자동 실행하지 않는다.
자기 값(방 이름·기기·금액·계정)은 실행 시 인자/환경변수로만 넣고 저장소에 커밋하지 않는다.
카탈로그 해시 검증: `python3 tools/check_scripts_catalog.py`
