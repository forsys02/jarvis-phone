#!/usr/bin/env python3
"""카메라 원큐 — 눈은 앱 열지 않는 길이 제일 빠르다.

실측 (2026-12-25, 각 3회, ADB 구조 덤프 포함):
- 퀀텀6 삼성 카메라 열기+구조: 8.26/8.31/7.08초 (덤프만 3.60/3.56/2.92초)
- 레드미12 샤오미 카메라 열기+구조: 9.60/9.04/7.78초 (덤프만 5.77/4.95/4.32초)
병목은 카메라가 아니라 구조 덤프 왕복이다. 그래서 기본값은
냥손 camera_capture 한 단계(앱 안 열고 한 장)이고, 카메라 앱 동선은
셔터/모드/전후면 전환이 꼭 필요할 때만 --app 으로 쓴다.
앱 동선에서도 중간 snapshot 없이 wait_text 신호로 바로 다음 단계로 간다.

실측 라벨:
- 삼성: 사진 촬영 / 전면 카메라로 전환 / 후면 카메라로 전환 / 사진 / 동영상 / 인물 사진
- 샤오미: 셔터 버튼 / 전후면 카메라 전환,후면 / 사진 / 동영상 / 인물 / 야간 / 프로
값은 전부 인자. 상시 촬영·동영상 녹화 시작은 넣지 않는다.
"""
import os, sys
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from one_cue_core import *

PACKAGES = {"samsung": "com.sec.android.app.camera",
            "xiaomi": "com.android.camera"}
SHUTTER = {"samsung": "사진 촬영", "xiaomi": "셔터 버튼"}
SWITCH = {"samsung": {"front": "전면 카메라로 전환", "back": "후면 카메라로 전환"},
          "xiaomi": {"front": "전후면 카메라 전환,후면", "back": "전후면 카메라 전환,전면"}}

def main():
    p = base_parser("camera")
    p.add_argument("--facing", choices=["back", "front"], default="back")
    p.add_argument("--max-width", type=int, default=1280)
    p.add_argument("--quality", type=int, default=80)
    p.add_argument("--app", choices=["samsung", "xiaomi"],
                   help="카메라 앱 동선(느림). 없으면 camera_capture 한 단계")
    p.add_argument("--mode", choices=["사진", "동영상", "인물 사진", "인물", "야간", "프로"],
                   help="--app 일 때 모드 라벨")
    p.add_argument("--shutter", action="store_true", help="--app 일 때 셔터 탭")
    a = p.parse_args()
    single_flight("camera")
    if not a.app:
        batch = [step("camera_capture", facing=a.facing,
                      max_width=a.max_width, quality=a.quality)]
        emit("camera", batch, "camera_capture 한 장만, 상시 촬영·동영상 없음")
        return
    batch = open_app(PACKAGES[a.app])
    batch += [step("wait_text", text=SHUTTER[a.app], timeout_ms=8000)]
    if a.mode:
        batch += [step("tap_text", text=a.mode, step_id="mode_select"),
                  step("wait_text", text=SHUTTER[a.app], timeout_ms=5000)]
    # 전후면 전환은 현재 방향 라벨이 보일 때만(optional) — 이미 그 방향이면 건너뜀
    batch += [step("tap_text", text=SWITCH[a.app][a.facing], optional=True, step_id="facing_switch"),
              step("wait", ms=600)]
    if a.shutter:
        batch += [step("tap_text", text=SHUTTER[a.app], step_id="shutter"), step("wait", ms=800)]
    batch += verify_snapshot() + finish(a.home_at_end)
    emit("camera", batch, "카메라 앱 동선, 동영상 녹화 시작·삭제 금지")

if __name__ == "__main__":
    main()
