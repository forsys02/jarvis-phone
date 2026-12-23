# 냥손 (Nyangson) 0.6.0 — 자비스 폰 단계1

설계: `~/workspace/proactivity/jarvis-phone-only-design-20261223.md` 단계1
(페어링 + snapshot + 승인된 탭/입력/스크롤/배치). 외부 의존성 0, Java 단일 패키지
`com.binu.nyangson`, Gradle 없이 수동 빌드.

## 빌드

```sh
./build.sh   # 출력: ../dist/nyangson-0.6.0.apk + ../docs/ 복사 + MANIFEST sha256 갱신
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
| `MainActivity` | 온보딩 체크리스트+접근성 마법사(1단계 켜보기→2단계 앱 정보 ⋮ 제한된 설정 허용→3단계 다시 열기, 자동 ✅ 감지), 한 번에 페어링 링크, 연결/중지, 상태 표시 |
| `HandService` | AccessibilityService. snapshot(최대 200노드, 비밀번호 마스킹), tap_text, tap_xy(dispatchGesture), type_text(입력칸 지정/붙이기/교체, 비밀번호 칸 차단), scroll(노드/스와이프 폴백), deep_link(위험 스킴 차단), back/home, open_app, wait/wait_text |
| `JobExecutor` | 릴레이 액션(snapshot/tap/type/scroll/wait/wait_text/back/home/open_app/deep_link/batch)을 내부 steps로 변환·실행. 창 가드(target_package 불일치 즉시 중단), 만료 검사 |
| `RelayService` | 포그라운드 서비스+상시 알림(중지 버튼), 폴링 루프 |
| `RelayClient` | 아웃바운드 HTTP 클라이언트. 페어링 claim, Bearer 롱폴링, 결과 POST (org.json) |

## 안전 가드 (풀 수 없게 고정)

- 위험 텍스트(구매/결제/삭제/송금/비밀번호/인증번호/이체/출금/주문하기 등)는
  tap_text 요청 자체와 매칭된 노드, tap_xy 좌표 아래 노드까지 검사해 거부.
  `allow_dangerous` 같은 우회 스위치 없음.
- 비밀번호 칸은 snapshot에서 `***`로 마스킹, 텍스트 검색 대상에서도 제외.
- 창 가드: 작업에 `target_package`가 있으면 현재 앱이 일치해야 한다.
  사용자가 앱을 바꾸면 즉시 중단.
- 릴레이로 받는 액션은 `snapshot`/`tap`/`type`/`scroll`/`wait`/`wait_text`/`back`/`home`/`open_app`/`deep_link`/`batch`뿐이다. `type`은 `payload.value` 필수(최대 2000자), 선택 `target`/`label`/`hint`·`clear`. `batch`는 steps 최대 20·중첩 금지·snapshot 최대 2, 실패 지점 정지.
- 단계1 제외: 스크린샷(canTakeScreenshot 없음), ADB, 음성.

## 릴레이 규약 (relay/relay.py와 동일)

폰은 밖으로만 연결한다(인바운드 포트 없음). 릴레이 주소는 앱에서 입력.
페어링 코드는 1회용이라 저장하지 않고, claim으로 받은 `device_token`만
SharedPreferences에 저장한다. 이후 요청은 전부 Bearer 인증이다.

```
POST {relay}/pair/claim   {"code":"123456", "device":"<제조사 모델명>"}
  -> {"pair_id":..., "device_token":..., "device":...}
GET  {relay}/tasks/next?timeout=5   Authorization: Bearer <device_token>
  -> 204                              작업 없음 (3초 뒤 재폴링)
  -> {"id":..., "action":"snapshot|tap|type|scroll|wait|wait_text|back|home|open_app|deep_link|batch", "payload":{...},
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
