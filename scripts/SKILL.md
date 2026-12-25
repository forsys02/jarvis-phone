# 냥손 원큐 스킬 — 앱 이용 전에 받아 쓰기

앱을 만지기 전에 이 순서로 준비한다.

1. 카탈로그 확인: https://raw.githubusercontent.com/forsys02/jarvis-phone/main/scripts/catalog.json
2. 앱별 py 다운로드 (raw 링크):
   - 공통 코어: https://raw.githubusercontent.com/forsys02/jarvis-phone/main/scripts/one_cue_core.py
   - 쿠팡: https://raw.githubusercontent.com/forsys02/jarvis-phone/main/scripts/coupang.py
   - 컬리: https://raw.githubusercontent.com/forsys02/jarvis-phone/main/scripts/kurly.py
   - 카카오톡: https://raw.githubusercontent.com/forsys02/jarvis-phone/main/scripts/kakaotalk.py (+ kakao_notify.py)
   - 홈택스: https://raw.githubusercontent.com/forsys02/jarvis-phone/main/scripts/hometax.py
   - 뮤즈앱: https://raw.githubusercontent.com/forsys02/jarvis-phone/main/scripts/muse.py
   - SLR클럽: https://raw.githubusercontent.com/forsys02/jarvis-phone/main/scripts/slrclub.py
   - 유튜브: https://raw.githubusercontent.com/forsys02/jarvis-phone/main/scripts/youtube.py
   - 코레일톡: https://raw.githubusercontent.com/forsys02/jarvis-phone/main/scripts/korail.py
   - 삼성 브라우저: https://raw.githubusercontent.com/forsys02/jarvis-phone/main/scripts/sbrowser.py
   - 디시인사이드: https://raw.githubusercontent.com/forsys02/jarvis-phone/main/scripts/dcinside.py
3. 해시 검증: catalog.json의 sha256과 대조. 다르면 쓰지 말고 다시 받는다.
   한 번에: `python3 tools/fetch_script.py <id>`
4. dry-run으로 batch를 먼저 보고, 릴레이 batch 한 번으로 실행한다.

공통 규칙: 검색 엔터 결과 확인, 예외 분기, 홈 키 완료 시점만,
단일 비행, 구조+캡쳐 검증, 예상 밖이면 멈춤.
결제·삭제·발행·비밀번호는 어떤 py도 자동 실행하지 않는다.
시스템 권한 팝업은 묻지 말고 자동 허용한다: "앱 사용 중일 때만 허용"
(표기 변형 포함) 우선, 없을 때만 "허용". "이번만 허용"은 절대 누르지
않는다(팝업 재발). one_cue_core.choose_permission_allow /
permission_branch를 쓴다.
개인 값은 인자로만 넣고 파일에 쓰지 않는다.
