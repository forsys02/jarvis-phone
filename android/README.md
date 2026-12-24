# 냥손 (Nyangson) 0.10.9 — 자비스 폰 단계1

설계: `~/workspace/proactivity/jarvis-phone-only-design-20261223.md` 단계1
(페어링 + snapshot + 승인된 탭/직접입력/검색한큐/두번째큐/스크롤/배치 + 시스템/루틴 + page2 부스터). page2 내장 ADB 의존성(libadb-android/spake2/BouncyCastle 최소 부분)은 빌드 시 버전+SHA-256 고정으로 내려받아 검증한다(저장소 미포함). Java 단일 패키지
`com.binu.nyangson`, Gradle 없이 수동 빌드.

## 빌드

```sh
./build.sh   # 출력: ../dist/nyangson-0.10.9.apk + ../docs/ 복사 + MANIFEST sha256 갱신
```

- SDK `~/android-tools/sdk` (build-tools 36, platforms android-37.0), JDK `~/android-tools/jdk`
- 파이프라인: aapt2 → javac → d8 → zipalign → apksigner
- keystore가 없으면 `nyangson.keystore`를 생성한다. **스크립트 기본 비밀번호
  (`nyangson-dev`)는 실제 비밀이 아니다** — 사이드로드 개발용이다. 정식 배포
  전에는 자기 키스토어와 비밀번호로 교체하고, 키 분실 = 업데이트 불가이므로
  백업할 것. `NYANGSON_KS_PASS` 환경변수로 덮을 수 있다.

## 구성

| 파일 | 역할 |
|---|---|
| `MainActivity` | 온보딩 체크리스트+접근성 마법사(1단계 켜보기→2단계 앱 정보 ⋮ 제한된 설정 허용→3단계 다시 열기, 자동 ✅ 감지), 맨 위 [▶ 냥손 활성화 · 관제에 알리기] 터치 활성화(서비스 시작+광고 패킷), 앱 열기 즉시 광고 패킷, 한 번에 페어링 링크, 연결/중지, 상태 표시 |
| `Hello` | 광고 패킷: 실행/활성화 터치/접근성 변경/서비스 시작 때 `POST /hello`로 버전·접근성 상태를 관제에 먼저 알림 |
| `HandService` | AccessibilityService. snapshot(full/compact/touchable/diff/summary, 최대 200노드 우선순위 절단, 비밀번호 마스킹, generation/hash), tap_text/tap_xy, type_text(키보드 무관 ACTION_SET_TEXT 직접입력), search_text(잔제 교체+IME 엔터 한큐), tap_best/scroll_find_tap(폰 안 후보 점수), scroll, deep_link, back/home, open_app, wait/wait_text/wait_package(이벤트 대기) |
| `JobExecutor` | 릴레이 액션(화면+시스템+루틴, 전체 목록은 health capabilities)을 내부 steps로 변환·실행. batch 최대 50단계·observe=diff·expect/if_package, 창 가드, 만료 검사, 단계별 elapsed_ms |
| `RelayService` | 포그라운드 서비스+상시 알림(중지 버튼), 폴링 루프, 시작·접근성 변경·5분마다 광고 패킷 재전송 |
| `Booster`/`AdbManager`/`BoosterReceiver` | page2 고급 부스터(필요한 사람만): 상태 감지, 설정/Tailscale 화면 이동, 무선디버깅 페어링(알림 RemoteInput 코드 입력, mDNS 포트 발견), 내장 ADB(127.0.0.1 전용, AndroidKeyStore 키, 화이트리스트 셸), 자기 권한 부여, 재부팅 복구, Tailscale 인텐트 켜기/끄기+검증. 릴레이 액션은 앱 허용 게이트 |
| `RelayClient` | 아웃바운드 HTTP 클라이언트. 페어링 claim, Bearer 롱폴링, 결과 POST (org.json) |

## 안전 가드 (풀 수 없게 고정)

- 위험 텍스트(구매/결제/삭제/송금/비밀번호/인증번호/이체/출금/주문하기 등)는
  tap_text 요청 자체와 매칭된 노드, tap_xy 좌표 아래 노드까지 검사해 거부.
  `allow_dangerous` 같은 우회 스위치 없음.
- 비밀번호 칸은 snapshot에서 `***`로 마스킹, 텍스트 검색 대상에서도 제외.
- 창 가드: 작업에 `target_package`가 있으면 현재 앱이 일치해야 한다.
  사용자가 앱을 바꾸면 즉시 중단.
- 릴레이로 받는 액션 전체·payload·제한은 `GET /health` capabilities 카탈로그가 기준이다(화면+시스템+루틴). `type`은 키보드 무관 직접입력, `payload.value` 최대 2000자. `batch`는 steps 최대 50·중첩 금지·snapshot 최대 2·observe=diff 기본·expect 신호, 실패 지점 정지.
- 단계1 제외: 스크린샷(canTakeScreenshot 없음), ADB, 음성.

## 릴레이 규약 (relay/relay.py와 동일)

폰은 밖으로만 연결한다(인바운드 포트 없음). 릴레이 주소는 앱에서 입력.
페어링 코드는 1회용이라 저장하지 않고, claim으로 받은 `device_token`만
SharedPreferences에 저장한다. 이후 요청은 전부 Bearer 인증이다.

```
POST {relay}/pair/claim   {"code":"123456", "device":"<제조사 모델명>"}
  -> {"pair_id":..., "device_token":..., "device":...}
GET  {relay}/tasks/next?timeout=5   Authorization: Bearer <device_token>
  -> 204                              작업 없음 (250ms 뒤 재폴링, 백오프)
  -> {"id":..., "action":"<health capabilities 카탈로그의 액션>", "payload":{...},
      "target_package":"com.example"(선택), "allowed_actions":[...],
      "expires_at":epoch_seconds, ...}
POST {relay}/tasks/{id}/result      Authorization: Bearer <device_token>
  {"ok":true, "result":{...}}  또는  {"ok":false, "error":"...", "result":{"error":"...", ...}}
```

작업 변환(APK 내부): 릴레이는 `steps` 배열을 검증하지 않으므로 받지 않고,
단일 액션을 steps 1개로 바꾼다.

| 릴레이 task | 내부 step |
|---|---|
| `action:"snapshot"` | `{"action":"snapshot"}` |
| `action:"tap"`, `payload.label`/`text`/`target`/`content_description` | `{"action":"tap_text","text":라벨,"exact":payload.exact}` |
| `action:"tap"`, `payload.x`/`payload.y` | `{"action":"tap_xy","x":x,"y":y}` |

`expires_at`은 릴레이 epoch 초를 내부 epoch ms로 바꿔 만료를 검사한다.
결과 `result.steps[]`에 단계별 결과가, 실패 시 `result.error`에 사유가 들어간다
(예: `SecurityException: danger_guard: 결제`, `guard_mismatch: ...`).
기기 토큰이 401로 거부되면 폴링을 멈추고 새 페어링 코드를 요구한다.

주의: `usesCleartextTraffic=true`라 http 릴레이도 붙는다(LAN 테스트용).
실사용 릴레이는 https를 쓸 것.

## 설치 후 순서 (사용자)

1. APK 설치 → "알 수 없는 앱 설치 허용"
2. 냥손 실행 → 접근성 마법사 1단계 접근성에서 냥손 켜보기(“제한된 설정” 팝업 정상) → 2단계 앱 정보 바로 열기 ⋮ 제한된 설정 허용 → 3단계 접근성 다시 열어 켜기 → 배터리 예외 → 페어링
3. 접근성 켜짐 ✅ 확인 후 배터리 최적화 예외
4. 마지막에 한 번에 연결 링크 탭/복사 버튼으로 페어링 (URL·코드 따로 입력 없음, 코드는 저장 안 함)
5. 이후 안 쳐다봐도 됨. 중지는 앱 버튼 또는 상시 알림의 중지 버튼.
| `RoutineStore`/`RoutineScheduler`/`RoutineReceiver` | 루틴 폰 저장, AlarmManager 예약(정확 알람 폴백 표시), 재부팅·시간대 복구, 감사 로그 |
| `RoutineManager` | routine_create/list/delete/set_enabled/run 처리, 예시 루틴(08:00 와이파이 끄기, 09:00 오늘자 뉴스공장) |
| `SystemActions` | wifi/bluetooth(패널+접근성 검증)/dnd/volume/brightness/flashlight/youtube_play/notify |

### 설치 모드 허가증 (0.6.0)

설치 중 냥손↔설정↔앱 정보를 오갈 때 창 가드에 막히지 않도록, 사용자가 냥손 앱에서 직접 **“설치 도움 시작 (10분)”**을 누른 경우에만 10분짜리 허가증이 발급됩니다. 릴레이/Muse가 임의로 켤 수 없습니다.

- 완화되는 것은 허용 패키지(냥손·설정·설치 프로그램·Play 스토어·브라우저 등) 전이 안의 창 가드뿐입니다.
- snapshot은 요약·마스킹 모드(입력값 제외, 비밀번호 desc/hint까지 마스킹, 최대 30회·1초 간격)로만 받습니다. 허용 목록 밖 앱은 전체 화면 없이 패키지만 보고하고 멈춥니다.
- 입력·좌표 탭은 설치 모드에서 금지되고, 탭은 정확한 허용 라벨(다음/계속/완료/열기/확인/닫기)만 됩니다.
- 구매·결제·삭제·송금·비밀번호 위험 가드는 설치 모드에서도 그대로 고정됩니다. 제한된 설정 허용·설치 확인·지문/PIN은 본인이 직접 누릅니다.
- 만료·상한 도달·사용자 중지 시 자동 폐기되고, 상시 알림과 앱 상태에 남은 시간이 표시됩니다.

### 랑데부 게시판 — VM 리셋·주소 변경 자동 재연결 (0.7.0, 게시판 기본값)

VM이 교체되거나 무료 퀵터널 주소가 바뀌면 폰은 옛 주소만 두드리게 됩니다.
랑데부 포인터는 그때 재페어링·탭 없이 스스로 갈아타는 장치입니다.

- 기본값은 제작자 운영 Firebase 게시판입니다. 랑데부 게시판은 제작자가 운영하는 Firebase RTDB(nyangson-board)입니다. 서명+AES-GCM 암호화된 주소 쪽지만 중계하고 작업·결과 데이터는 폰과 릴레이가 직접 주고받으며, 쪽지는 암호문이라 게시판 운영자도 릴레이 주소를 볼 수 없습니다. 페어링마다 익명 계정을 만들어 자기 칸에만 쓰므로 가입·도메인·결제가 필요 없습니다. 게시판이 닿지 않아도 페어링 자체는 성공하고, RELAY_BOARD=0으로 끌 수 있습니다.
  릴레이가 페어링마다 익명 계정 칸을 만들고, 현재 릴레이 주소를
  AES-GCM으로 암호화한 쪽지(pair_id·seq·발급 시각·HMAC 서명 포함)를
  게시합니다. 내 도메인 정적 파일/GitHub Pages에 v1 평문 서명 JSON을
  게시하는 방식도 옵션으로 남아 있습니다.
- `POST /pair/new`가 기본으로 게시판 칸을 만들어 페어링 링크에
  `rendezvous` 주소로 넣습니다. `rendezvous_url`을 명시하거나
  `RELAY_RENDEZVOUS_URL`을 설정하면 그 고정 포인터를 존중합니다.
  이미 페어링된 폰은 hello 응답의 `rendezvous_url`을 저장해
  재페어링 없이 게시판으로 마이그레이션됩니다.
  이미 페어링된 폰은 `nyangson://rendezvous?pointer=<고정 주소>` 링크 탭이나
  냥손의 “복사한 랑데부 주소로 자동 재연결 켜기” 버튼으로 재페어링 없이 켭니다.
- 폰 폴링이 연속 3회 실패하면(백오프 2→4→8→16→30초) 냥손이 고정 주소를
  인증 헤더 없이 읽어 서명·pair_id·seq 단조 증가·7일 신선도를 검증하고,
  통과할 때만 릴레이 주소만 교체합니다. 기기 토큰은 `relay_data.json`에
  살아 있어 그대로 씁니다. 검증 실패 시 주소는 바꾸지 않습니다.
- 서명 키는 SHA-256(device_token)이고 암호 키도 거기서 유도합니다.
  게시판 칸은 익명 계정 본인만 쓸 수 있고, 남이 쪽지를 덮어써도
  서명·복호화가 실패해 폰은 주소를 바꾸지 않습니다. v1 파일 포인터는
  릴레이 주소가 보이므로 주소 자체를 비밀로 취급하지 마세요.
- 게시 시점: 릴레이 시작 시(공개 주소를 알 때), claim 완료 후,
  주소 변경 시 `POST /rendezvous/pointer`(게시판에도 함께 게시),
  그리고 하루 1회 자동 재게시(신선도 7일). keepalive에서는
  `POST /rendezvous/publish`나 `relay.py --publish-board <주소>`를
  부르면 낡은 쪽지만 다시 게시합니다. v1 파일 포인터는
  `tools/rendezvous_pointer.py`로 발급해 고정 주소에 게시합니다.
- 한계: `relay_data.json` 자체가 사라지면 토큰이 죽어 재페어링이 필요합니다.
  데이터 파일은 홈 폴더에 두고 백업하세요. 포인터가 7일 넘게 갱신되지
  않으면 폰은 낡은 포인터를 거부합니다(옛 터널 주소 재사용 공격 방지).
