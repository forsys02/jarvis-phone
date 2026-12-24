#!/usr/bin/env python3
"""랑데부 포인터 발급 도구 — VM 리셋/터널 주소 변경 뒤 폰 자동 재연결용.

자기 VM 릴레이(루프백 관리자 경로)에 서명된 포인터 JSON을 받아 파일로 쓴다.
Muse는 이 파일을 고정 공개 주소(내 도메인 정적 파일, GitHub Pages 등)에
송출한다. 폰은 폴링이 연속 실패하면 그 고정 주소를 읽어 HMAC 서명·순번을
검증한 뒤 릴레이 주소만 갈아탄다. 기기 토큰은 relay_data.json에 살아 있어
재페어링도, 사용자 탭도 필요 없다.

사용법 (VM 부팅 직후 / 터널 주소가 바뀔 때마다, 그리고 하루 1회 정도):
  python3 tools/rendezvous_pointer.py \
      --relay-url https://<현재 공개 릴레이 주소> \
      --out rendezvous.json
  # 그 뒤 rendezvous.json을 고정 포인터 주소에 게시(커밋/업로드)한다.

옵션:
  --relay        로컬 릴레이 주소 (기본 http://127.0.0.1:8787)
  --pair-id      특정 페어링 지정 (기본: 가장 최근에 claim된 페어링)
  --admin-token-env  RELAY_ADMIN_TOKEN을 담은 환경변수 이름
                     (릴레이에 관리자 토큰을 설정한 경우에만)
"""
import argparse
import json
import os
import sys
import urllib.error
import urllib.parse
import urllib.request

# 플레이스홀더(example.com 등) 주소는 실제 주소가 아니다. 예시 주소로
# 포인터를 발급·게시하거나 관리자 토큰을 보내지 않게 거부한다.
_PLACEHOLDER_SUFFIXES = (".example.com", ".example.net", ".example.org",
                         ".example", ".invalid", ".test")


def is_placeholder_url(url):
    host = (urllib.parse.urlparse(url or "").hostname or "").lower().rstrip(".")
    return (host in ("example.com", "example.net", "example.org")
            or host.endswith(_PLACEHOLDER_SUFFIXES))


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--relay", default="http://127.0.0.1:8787")
    ap.add_argument("--relay-url", required=True,
                    help="현재 공개 HTTPS 릴레이 주소 (폰이 붙을 주소)")
    ap.add_argument("--pair-id", default=None)
    ap.add_argument("--out", default="rendezvous.json")
    ap.add_argument("--admin-token-env", default="RELAY_ADMIN_TOKEN")
    args = ap.parse_args()

    if is_placeholder_url(args.relay_url) or is_placeholder_url(args.relay):
        print("예시 주소(example.com 등)는 쓸 수 없어요. "
              "실제 공개 릴레이 주소를 넣어주세요", file=sys.stderr)
        return 2

    body = {"relay_url": args.relay_url}
    if args.pair_id:
        body["pair_id"] = args.pair_id
    req = urllib.request.Request(
        args.relay.rstrip("/") + "/rendezvous/pointer", method="POST",
        data=json.dumps(body).encode("utf-8"))
    req.add_header("Content-Type", "application/json")
    token = os.environ.get(args.admin_token_env, "")
    if token:
        req.add_header("Authorization", "Bearer " + token)
    try:
        with urllib.request.urlopen(req, timeout=10) as resp:
            pointer = json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        print("포인터 발급 실패: HTTP %d %s" % (e.code, e.read().decode("utf-8", "replace")),
              file=sys.stderr)
        return 1
    except OSError as e:
        print("로컬 릴레이에 닿지 못했어요 (%s). 릴레이가 떠 있는지 확인하세요." % e,
              file=sys.stderr)
        return 1

    with open(args.out, "w", encoding="utf-8") as f:
        json.dump(pointer, f, ensure_ascii=False, indent=2)
        f.write("\n")
    print("포인터 발급 완료: %s (seq=%s, relay_url=%s)"
          % (args.out, pointer.get("seq"), pointer.get("relay_url")))
    print("이제 이 파일을 고정 랑데부 주소에 게시하세요. 폰이 알아서 갈아탑니다.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
