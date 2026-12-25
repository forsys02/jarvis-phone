# 냥손 명령집합 (nyangson-program/1)

냥손이 해석하는 건 py가 아니라 안전한 액션 목록이다. 임의 코드·셸은
실행하지 않는다. JSON과 XML은 같은 의미이고, 릴레이가 컴파일(검증+
정규화)해 폰에 보내며 APK가 다시 검증하며 실행한다.

## JSON

```json
{
  "format": "nyangson-program/1",
  "id": "kakao-out",
  "name": "외출 메시지",
  "on_error": "checkpoint",
  "steps": [
    {"action": "open_app", "payload": {"package": "com.kakao.talk"}},
    {"action": "tap", "payload": {"label": "나와의 채팅",
                                  "expect_text": "메시지 입력"}},
    {"action": "type", "payload": {"value": "외출중"}},
    {"action": "tap", "payload": {"label": "전송"}}
  ]
}
```

실행: `program_run` 작업 payload에 `{"program": <위 객체>}`.
루틴으로 저장: `routine_create`의 routine에 steps 대신
`"program": <위 객체 또는 XML 문자열>` (상한 20단계).

## XML

```xml
<program id="kakao-out" name="외출 메시지" on_error="checkpoint">
  <step action="open_app" package="com.kakao.talk"/>
  <step action="tap" label="나와의 채팅" expect_text="메시지 입력"/>
  <step action="type" value="외출중"/>
  <step action="tap" label="전송"/>
</program>
```

step 속성 중 action/on_error 외는 payload가 되고 true/false/정수는
형 변환된다. DOCTYPE/ENTITY 금지, 64KB·50단계 상한.
Tasker XML 원본은 직접 실행하지 않는다. Muse가 트리거/액션을 이
명령집합으로 변환하고, 못 옮기는 건 checkpoint로 남긴다.

## 허용 액션

루틴 단계 액션과 동일하다: snapshot/tap/type/search/tap_best/
scroll_find_tap/scroll/wait/wait_text/wait_package/back/home/open_app/
deep_link/exception_resolve, 시스템·미디어 액션, checkpoint.
제외: batch/program_run 중첩, routine_*, file_*, adb_*/booster,
settings_open, 비행기/데이터/핫스팟/위치 토글,
screenshot/audio_listen/camera_capture(눈귀손 캡쳐·듣기·카메라는 예약 실행 금지).
audio_play/audio_stop은 허용한다(루틴 음성 안내).
screen_off(화면 끄기)도 허용한다(취침 루틴). 릴레이가 모르는 새 일반 액션도 program/batch 단계로 그대로 넘겨 APK가 최종 검증한다(아는 액션 중 위 제외분은 계속 제외, 루틴 저장 단계는 아는 액션만). 마지막 단계에 둔다 —
뒤 단계는 꺼진 화면에서 실패한다. 잠금 해제는 사람 몫이라 screen_on은 없다.
구매·결제·삭제·송금·비밀번호·인증번호 가드는 릴레이+APK 양쪽 그대로다.

## 눈감고 귀열고 (Unix expect semantics)

리눅스 expect(spawn/send/expect)의 검증된 방식을 그대로 가져온다.
정상 경로는 덤프 없이 예측 실행으로 달리고, 단계마다 다음 분기에
나올 글자를 패턴으로 적어둔다:

- `expect_texts`: 패턴 목록(최대 8개). `expect_mode=any`(기본)면
  하나라도 감지되는 즉시, `all`이면 전부 감지돼야 다음 단계로 간다.
  XML에서는 `expect_texts="글자1|글자2"` 문자열로 쓴다.
- `expect_branches`: `[{text, steps}]` — 패턴 중 **먼저 감지된**
  것의 steps만 실행하고 원래 흐름으로 돌아온다(광고 팝업이면
  「오늘 그만 보기」 탭, 업데이트 팝업이면 업데이트 진행 같은 분기).
  분기 단계도 각자 expect를 가질 수 있고 위험 가드를 똑같이 통과한다.
- 감지는 접근성 이벤트(generation)로 한다. 고정 sleep은 없고,
  `wait` 단계에 expect가 있으면 고정 대기를 건너뛴다.
- 제한 시간(`expect_timeout_ms`) 안에 아무 패턴도 안 나오면
  타임아웃 분기: 예외 루틴을 먼저 시도하고, 그래도 안 되면 그때만
  checkpoint로 snapshot/diff를 올려 뇌(Muse)를 호출한다.
- 정상 경로에서는 화면 전체를 릴레이/VM으로 보내지 않는다.
  `program_run` 기본 `observe=none`이고, 단계별 `elapsed_ms`와
  감지된 패턴(`matched_texts`/`branch_text`)만 결과에 남는다.

예제: `examples/apartner-guest-parking-program.py` (아파트너
방문차량 예약. 개인 값은 인자만, 예약하기→완료되었습니다,
취소→취소하시겠어요 분기 포함).

실측 기록 (2026-12-25, APK 0.11.19·릴레이 0.10.61):
- 잠금화면이면 `open_app`이 앱을 뒤에서 열어둬도 전경 전환이
  안 돼 `open_app_foreground_timeout: current=com.android.systemui`로
  실패하고 예외 루틴은 `kind=none`이다. expect program 전에 화면
  깨우기+잠금 해제를 먼저 확인한다(잠금 해제는 사람 몫).
- 잠금 해제 후 같은 program: 3단계 완료, 단계 elapsed
  227/225/3ms, `expect_mode=all` matched 2개, branch_text 감지,
  `wait ms=30000`은 expect 감지로 `skipped_fixed_wait=true`.

## 예외 루틴 (뇌 호출 전 자동 분기)

예상 화면이 안 나오는 이유는 대부분 광고팝업이나 권한 창이다. 그래서
단계가 실패하면 checkpoint로 바로 가지 않고, 폰 안에서 먼저 분기한다
(`exception_resolve`, `max_rounds` 1~3 기본 3):

1. **권한인가** — 시스템 권한 창(permissioncontroller)이면 묻지 말고
   「앱 사용 중일 때만 허용」 우선 자동 허용(「이번만 허용」 금지).
2. **광고팝업인가** — 「x일간 열지 않기/오늘 하루 보지 않기/다시 보지
   않기」 체크박스가 있으면 **먼저 체크**하고(미체크일 때만, 이미
   체크됐으면 다시 누르지 않음) 닫기/나중에/건너뛰기 등으로 닫는다.
   닫기 버튼이 구조에 없으면 체크 후 뒤로가기로 다이얼로그만 닫는다.
3. **공지/혜택 팝업인가** — 광고·이벤트·공지·혜택·쿠폰 등 신호와
   닫기류 라벨이 함께 있으면 닫는다.
4. **둘 다 아니면** — 아무것도 누르지 않고 `kind=none`으로 돌려준다.
   그때만 checkpoint(뇌 판단)로 넘긴다.

처리했으면 원래 단계를 한 번 재시도한다(expect 타임아웃이면 expect만
다시 확인해 중복 탭/입력을 피한다). 재시도까지 실패하면 예외 처리
내역(kind·actions)을 붙여 checkpoint 질문에 싣는다. batch 기본
`on_error=stop`이어도 예외 루틴+재시도는 먼저 돈다. 구매·결제·삭제·
동의 라벨은 여기서도 절대 누르지 않고, 설치 모드·민감 앱·냥손 자기
화면은 건드리지 않는다. 앱 열기 직후처럼 팝업이 예상되는 자리에는
`{"action": "exception_resolve", "payload": {"max_rounds": 3}}` 단계를
직접 끼워 넣어도 된다(처리할 게 없으면 `resolved=false`로 통과).
원큐 코어(`scripts/one_cue_core.py`)의 `classify_exception`/
`exception_resolve_step`이 같은 규칙을 뇌 쪽에도 둔다.

## 예외 → Muse 호출

단계 기본 `on_error`는 `checkpoint`다(프로그램 전체 기본값, 단계별
덮어쓰기 가능: checkpoint|stop|continue).

- 단계가 실패하면(expect 타임아웃 포함) 위 예외 루틴을 먼저 시도하고,
  그래도 안 되면 폰이 멈추고 snapshot+실패 단계·사유·예외 처리 내역을
  릴레이 `/checkpoints`에 올린다.
- Muse가 `GET /checkpoints?timeout=10` 롱폴링으로 받아 판단한다:
  continue=다음 단계, branch=대체 단계(최대 10) 실행 후 다음 단계,
  stop/ask_user=중단+보고.
- 무응답(120초)이면 중단+보고. 판단이 필요한데 뇌가 없으면 멈추는
  게 안전하다.
- 위험 가드 거부·사용자 중단·기능 꺼짐은 checkpoint로 우회하지 않는다.
- `on_error=continue`는 실패를 기록하고 다음 단계로, `stop`은 즉시
  중단(batch 기본 동작)이다.

즉 손은 폰에서 혼자 돌고, 예외에서만 AI가 가미된다.

## 민감작업 허가 팝업 (카테고리별 1회 동의)

민감 액션 확인 팝업은 작업마다 반복하지 않는다(2026-12-25 지시).
카테고리(파일/설정 토글/딥링크·설정 열기/ADB·테일스케일/
루틴/눈귀손 캡쳐·듣기·카메라)별로 처음 한 번 승인하면 앱에 기억해
같은 종류 작업에서는 팝업 없이 진행한다. 앱에서 민감 작업 확인을
껐다 켜면 기억을 지워 다시 동의받는다(킬 스위치). 감사 로그는
그대로 남는다. 구매·결제·삭제·송금·비밀번호 위험 라벨 가드는
이 허가 기억과 무관하게 유지된다.

## expect 원큐 연습 기록 (2026-12-25, 퀀텀6 APK 0.11.20)

쿠팡·컬리·코레일·유튜브·SLR·삼성브라우저·디시 원큐를 expect
program으로 고도화해 안전한 지점까지 3회씩 연습했다. 정상 경로
덤프 0회·뇌 개입 0회. 배운 분기: 시작 화면이 결과/검색 화면일 수
있어 open 단계에 시작 상태 분기(back으로 홈 복귀)를 넣는다.
검색 제출은 IME 엔터가 true여도 안 되는 앱(쿠팡)이 있어 APK가
키보드 엔터 키를 직접 누르고, Compose 입력칸(컬리)은 입력 검증
재읽기가 필요하다.

좌표 탭(tap_xy)은 라벨이 조회되지 않아도 허가 팝업을 띄우지 않고
감사 로그만 남기고 진행한다. 위험 라벨이 조회되는 좌표만 막는다.
