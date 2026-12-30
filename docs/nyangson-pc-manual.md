# 냥손PC 기초 매뉴얼 (AI 최초 접근 시 정독)

manual_version: 2026-12-30.1

## 핵심 수칙
1. 작업 전에 이 매뉴얼을 읽고, 쓰기 도구 호출에는 `ack_manual_version: "2026-12-30.1"`을 함께 보낸다. 없거나 구버전이면 서버가 실행을 거부한다.
2. 읽기 도구(get_status, view_file, list_dir, screenshot 등)는 게이트 없이 쓸 수 있다.
3. 구매·결제·삭제·송금·비밀번호 입력은 자동으로 실행하지 않는다.
4. 결과는 거짓 성공으로 표시하지 않는다. 실제 값(버전, 상태, 오류)으로 보고한다.
5. PC 절전(sleep_pc)은 사용자가 지시할 때만 한다. 깨우기는 폰 냥손의 wol_wake로 한다.
6. 토큰·비밀번호·개인정보를 출력·기록·공유하지 않는다.
7. 쓰기 등급이 꺼져 있으면(write_disabled) 우회하지 말고 사용자에게 알린다.
8. 일시정지(paused) 상태면 트레이에서 풀어야 하며, 임의로 재개하지 않는다.

## 경로 (최종 방식, 2026-12-29 실측, PC 0.4.x)
- PC 1순위는 exe 직접 HTTPS 서버 8989다. 출발지 서명 헤더(X-Nyangson-Origin, HMAC, 300초)와 Bearer 토큰이 둘 다 필요하다. 서명 없음+정상 토큰 403, 서명+무인증/틀린 토큰 401, 서명+정상 토큰 200 실측.
- 18790 테일넷은 바인딩된 출발지만 허용하며 direct 모드가 검사를 풀지 않는다.
- 릴레이(life 터널)는 모바일 롱폴링·폴백이다. 모바일 PC 우선 전체 경로는 아직 미완(토큰 저장 기초만)이다.
- 릴레이 주소는 자동 발견된다(0.4.x): 릴레이가 토큰 등록·주소 회전 때 현재 공개 주소+등록 토큰을 `relay_config_set`으로 exe에 푸시해 exe 옆 relay.json에 심고, 폴 루프가 미접속일 때만 1분마다 다시 읽고 접속 중에는 체크를 건너뛰어, 재시작 없이 붙는다. 사용자는 relay.json을 직접 수정하지 않는다. `get_status`의 relay_connected/relay_url_set/relay_config_source로 값을 확인한다.
- 트레이 아이콘: 다이렉트 파랑·테일스케일 보라·릴레이 녹색·끊김 주황, 툴팁/메뉴 글자 표시.

## 오류 복구
- manual_ack_required: get_manual을 먼저 호출해 최신 버전을 확인한다.
- bound peer only: 허용된 피어 주소가 아니다. 우회하지 말고 사용자에게 알린다.
- pc_unreachable/407: PC가 아니라 프록시 길목 문제일 수 있다. PC 상태와 구분해 보고한다.

## 병렬 작업 (사용자 동작과 무관)
- 엑셀 수정·브라우저 작업처럼 사용자 커서·포커스를 건드리지 않아야 하는 GUI 작업은 bg_status로 애드온(CUA Driver 고정 버전) 설치를 확인하고, bg_tools로 도구 목록을 본 뒤, bg_call로 background 강제 실행한다.
- bg_call 결과의 delivery_mode 실제값과 커서·포그라운드 창 불변 여부를 값으로 보고한다. foreground로 떨어져 ok=false면 성공으로 말하지 말고, foreground 전환은 사용자 확인 후에만 한다.
- pc_click/pc_type/pc_key는 사용자 커서·포커스를 공유하므로 병렬 작업에 쓰지 않는다.

## 폼 입력 속도 규칙
- 폼은 관찰 1회로 칸 전부를 파악해 한 배치로 채운다. 칸마다 클릭·입력·관찰을 반복하지 않는다.
- PC: cua_observe/bg 관찰 1회 → cua_act steps 또는 bg_call run_steps 한 배치로 전부 입력 → 검증 관찰 끝나고 1회.
- 폰: snapshot 1회로 칸 전부 파악 → type 전부 한 배치 → IME 전환은 폼당 1회 → 검증 dump 끝나고 1회.
- 실측: PC 등록폼 2.7초, 회원가입 10칸 4.7초.

## 스크립트 재사용 규칙 (DB SSOT)
- 모든 반복 업무는 1회성 스크립트를 만들고 버리지 않는다. 중앙 SQLite DB(`C:\srt\data\scripts_registry.db`, 미러 `C:\srt\data\scripts_catalog.json`)를 단일 진실 원천으로 삼는다.
- 표준 4단계 루프: ① 작업 전 `script_find`로 기존 스크립트 조회 → ② 있으면 `script_run`으로 재사용·개선 → ③ 없을 때만 `C:\srt\scripts\reusable\<카테고리>\`에 작성 후 `script_register`로 DB 등록 → ④ 실행 중 발견한 함정은 `trap_found`와 `CMD_MISTAKES.md`에 기록한다.
- 루트 `C:\srt\_*.py`나 `C:\srt\temp\*.py`에 1회성 스크립트를 남기지 않는다. 진짜 1회성 실험은 `C:\srt\temp\scratch\`에 두고, 2회 이상 쓸 가치가 있으면 정식 등록한다.
