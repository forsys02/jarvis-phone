#!/usr/bin/env python3
"""KakaoTalk self-account notify / summarize / word-chain quest.

No personal values hardcoded: friend/room names, message, devices are arguments.

Standing rule (2026-12-24): every practice run updates this script and
playbook.md on the spot -- faster, fewer mistakes -- with section timings
recorded so before/after can be compared.

Modes:
- notify: send only after room title exactly matches --friend-name,
  then verify the sent bubble; optional receipt check on a second device.
- summarize: design skeleton. Exact title gate, bounded range, summary
  reported to the requesting chat by default; raw text never saved.
- wordchain: two self accounts alternate words in their 1:1 room.
  Per turn: title gate -> prev word seen -> type -> send -> bubble
  verify -> receiver check, one phone at a time.

Lessons baked in (2026-12-24 word-chain practice):
- NEVER click by desc substring for the send button: it also matches
  the media-keyboard button and opens the media sheet (20s wasted).
  Click view_id "send_button_layout" instead.
- Fumble leaving the intended word as draft: draft == word resumes
  without retyping; draft != word stops.
- Phone without accessibility RPC / ADBKeyBoard: uiautomator dump +
  PlayKeyboard two-set key sequence via `input text`; IME never
  switched; verify typed text in the edit field before sending.
- Keep both phones inside the 1:1 room for the whole rally.
- Search results mix group rooms and self-chat: use the friend tab
  exact-name single row -> profile -> 1:1 chat -> title gate.
- Two phones may share one account; verify my-profile desc first.
- Locked phone: wake (keyevent 82 + swipe) before launching KakaoTalk.
- Handing this script to another Muse: push the file to the phone
  Download folder with hash check and say it is on the phone, not the VM;
  the one-shot messenger rejects ASCII and chokes on long sentences,
  so keep the ask short and use replace-draft after a failed send.
"""
import argparse, os, sys
sys.path.insert(0, os.path.expanduser("~/workspace/custom-connectors/custom.mcpsrt/bin"))

SEND_VIEW_ID = "send_button_layout"
TITLE_VIEW_ID = "toolbar_default_title_text"
EDIT_VIEW_ID = "message_edit_text"

def to_twoset(text):
    """Hangul -> PlayKeyboard two-set key sequence (IME unchanged)."""
    cho = ["r","R","s","e","E","f","a","q","Q","t","T","d","w","W","c","z","x","v","g"]
    jung = ["k","o","i","O","j","p","u","P","h","hk","ho","hl","y","n","nj","np","nl","b","m","ml","l"]
    jong = ["","r","R","rt","s","sw","sg","e","f","fr","fa","fq","ft","fx","fv","fg",
            "a","q","qt","t","T","d","w","c","z","x","v","g"]
    out = []
    for ch in text:
        o = ord(ch)
        if 0xAC00 <= o <= 0xD7A3:
            n = o - 0xAC00
            out.append(cho[n // 588] + jung[(n % 588) // 28] + jong[n % 28])
        else:
            out.append(ch)
    return "".join(out)

def main():
    p = argparse.ArgumentParser()
    p.add_argument("--mode", choices=["notify", "summarize", "wordchain"], default="notify")
    p.add_argument("--friend-name", help="exact 1:1 room title / friend name (notify)")
    p.add_argument("--message", help="message to send (notify)")
    p.add_argument("--room-name", help="exact group room title to summarize")
    p.add_argument("--range", default="unread-max-200")
    p.add_argument("--deliver-to", default="",
                   help="room title for summary, explicit request only; empty = requesting chat")
    p.add_argument("--device", default=os.environ.get("KAKAO_DEVICE", ""))
    p.add_argument("--check-device", default="")
    p.add_argument("--words", default="", help="wordchain: comma-separated word chain")
    p.add_argument("--dry-run", action="store_true")
    p.add_argument("--no-resume-auto", action="store_true", help="중간진입 자동 합류 끄기")
    p.add_argument("--start-at-step", help="명시 중간진입 섹션: launch|room_open|title_gate|type|send|verify")
    a = p.parse_args()
    if a.mode == "notify":
        if not a.friend_name or not a.message:
            p.error("notify mode requires --friend-name and --message")
        if not a.device and not a.dry_run:
            p.error("--device required (or KAKAO_DEVICE)")
        print(f"plan: mode=notify device={a.device or '(dry)'} friend={a.friend_name!r} "
              f"message={a.message!r} check={a.check_device or '-'}")
        print("sections(step_id/when): launch(com.kakao.talk) -> room_open(방 이름) -> title_gate(제목 정확 일치) -> type(초안==메시지면 재개) -> send(view_id) -> verify(말풍선); resume_auto=" + str(not a.no_resume_auto) + " start_at_step=" + str(a.start_at_step))
        print("flow: launch -> chat tab -> search -> friend tab single match -> "
              "profile -> 1:1 chat -> title gate -> type -> "
              f"click view_id={SEND_VIEW_ID} (never desc substring) -> bubble verify")
    elif a.mode == "wordchain":
        words = [w.strip() for w in a.words.split(",") if w.strip()]
        if len(words) < 2:
            p.error("wordchain mode requires --words with at least 2 words")
        for prev, cur in zip(words, words[1:]):
            if prev[-1] != cur[0]:
                p.error(f"chain broken: {prev} -> {cur}")
        print(f"plan: mode=wordchain turns={len(words)} words={words}")
        print("flow: both phones stay in the 1:1 room; per turn title gate -> "
              "prev word seen -> type (RPC type or two-set input) -> "
              f"click view_id={SEND_VIEW_ID} -> bubble verify -> receiver check; "
              "draft==word resumes without retyping")
    else:
        if not a.room_name:
            p.error("summarize mode requires --room-name")
        if not a.device and not a.dry_run:
            p.error("--device required (or KAKAO_DEVICE)")
        print(f"plan: mode=summarize device={a.device or '(dry)'} room={a.room_name!r} "
              f"range={a.range} deliver_to={a.deliver_to or '(requesting chat)'}")
        print("flow: launch -> chat tab -> find room -> title gate -> collect range "
              "-> summarize -> deliver (default: requesting chat) -> discard raw text")
    if a.dry_run:
        return 0
    raise SystemExit("live run: follow playbook.md steps with snapshot gates; "
                     "script body is the recorded flow, not yet one-process")
if __name__ == "__main__":
    sys.exit(main())
