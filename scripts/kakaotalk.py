#!/usr/bin/env python3
"""카카오톡 원큐 (얇은 앱 로직). 전송은 방 제목 정확 일치 게이트 후에만.
상세 실행은 같은 폴더 kakao_notify.py. 케이스: 보내기 버튼 view_id,
초안 재개, IME 무변경, 검색 결과 혼합 주의."""
import os, sys
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from one_cue_core import *
def main():
    p=base_parser("kakaotalk"); p.add_argument("--room", required=True)
    p.add_argument("--message", required=True); a=p.parse_args()
    single_flight("kakaotalk")
    batch=open_app("com.kakao.talk")+[step("wait_text", text=a.room, timeout_ms=8000),
      step("tap_text", text=a.room, step_id="room_open"), step("wait_text", text=a.room, timeout_ms=5000, no_auto_when=True),
      step("type", text=a.message, step_id="message_type"), step("snapshot", observe="diff")]+finish(a.home_at_end)
    emit("kakaotalk", batch, "제목 게이트+말풍선 검증은 kakao_notify.py로")
if __name__=="__main__": main()
