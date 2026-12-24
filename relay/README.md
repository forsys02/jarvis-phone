# 자비스 폰 릴레이 (단계1)

기능 카탈로그: `GET /health`의 `capabilities`에 화면/시스템/루틴/page2 부스터 액션·payload·제한·속도 규칙·가드·미지원이 전부 들어 있다. 관제 Muse는 작업 전 이걸 읽는다.

현재 릴레이 버전 — 릴레이 **0.10.11** · 관제 공간 안내 **0.10.17** · 프로토콜 **1.0** (`versions.json` 원본, `tools/sync_versions.py` 전파. health로 공간 업데이트 버튼에 제공)

Muse ↔ 폰(APK) 사이 작업 큐. 폰이 밖으로 폴링하는 아웃바운드 방식이라
폰에 인바운드 포트를 열지 않는다. Python 표준 라이브러리만 쓴다.

릴레이는 공용 서버가 아니다. 각자 자기 Muse가 자기 VM의 홈 폴더 아래에
설치하고, 폰이 닿을 HTTPS URL을 준비한다. VM 교체 후에는 같은 데이터 파일로
다시 띄운다.

## 실행

```bash
RELAY_PORT=8787 RELAY_DATA=./relay_data.json python3 relay.py
```

| 환경변수 | 기본값 | 뜻 |
|---|---|---|
| `RELAY_HOST` | `127.0.0.1` | 바인드 주소 (외부 공개 시 리버스 프록시 뒤에 둘 것) |
| `RELAY_PORT` | `8787` | 포트 |
| `RELAY_DATA` | `relay_data.json` | JSON 영속 파일 (토큰은 해시만 저장) |
| `RELAY_PAIR_TTL` | `600` | 페어링 코드 유효 시간(초) |
| `RELAY_TASK_TTL` | `600` | 작업 기본 만료(초) |
| `RELAY_ADMIN_TOKEN` | (없음) | 설정 시 코드 발급에 이 Bearer 필요, 없으면 코드 발급은 루프백 전용 |
| `RELAY_RESULT_TTL` | `3600` | 완료 결과 보관 상한(초). Muse가 읽으면 즉시 삭제 |
| `RELAY_PUBLIC_URL` | (없음) | 공개 HTTPS 릴레이 주소 (pairing_link 기본값) |
| `RELAY_RENDEZVOUS_URL` | (없음) | 명시 랑데부 포인터 URL(내 도메인/GitHub Pages v1 옵션). 없으면 게시판 칸 주소가 기본값 |
| `RELAY_BOARD` | `1` | 랑데부 게시판(Firebase) 사용. `0`이면 끈다 |
| `RELAY_BOARD_URL` | nyangson-board RTDB | 게시판 데이터베이스 주소 |
| `RELAY_BOARD_API_KEY` | 내장 공개 키 | Firebase 웹 API 키(공개 식별자) |
| `RELAY_AUTOUPDATE` | `1` | 릴레이 자체 업데이트. `0`이면 끈다 |
| `RELAY_AUTOUPDATE_INTERVAL` | `21600` | 자동 업데이트 확인 주기(초) |
| `RELAY_AUTOUPDATE_INITIAL_DELAY` | `20` | 부팅 후 첫 확인까지(초) |
| `RELAY_UPDATE_MANIFEST_URL` | 공식 Pages MANIFEST | 자동 업데이트가 따를 MANIFEST |
| `RELAY_PROXY_FILE` | `~/.config/nyangson/proxy.env` | 프록시 자동 챙김 파일(600). bootstrap/keepalive가 에이전트 환경 프록시를 기록하고 릴레이 재시도가 먼저 읽는다. 값 로그 금지 |

## API

인증은 `Authorization: Bearer <token>` 헤더.

| 메서드/경로 | 주체 | 설명 |
|---|---|---|
| `GET /health` | - | 버전 구성요소·`online_devices`(연결된 폰 수, 최근 90초)·`paired_devices`·`offline_devices`·`pending_pairs`·`device_summary`(가장 최근 폰의 apk_version/accessibility_enabled/last_seen_at/hello_at, 기기명 없음)·`autoupdate`·`update_manifest_url`·`pairs`·`queued`·capabilities. 관제가 열 때+30초마다 다시 읽어 실시간 표시 |
| 폰 수 규칙 | - | '연결된 폰'은 `online_devices`만. `pairs`/`paired_devices`는 누적 기록이라 연결 수로 표시 금지. 만료된 미claim 코드는 집계 때 정리 |
| `POST /hello` | 폰 | 광고 패킷 `{apk_version, version_code, accessibility_enabled, desired_on, service_running}`. 업데이트 후 실행·앱 열기·활성화 버튼 터치·접근성 변경·서비스 시작 때 폰이 스스로 보낸다. 공개 프록시 허용목록에 기기 토큰 엔드포인트로 열 것(pair/new·status는 금지) |
| `GET /status` | 관리자 | 폰별 마지막 접속·온라인·보고된 앱 버전(`X-Nyangson-Version` 실제 설치 버전)·자동 업데이트 상태. 루프백 또는 RELAY_ADMIN_TOKEN 전용, 공개 금지 |
| `POST /pair/new {relay_url, rendezvous_url}` | Muse/공간 | `{pair_id, code, muse_token, expires_at, pairing_link, pairing_text}` 발급. 관리자 전용(루프백 또는 RELAY_ADMIN_TOKEN), 공개 금지. 사용자에게는 URL·코드 따로 주지 말고 pairing_link 하나를 탭 링크+복사 가능한 코드블록/복사 버튼으로 준다 |
| `POST /pair/claim` | 폰 | `{code, device}` → `{pair_id, device_token, device, rendezvous_url}`. 코드는 1회용·만료, 같은 IP 10분 10회 실패 시 429 |
| `POST /rendezvous/pointer {relay_url, pair_id?}` | Muse | 서명된 랑데부 포인터 JSON 발급 + 게시판 쪽지 동시 게시(같은 seq). 관리자 전용(루프백 또는 RELAY_ADMIN_TOKEN), 공개 금지 |
| `POST /rendezvous/publish {relay_url}` | Muse | 모든 페어링의 게시판 쪽지 재게시(keepalive용). 관리자 전용, 공개 금지. CLI는 `relay.py --publish-board <공개 주소>` |
| `POST /tasks` | Muse | 작업 등록. `idempotency_key` 같으면 같은 작업 반환(중복 실행 방지) |
| `GET /tasks/next?timeout=5` | 폰 | 다음 작업 롱폴링(최대 10초), 없으면 `204` |
| `POST /tasks/{id}/result` | 폰 | `{ok, result}` 결과 보고. 재보고는 멱등 |
| `GET /tasks/{id}?timeout=10` | Muse | 작업 상태/결과 롱폴링(조건변수, 짧게 폴링 금지). 완료 결과를 읽으면 릴레이에서 화면 내용 삭제 |
| `GET /checkpoints?timeout=10` · `GET /checkpoints/{id}?timeout=5` | Muse/폰 | 체크포인트·판단 롱폴링 |

작업 본문 예:

```json
{
  "action": "snapshot",
  "target_package": "com.example.app",
  "payload": {},
  "idempotency_key": "2026-12-23-snapshot-1",
  "ttl_seconds": 600
}
```

상태 전이: `queued → delivered → done|failed`, 만료 시 `expired`
(만료된 작업은 폰에 전달되지 않고 결과도 받지 않는다 — 늦은 실행 방지).

## 위험 가드 (단계1, 해제 불가)

- 허용 액션 전체는 `GET /health` capabilities 카탈로그 기준(화면+시스템+루틴)이다. 셸 등 그 외 액션은 `403`. `type` payload는 `{"value":"안녕"}`(선택 `target`/`label`/`hint`, `clear`)이며 비밀번호 칸·위험 라벨 칸은 `403`, 값 누락/2000자 초과는 `400`. `batch` steps는 최대 50·중첩 금지·observe=diff 기본, 단계마다 같은 가드 적용.
- `tap` 대상 라벨에 구매/결제/삭제/송금/이체/비밀번호/인증번호
  (영문 purchase/payment/delete/transfer/password 등 포함)가 있으면 `403`.
- `payload.is_password=true` 인 탭은 `403`.
- 가드를 푸는 플래그는 없다. 구매·결제·비밀번호는 항상 사용자가 직접 한다.

## 보안 메모

- `muse_token`/`device_token`/페어링 코드는 평문으로 저장하지 않는다(SHA-256 해시만).
- 토큰은 발급 응답에서 한 번만 보인다. 잃어버리면 새로 페어링한다.
- 외부에 열 때는 HTTPS 리버스 프록시 뒤에 두고, 릴레이 자체 포트는 닫는다.
- 단계1은 내용 암호화(E2E) 전 단계다. 민감 정보·비밀번호·토큰을
  작업 payload에 넣지 않는다.

- 주소 기본값은 퀵터널+랑데부 게시판이다(제작자 운영 Firebase, 서명·암호화 쪽지만 중계, 익명 계정 자기 칸만 쓰기). 내 서버 역터널/Cloudflare 네임드 터널 고정 주소는 도메인 있는 사람용 옵션(`tools/fixed_relay.py ensure` 부팅+1분), DDNS(DuckDNS)는 공인 인바운드+TLS 실측 시만. 설정·키는 홈 폴더에 둔다.
- VM이 교체돼 퀵터널 주소가 바뀌어도 게시판 쪽지가 새 주소를 알려줘 폰이 스스로 갈아탄다. 고정 주소 옵션을 쓰면 첫 keepalive가 커넥터를 다시 띄워 같은 주소가 살아난다. 공간 상태 카드에 health·게시판 게시 상태를 보여준다.
- E2E가 아니므로 릴레이 VM은 평문을 보고, 제3자 터널 제공자는 TLS 종료 지점에서 작업·결과를 볼 수 있다. 장기 사용은 VM에서 TLS가 종료되는 내 도메인 주소를 쓴다.
- 키워드 가드는 라벨 기반이라 아이콘·이미지 버튼과 다른 표현을 놓칠 수 있다. 승인 카드의 대상 앱·라벨 확인과 중지 버튼이 함께 있어야 한다.

## 테스트

```bash
python3 -m unittest test_relay -v
```

실제 HTTP 서버를 띄워 페어링→작업→결과 왕복, 멱등키, 코드 1회용,
위험 가드, 토큰 해시 저장을 검증한다.
- 루틴(0.3.0): `routine_create/list/delete/set_enabled/run` 작업과 시스템 액션
  (`wifi_on/off` 등, `youtube_play`, `notify`)을 허용한다. 루틴 단계는
  작성 시 검증(시각/요일/액션 허용목록/위험 단계 거부)한다.
- 체크포인트: 폰이 `POST /checkpoints`(device)로 snapshot+질문을 올리고,
  Muse가 `GET /checkpoints`로 보고 `POST /checkpoints/{id}/decision`
  (continue/branch/stop/ask_user)으로 답한다. 폰은 `GET /checkpoints/{id}`로
  판단을 받아 이어 실행한다. snapshot은 판단 후 릴레이에서 지운다.

## 고정 주소 옵션 — 도메인 있는 사람용 (릴레이 0.10.3)

기본값은 퀵터널+랑데부 게시판이라 고정 주소가 없어도 됩니다. 내 도메인이
있으면 아래처럼 고정 HTTPS 주소를 옵션으로 쓸 수 있고, VM이 교체돼도
홈 폴더에 남은 설정으로 첫 keepalive가 그 주소를 지금 VM에 다시 연결합니다.

```bash
# ① 내 서버가 있으면 (권장): 서버 nginx가 고정 도메인을 127.0.0.1:18787로 프록시
python3 tools/fixed_relay.py init --mode ssh-reverse \
    --fixed-url https://relay.example.com/phone-relay \
    --ssh-host server.example.com --ssh-user me --remote-port 18787

# ② 내 도메인+Cloudflare면: 네임드 터널 고정 호스트네임 (토큰은 파일로만)
python3 tools/fixed_relay.py init --mode cloudflare-named \
    --fixed-url https://relay.example.com \
    --cloudflare-token-file ~/.config/nyangson/cloudflare-token

# ③ DuckDNS는 공인 IP+포트포워딩+TLS가 실측될 때만
python3 tools/fixed_relay.py init --mode duckdns \
    --fixed-url https://me.duckdns.org \
    --duckdns-domain me --duckdns-token-file ~/.config/nyangson/duckdns-token

python3 tools/fixed_relay.py ensure   # 부팅 직후 + 1분 cron에서 반복
python3 tools/fixed_relay.py status
```

- `ensure`는 로컬 릴레이와 고정 주소 health를 실제로 확인하고, 고정 주소가
  안 닿을 때만 커넥터(역 SSH/네임드 터널)를 다시 띄우거나 DDNS 레코드를
  갱신한 뒤 health가 돌아올 때까지 기다립니다. 실패하면 실패로 보고합니다.
- DDNS 자체는 DNS 레코드만 바꿉니다. 인바운드 길이 없으면 이름만으로는
  닿지 않으므로, 그 경우 ①/②가 정답입니다.
- 설정(`~/.config/nyangson/fixed-relay.json`, 600)·SSH 키·토큰 파일은 홈
  폴더에 둡니다. VM 교체에도 남아 재페어링·링크 탭 없이 같은 주소가 삽니다.
- 퀵터널+게시판이 기본값입니다. 게시판 쪽지가 게시되지 않았으면
  그걸 남은 작업으로 표시합니다.

## 랑데부 게시판 (0.7.0 포인터, 게시판 기본값) — VM 리셋·주소 변경 자동 재연결

VM 교체로 프로세스가 사라졌다 다시 떠도 `relay_data.json`(홈 폴더)의 페어링은
살아 있습니다. 문제는 퀵터널 주소가 바뀌면 폰이 새 주소를 모른다는 점이라,
제작자 운영 Firebase 게시판(nyangson-board)에 쪽지를 붙여 해결합니다.

1. 페어링마다 릴레이가 익명 계정을 만들어 게시판 자기 칸
   (`pointers/<uid>`)을 차지합니다. 가입·도메인은 필요 없습니다. 규칙은
   공개 읽기, 쓰기는 자기 칸만, 쪽지는 4096자 이하 문자열입니다.
2. `POST /pair/new` 기본 rendezvous_url이 그 칸 주소라 pairing_link에
   포함돼 폰 자동 재연결이 켜집니다. 게시판이 닿지 않아도 페어링은
   성공합니다. 이미 페어링된 폰은 hello 응답의 rendezvous_url로 켜집니다.
3. 쪽지(v2)는 relay_url을 AES-256-GCM으로 암호화하고 HMAC 서명을 붙입니다.
   키는 device_token 해시에서 유도해 릴레이와 폰만 풀 수 있고, 게시판
   운영자도 릴레이 주소를 못 봅니다. 작업·결과 데이터는 게시판을 거치지
   않고 폰↔릴레이 직접 갑니다.
4. 게시 시점: 페어링 claim 후, 주소 변경 시 `POST /rendezvous/pointer`,
   릴레이 시작 시와 6시간마다 낡은 쪽지(하루 경과/주소 변경) 재게시,
   keepalive용 `POST /rendezvous/publish`·CLI `--publish-board`,
   `tools/fixed_relay.py ensure` 연동.
5. 폰은 폴링 연속 3회 실패 시(백오프 2→4→8→16→30초) 칸을 인증 헤더 없이
   읽어 서명·pair_id·seq 단조 증가·7일 신선도를 검증하고 복호화한 뒤,
   통과할 때만 주소만 교체합니다. 재페어링·탭 0번. 토큰 거부(401) 때도
   포인터로 주소가 실제로 바뀔 때만 계속합니다.
6. 옵션: 내 도메인 정적 파일·자기 GitHub Pages에 v1 포인터(평문 서명 JSON)를
   게시하는 기존 방식도 됩니다. `POST /pair/new {rendezvous_url}`나
   `RELAY_RENDEZVOUS_URL`로 명시하면 그 주소가 우선하고,
   `tools/rendezvous_pointer.py`로 파일을 발급해 올립니다. v1은 릴레이
   주소가 공개로 보이므로 게시판(v2)이 기본값입니다.
7. 데이터 파일 자체가 사라지면 재페어링이 필요합니다.

## page2 고급 부스터 액션 (0.10.1)

필요한 사람만 여는 선택 기능이다. `booster_status`(읽기 전용) 외에는
사용자가 냥손 앱 page2에서 "고급 부스터 허용"을 켠 경우에만 폰이 실행한다.
릴레이는 enqueue에서 화면 화이트리스트·페어링 코드 6자리·ADB 셸
화이트리스트(메타문자 거부)를 다시 검사한다. 루틴에는
`adb_pair`/`adb_shell`/`adb_grant_self`/`booster_open`을 예약할 수 없다.

| 액션 | payload | 설명 |
|---|---|---|
| `booster_status` | - | 개발자 옵션/무선디버깅/ADB 페어링·접속/자기 권한/Tailscale 설치·VPN·tailnet IP |
| `booster_open` | `{screen}` | device_info/developer/wireless_debug/vpn/tailscale_install/tailscale_app/tailscale_app_info |
| `adb_pair` | `{code}` | 사용자가 본 6자리. mDNS 포트 발견, 코드 저장 안 함 |
| `adb_connect` / `adb_grant_self` | - | 127.0.0.1 자기 adbd 접속 / WRITE_SECURE_SETTINGS 자기 부여 |
| `adb_shell` | `{command}` | 화이트리스트만 (id/getprop/settings/input 숫자 등) |
| `wireless_debug_on/off` | - | 권한 부여 후 직접 토글, 없으면 화면 열고 사람 게이트 |
| `tailscale_on/off` | - | 공개 자동화 인텐트 후 VPN 활성 검증 |

## 자체 업데이트·앱 버전 자동 확인

릴레이는 Muse가 신경 쓰지 않아도 최신으로 붙는다. 부팅 20초 뒤와
6시간마다 MANIFEST를 확인해, `relay_version`이 더 새것이고 프로토콜
메이저가 같으며 `relay_sha256` 검증·구문 검사·`relay.py --check` 실행
검사를 통과하고 작업 큐·체크포인트가 비었을 때만 백업
(`relay.py.bak-<옛버전>`) 후 원자 교체하고 스스로 재시작한다. 바쁘면
60초 뒤 재시도하고, 해시 불일치·프로토콜 메이저 변경·다운로드 실패면
옛 파일 그대로 두고 `health.autoupdate.last_result`에 이유를 남긴다.
배포본은 저장소 `docs/relay.py`이며 `tools/sync_versions.py`가
`relay/relay.py`에서 복사하고 해시를 MANIFEST에 기록한다(직접 수정 금지).
자동 업데이트가 없는 옛 릴레이(0.10.3 이하)는 한 줄로 끌어올린다:

```bash
curl -fsSL https://forsys02.github.io/jarvis-phone/bootstrap_relay.py -o /tmp/bootstrap_relay.py
python3 /tmp/bootstrap_relay.py --relay-url <현재 공개 릴레이 주소>
```

부트스트랩은 돌고 있는 relay.py를 찾아 해시·`--check` 검증 후 백업·교체·
같은 명령/환경으로 재시작하고, health `relay_version`이 MANIFEST와
일치할 때만 성공한다(실패 시 롤백, `relay_data.json`은 안 건드림).
설치·업데이트 완료 조건은 이 일치 실측 + 게시판 쪽지가 현재 공개 주소로
게시된 것(health.board·status 확인)이다. 고정 주소 옵션을 쓰면
`fixed_relay.py ensure`가 부팅+1분마다 도는 것까지 확인한다.

폰 앱 버전·접근성 상태는 냥손이 실행/활성화 터치/접근성 변경 때
`POST /hello` 광고 패킷으로 먼저 알리고, 폴링·결과·체크포인트·페어링
때도 실제 설치 versionName을 `X-Nyangson-Version` 헤더로 보고한다.
릴레이는 이를 마지막 접속·hello 시각과 함께 기록하고, 관제는 health
`device_summary`(상세는 관리자 `GET /status`)의 앱 버전을 MANIFEST
`apk_version`과 자동 대조해 옛것일 때만 다운로드 버튼을 펼친다
(설치 확인은 본인 직접). 옛 릴레이는 /hello가 없어 404를 주며,
냥손 활성화 버튼이 그 사실을 그대로 안내한다.

## 실측·프록시 주의 (2026-12-24)

- 주소 강제 변경 실측 완료: 레드미 APK 0.10.9(22)·릴레이 0.10.10, seq 10
  쪽지 게시 성공 직후 기존 터널을 끄자 폰이 탭 없이 새 주소로 갈아탔고
  기존 터널 종료→hello 약 13.7초, 온라인은 0으로 떨어지지 않았다.
- systemd 등 서비스 환경에는 에이전트 환경의 egress 프록시 자격이 없어
  게시판 게시가 URLError로 실패할 수 있다(실측: 서비스에 프록시를 넣자
  게시 성공). 릴레이 0.10.11부터 bootstrap/keepalive가 에이전트 환경
  프록시를 `~/.config/nyangson/proxy.env`(권한 600, 값 로그 금지)에
  기록하고, 게시판/자동업데이트 재시도는 그 파일→`/etc/environment`→
  직접 순으로 시도한다. keepalive cron에
  `bootstrap_relay.py --write-proxy-only`를 함께 걸면 자격 교체에도
  따라간다. `fixed_relay.py ensure`도 같은 파일을 기록한다.
