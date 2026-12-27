#!/usr/bin/env python3
"""안드로이드 설정 원큐. 삼성(퀀텀6)/샤오미(레드미) 공통 동선.

실측 (2026-12-25):
- 퀀텀6 SM-A566S Android 17(1080x2340): 설정 홈은
  com.android.settings/.homepage.SettingsHomepageActivity.
  상단에 계정 헤더가 있어 캡쳐 공유 시 가린다. 보이는 항목 예:
  연결/모드 및 루틴/소리 및 진동/알림/디스플레이, 검색 진입점 존재.
- 레드미12 22101316UG Android 14(1080x2400): 설정 홈은
  com.android.settings/.MiuiSettings. 상단 "설정 내 검색",
  휴대전화 정보/Wi-Fi/블루투스/모바일 네트워크/잠금화면/알림 & 상태 바.
- 하위 화면 인텐트는 양쪽 다 resolve 된다: WIFI/BLUETOOTH/DISPLAY/
  SOUND/APPLICATION/ACCESSIBILITY/DEVICE_INFO/APPLICATION_DEVELOPMENT 등
  24종 확인. 단 소리·접근성·앱 관리는 기기별 액티비티가 다르다
  (샤오미 MiuiSoundSettingsActivity/MiuiAccessibilitySettingsActivity).
- 안 됐던 부분: 설정 태스크가 이미 떠 있으면 am start 인텐트가
  "Activity not started, current task brought to front"로 기존 화면만
  앞으로 가져온다. ADB 경로는 -f 0x10008000(NEW_TASK|CLEAR_TASK)을
  붙여야 Wi-Fi 화면으로 실제 이동한다(양쪽 실측). 릴레이 경로는
  settings_open 액션을 쓴다(폰 안에서 인텐트 발사).
- 보안/잠금/생체/개발자 옵션 화면은 가드로 제외한다. 필요하면
  사람이 직접 연다. 토글 직접 변경은 settings_status로 현재 값을
  먼저 읽고, 밝기/화면 시간만 직접 API, 나머지는 화면 동선이다
  (Android 10+ Wi-Fi 등 직접 토글 제한).

Tasker 대체 체크는 docs/tasker-replacement.md 참조.
--tasker-map 이면 대체 가능 범위 표를 JSON으로 출력한다.
값은 전부 인자. 개인 값 하드코딩 금지.
"""
import os, sys, json
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from one_cue_core import *

# 릴레이 settings_open 허용 화면 (보안/잠금/개발자 제외)
SCREENS = ("wifi", "bluetooth", "display", "sound", "location",
           "airplane", "data", "hotspot", "battery", "apps",
           "accessibility", "date", "language", "nfc")

# Tasker 대체 범위: now=지금 됨, partial=부분/우회, gap=구현 필요
TASKER_MAP = {
    "trigger_time": "now (루틴 AlarmManager+요일+놓침 정책)",
    "trigger_app_foreground": "partial (wait_package는 작업 중만, 상시 트리거 없음)",
    "trigger_notification": "gap (알림 리스너 필요)",
    "trigger_wifi_bt_connect": "gap (연결 상태 리시버 필요)",
    "trigger_battery_charging": "gap (배터리 리시버 필요, 상태 조회는 가능)",
    "trigger_location_geofence": "gap (지오펜스 필요)",
    "trigger_screen_on_off": "gap (화면 상태 리시버 필요)",
    "trigger_boot": "now (루틴 재부팅 복구)",
    "trigger_nfc_sensor_sms_call": "gap (전용 리스너 필요, 전화 걸기는 제외 정책)",
    "action_launch_app_tap_type": "now (open_app/batch/tap/type/search)",
    "action_media_volume": "now (media_* 11종)",
    "action_brightness_timeout": "now (brightness_set/screen_timeout_set)",
    "action_wifi_bt_airplane_toggle": "partial (화면 동선, 직접 토글은 OS 제한)",
    "action_file": "partial (허용 폴더 SAF 안에서만)",
    "action_notify": "now (notify+관제/텔레그램 보고)",
    "action_http_webhook": "partial (릴레이/VM 크론 경유, 폰 직접 액션 없음)",
    "action_intent_deeplink": "partial (deep_link 허용 목록만)",
    "action_shell": "partial (ADB 직행 있을 때만, APK 단독 불가)",
    "action_tts_clipboard": "gap (전용 액션 필요)",
    "logic_if_loop_variable": "partial (expect/if_package+checkpoint Muse 판단)",
    "ui_scene_widget": "partial (관제 버튼으로 대체, 폰 위젯 없음)",
    "plugin": "gap (플러그인 규격 없음, 원큐 py 카탈로그로 대체)",
}

def main():
    p = base_parser("settings")
    p.add_argument("--screen", choices=SCREENS + ("main",),
                   help="열 설정 화면 (보안/잠금/개발자는 가드로 제외)")
    p.add_argument("--status", action="store_true",
                   help="wifi/bluetooth/밝기 등 현재 값 조회")
    p.add_argument("--brightness", type=int, metavar="0-100")
    p.add_argument("--timeout", type=int, metavar="SECONDS",
                   help="화면 꺼짐 시간 15~1800")
    p.add_argument("--search", help="설정 내 검색어 (인자)")
    p.add_argument("--tasker-map", action="store_true",
                   help="Tasker 대체 범위 표 출력")
    a = p.parse_args()
    if a.tasker_map:
        print(json.dumps(TASKER_MAP, ensure_ascii=False, indent=2))
        return
    single_flight("settings")
    batch = []
    if a.status:
        batch.append(step("settings_status"))
    if a.brightness is not None:
        if not 0 <= a.brightness <= 100:
            sys.exit("brightness 0~100")
        batch.append(step("brightness_set", percent=a.brightness))
    if a.timeout is not None:
        if not 15 <= a.timeout <= 1800:
            sys.exit("timeout 15~1800")
        batch.append(step("screen_timeout_set", seconds=a.timeout))
    if a.screen == "main":
        batch += open_app("com.android.settings")
    elif a.screen:
        batch.append(step("settings_open", screen=a.screen, step_id="screen_open"))
        batch.append(step("wait", ms=1500))
    if a.search:
        if not batch:
            batch += open_app("com.android.settings")
        # 삼성은 "검색", 샤오미는 "설정 내 검색" 진입점 (실측)
        batch += [step("tap_text", text="설정 내 검색", optional=True, step_id="search_open", when_package="com.android.settings", when_text=["설정 내 검색"]),
                  step("tap_text", text="검색", optional=True, step_id="search_open_samsung", when_package="com.android.settings", when_text=["연결", "검색"]),
                  step("search", value=a.search, step_id="search_submit"),
                  step("wait", ms=1500)]
    if not batch:
        batch.append(step("settings_status"))
    batch += verify_snapshot() + finish(a.home_at_end)
    emit("settings", batch,
         "설정 화면 열기·상태 조회·밝기/시간만. 보안/잠금/개발자 화면과 "
         "토글 확정은 사람 직접, 예상 밖 화면이면 멈추고 보고")

if __name__ == "__main__":
    main()
