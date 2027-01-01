#!/usr/bin/env python3
"""SLR클럽 원큐 (눈감고 귀열고 expect). 게시판 열기·읽기까지만.

실측 (2026-12-25 퀀텀6): 북마크 목록, 아래 탭 북마크/사용자메모/
방문기록/편집. 방문기록 화면에는 아래 탭이 없어 back으로 복귀한다.
게시판 이름은 인자, 개인 북마크 하드코딩 금지."""
import os, sys
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from one_cue_core import *

def build(board=None, tab="북마크"):
    # 착지 팝업(공지/광고) 분기: 북마크 화면이 아닌 팝업에 착지하면
    # 닫기/확인을 눌러 북마크·방문기록 화면으로 복귀한다
    # (2027-01-01 팝업 착지 실패 + checkpoint 120초 대기 실측).
    steps = [open_expect("com.nullable.slrclub",
                         ["북마크", "전체 삭제", "닫기", "확인"],
                         branches=[
                             {"text": "전체 삭제", "steps": [
                                 prog_step("back", ["북마크", "방문기록"])]},
                             {"text": "닫기", "steps": [
                                 tap_expect("닫기", ["북마크", "방문기록"])]},
                             {"text": "확인", "steps": [
                                 tap_expect("확인", ["북마크", "방문기록"])]},
                         ])]
    if tab == "방문기록":
        steps.append(tap_expect("방문기록", ["전체 삭제", "더 보기"],
                                step_id="history_open",
                                when_package="com.nullable.slrclub",
                                when_text=["북마크", "방문기록"]))
        steps.append(prog_step("back", ["북마크", "방문기록"],
                               step_id="history_back",
                               when_package="com.nullable.slrclub",
                               when_text=["전체 삭제"]))
    if board:
        steps.append(tap_expect(board, ["더 보기", "북마크"], timeout_ms=15000,
                                step_id="board_open",
                                when_package="com.nullable.slrclub",
                                when_text=["북마크", board]))
    return steps

def main():
    p = base_parser("slrclub")
    p.add_argument("--board", help="열 게시판 이름 (인자)")
    p.add_argument("--tab", choices=["북마크", "방문기록"], default="북마크")
    a = p.parse_args()
    single_flight("slrclub")
    emit_program("slrclub", "SLR클럽 게시판 (expect)",
                 build(a.board, a.tab),
                 "목록 제목만 읽어 보고, 글쓰기·댓글·추천 금지", args=a)
if __name__ == "__main__": main()
