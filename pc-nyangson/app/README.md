# 냥손PC 0.2.0

Rust 소형 트레이 MCP 서버. 설계는 ../DESIGN.md, 이슈 https://github.com/forsys02/jarvis-phone/issues/3

## 공간에서 설치 (기본 동선)

1. 냥손 관제 공간 「냥손PC 설치」에서 설치 비밀번호(8자 이상)를 정한다.
2. 네트워크를 고른다. **기본은 테일스케일 전용** — 같은 테일넷(100.64.0.0/10)과
   루프백에서만 닿는다. 집 LAN에서 바로 붙여야 할 때만 「LAN 허용」을 고른다.
3. 「비밀번호 심어진 냥손PC exe 받기」로 개인화 exe를 받는다(1시간 안에 실행,
   공유 금지). 공식 exe는 서명 MANIFEST의 pc_exe_sha256 검증을 통과한
   것만 개인화된다.
4. PC에서 실행하면 설치 비밀번호를 묻는다. 맞아야 활성화되고, 그때 고른
   네트워크 모드가 설정에 굳는다. 틀리거나 만료됐으면 서버를 열지 않는다.
5. 활성화 때 토큰이 한 번만 표시된다. 뮤즈 커넥터에 등록한다.
   설정 파일에는 토큰 해시만 저장된다.

비밀번호 원문은 exe에도 릴레이에도 저장되지 않는다. exe 오버레이에는
솔트+반복 SHA-256 해시와 네트워크 모드만 심긴다.

## 실행·설정

- Windows: pc-nyangson.exe 실행 → 트레이 아이콘, 서버 백그라운드 기동
- 설정: %APPDATA%\pc-nyangson\config.json
  - bind(기본 0.0.0.0:18790, 점유 시 18791·18792 자동 대체, 실제 포트는
    runtime.json에 기록)
  - network_mode: "tailscale"(기본) 또는 "lan", allow_lan은 lan일 때만 true
  - token_sha256, allow_write
- 인증: Authorization: Bearer <토큰>, 실패 401 + 감사 로그
- 출발지 제한: 테일넷/루프백만 허용, LAN 모드에서만 사설 LAN 추가 허용,
  그 외 403
- 트레이 메뉴: 일시정지/재개, 종료

## 도구

get_status, view_file, list_dir, find_by_name, grep_search (읽기)
write_to_file, run_command (쓰기 등급, allow_write=false면 거부)
삭제 등 위험 도구는 없음.

## 빌드·개인화

cargo build --release
Windows: cargo build --release --target x86_64-pc-windows-gnu
공식 배포본은 docs/pc-nyangson.exe, 해시는 서명 MANIFEST pc_exe_sha256.
수동 개인화: python3 ../tools/personalize_exe.py --exe pc-nyangson.exe
(기본 --network tailscale, LAN은 --network lan)

## 남은 것

- PC 고유번호 바인딩+활성화 코드 (설계 3.3, 지금은 비밀번호+만료까지)
- PC GUI 도구 (UIA, pc_observe/pc_act_and_observe 이식)
- git 도구, 자동 시작 등록
- Windows 실기기에서 개인화 exe 첫 실행 확인
