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
deep_link, 시스템·미디어 액션, checkpoint.
제외: batch/program_run 중첩, routine_*, file_*, adb_*/booster,
settings_open, 비행기/데이터/핫스팟/위치 토글,
screenshot/audio_listen/camera_capture(눈귀손 캡쳐·듣기·카메라는 예약 실행 금지).
audio_play/audio_stop은 허용한다(루틴 음성 안내).
구매·결제·삭제·송금·비밀번호·인증번호 가드는 릴레이+APK 양쪽 그대로다.

## 예외 → Muse 호출

단계 기본 `on_error`는 `checkpoint`다(프로그램 전체 기본값, 단계별
덮어쓰기 가능: checkpoint|stop|continue).

- 단계가 실패하면(expect 타임아웃 포함) 폰이 멈추고 snapshot+실패
  단계·사유를 릴레이 `/checkpoints`에 올린다.
- Muse가 `GET /checkpoints?timeout=10` 롱폴링으로 받아 판단한다:
  continue=다음 단계, branch=대체 단계(최대 10) 실행 후 다음 단계,
  stop/ask_user=중단+보고.
- 무응답(120초)이면 중단+보고. 판단이 필요한데 뇌가 없으면 멈추는
  게 안전하다.
- 위험 가드 거부·사용자 중단·기능 꺼짐은 checkpoint로 우회하지 않는다.
- `on_error=continue`는 실패를 기록하고 다음 단계로, `stop`은 즉시
  중단(batch 기본 동작)이다.

즉 손은 폰에서 혼자 돌고, 예외에서만 AI가 가미된다.
