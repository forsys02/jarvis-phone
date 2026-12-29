# 냥손PC

Rust 소형 트레이 MCP 서버. 설계는 ../DESIGN.md, 이슈 https://github.com/forsys02/jarvis-phone/issues/3

## 공간에서 설치 (기본 동선)

1. 냥손 관제 공간 「냥손PC 연결 · 토큰 등록」 아래 「새로 설치·재설치할
   때만」에서 「냥손PC exe 받기」로 개인화 exe를 받는다(1시간 안에 실행,
   공유 금지). 네트워크는 **직접 HTTPS 8989 1순위(출발지 서명+토큰)** — 같은 테일넷
   (100.64.0.0/10)과 루프백에서만 닿고 LAN으로는 열리지 않는다.
   공식 exe는 서명 MANIFEST의 pc_exe_sha256 검증을 통과한 것만 개인화된다.
2. PC에서 실행하면 비밀번호 입력 없이 바로 활성화되고 토큰이 클립보드에
   복사된다. 관제판 [PC 토큰 등록] 칸에 한 번 붙여넣으면 연결이 끝난다.
   설정 파일에는 토큰 해시만 저장된다.
3. 최초 설치 때 바탕화면에 「냥손PC」 바로가기가 바로 만들어진다.
   exe는 %LOCALAPPDATA%\pc-nyangson\pc-nyangson.exe로 복사돼
   바로가기가 그 설치본을 가리키므로, 다운로드 폴더를 지워도 된다.
   바로가기를 다시 만들려면 트레이 메뉴 「바탕화면 바로가기 만들기」
   또는 `pc-nyangson.exe --desktop-shortcut`.

## 소유자 전용 바인딩 (선택, 권장)

공간에서 전용 바인딩 테일넷 IP(쓸 쪽 Muse VM의 100.x 주소)를 넣으면
그 기기에서만 도구 호출이 된다. 토큰이 새도 그 기기가 아니면 403이고,
루프백·LAN·다른 테일넷 기기도 막힌다(/health만 루프백+바인딩 기기 허용).
LAN 허용과는 양립할 수 없다. 이미 설치된 PC에 바인딩 개인화 exe를 다시
실행하면 바인딩이 적용되고 토큰이 교체돼 옛 토큰은 무효가 되므로, 새
토큰을 관제판에 다시 한 번 등록한다. 토큰 갱신은 트레이 메뉴
「토큰 갱신 → 클립보드 복사」(새 토큰이 클립보드에 복사되니 관제판
[PC 토큰 등록] 칸에 붙여넣으면 된다. 복사 실패 시에만 token-once.txt로
전달, 등록 후 삭제) 또는 `--rotate-token`(서버 재시작 필요). 최초 실행·
바인딩 적용 때 생기는 토큰도 같은 방식으로 클립보드에 복사된다. 등록이
끝나면 클립보드를 다른 내용으로 덮어 토큰을 지우는 게 좋다.

최초 설치 비밀번호는 없다. exe 오버레이에는 네트워크·출발지 바인딩
설정만 심긴다.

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
- 트레이 메뉴: 일시정지/재개, LAN 허용(바인딩 중 잠김), 쓰기 허용,
  자동 실행, 바탕화면 바로가기 만들기, 토큰 갱신, 종료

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

- 서명 기반 바인딩(Ed25519)·테일스케일 노드키 대조 (지금은 출발지 IP 바인딩까지)
- PC GUI 도구 (UIA, pc_observe/pc_act_and_observe 이식)
- git 도구, 자동 시작 등록
- Windows 실기기에서 개인화 exe 첫 실행 확인
