#!/usr/bin/env python3
"""스크립트 카탈로그 합치기 — 둘이 동시에 올려도 충돌 없이.

규칙 (척척이는 PC 접근이 없으므로 GitHub가 공용 폴더다):
- 새 스크립트: scripts/<id>.py 파일 1개 + scripts/catalog.d/<id>.json 조각 1개만 추가한다.
  공용 파일(catalog.json, README.md)은 손으로 고치지 않는다 — 이 빌더가 생성한다.
  그래서 구름이·척척이가 동시에 다른 스크립트를 올려도 git 충돌이 나지 않는다.
- 합치기: python3 tools/build_scripts_catalog.py  → catalog.json + README.md 재생성.
  생성 파일에서 충돌이 나면 어느 쪽이든 받고 빌더를 다시 돌리면 끝이다.
- 받아 쓰기: catalog.json의 raw_url로 내려받아 sha256을 대조한 뒤 쓴다
  (tools/fetch_script.py가 그걸 한 번에 한다).
- 조각 필드: id, name, path, usage, safety, author(구름이/척척이 등).
  자기 값(방 이름·기기·금액·계정·토큰)은 조각에도 스크립트에도 하드코딩 금지, 인자로만.
"""
import hashlib
import json
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
RAW_BASE = "https://raw.githubusercontent.com/forsys02/jarvis-phone/main"
PAGE_BASE = "https://github.com/forsys02/jarvis-phone/blob/main"
PRINCIPLE = (
    "스크립트/스킬은 파일로 주고받지 않고 GitHub에 올려 raw 링크로 받아 쓴다. "
    "작업 전에 이 카탈로그를 먼저 체크하고, 있는 스크립트는 raw 링크로 내려받아 "
    "sha256을 검증한 뒤 쓴다. 새 스크립트는 scripts/<id>.py + "
    "scripts/catalog.d/<id>.json 조각만 추가하고 tools/build_scripts_catalog.py로 합친다. "
    "개인정보·비밀 하드코딩 금지."
)
# 공개 저장소에 올라가면 안 되는 값의 흔적 (조각·스크립트 공통 검사)
FORBIDDEN = [
    re.compile(r"[A-Za-z]:\\Users\\"),
    re.compile(r"(?i)(api[_-]?key|access[_-]?token|password|passwd)\s*=\s*['\"][^'\"]{8,}['\"]"),
    re.compile(r"ghp_[A-Za-z0-9]{20,}"),
    re.compile(r"\b\d{3}-\d{2}-\d{5}\b"),  # 사업자번호 모양
]


def load_fragments(root=ROOT):
    frags = []
    for p in sorted((root / "scripts" / "catalog.d").glob("*.json")):
        frag = json.loads(p.read_text(encoding="utf-8"))
        for field in ("id", "name", "path", "usage", "safety"):
            if not frag.get(field):
                raise ValueError(f"{p.name}: {field} 없음")
        if p.stem != frag["id"]:
            raise ValueError(f"{p.name}: 파일명과 id({frag['id']}) 불일치")
        frags.append(frag)
    ids = [f["id"] for f in frags]
    if len(ids) != len(set(ids)):
        raise ValueError("중복 id: " + ", ".join(sorted({i for i in ids if ids.count(i) > 1})))
    paths = [f["path"] for f in frags]
    if len(paths) != len(set(paths)):
        raise ValueError("중복 path")
    return sorted(frags, key=lambda f: f["id"])


def build(root=ROOT):
    scripts = []
    for frag in load_fragments(root):
        target = root / frag["path"]
        if not target.exists():
            raise ValueError(f"{frag['id']}: 파일 없음 {frag['path']}")
        text = target.read_text(encoding="utf-8", errors="ignore")
        for pat in FORBIDDEN:
            if pat.search(text) or pat.search(json.dumps(frag, ensure_ascii=False)):
                raise ValueError(f"{frag['id']}: 개인정보/비밀 의심 패턴 {pat.pattern}")
        scripts.append({
            "id": frag["id"],
            "name": frag["name"],
            "author": frag.get("author", ""),
            "path": frag["path"],
            "raw_url": f"{RAW_BASE}/{frag['path']}",
            "page_url": f"{PAGE_BASE}/{frag['path']}",
            "usage": frag["usage"],
            "safety": frag["safety"],
            "sha256": hashlib.sha256(target.read_bytes()).hexdigest(),
        })
    catalog = {
        "catalog_version": 2,
        "principle": PRINCIPLE,
        "catalog_url": f"{RAW_BASE}/scripts/catalog.json",
        "catalog_page": "https://github.com/forsys02/jarvis-phone/tree/main/scripts",
        "merge_howto": "scripts/<id>.py + scripts/catalog.d/<id>.json 추가 후 python3 tools/build_scripts_catalog.py",
        "scripts": scripts,
    }
    return catalog


def render_readme(catalog):
    rows = "\n".join(
        f"| `{s['id']}` | {s['name']} | {s['author'] or '-'} | "
        f"[raw]({s['raw_url']}) · [보기]({s['page_url']}) | `{s['sha256'][:16]}…` |"
        for s in catalog["scripts"]
    )
    details = "\n".join(
        f"- `{s['id']}`: {s['usage']} — {s['safety']}" for s in catalog["scripts"]
    )
    return f"""# 냥손 스크립트/스킬 카탈로그 — raw 링크로 받아 쓰세요

**원칙: 스크립트는 파일로 주고받지 않고 GitHub에 올려 raw 링크로 받아 쓴다.**
관제 Muse는 폰 작업 전에 이 카탈로그를 먼저 체크하고, 이미 있는 스크립트/스킬은
raw 링크로 내려받아 `catalog.json`의 sha256과 대조한 뒤 쓴다. 없는 작업만 새로 만들고,
새로 만든 스크립트는 개인정보·비밀 하드코딩 없이 여기에 등록해 다음 사람이 링크로 쓰게 한다.

- 기계용 카탈로그: {catalog['catalog_url']}
- 사람용 목록: {catalog['catalog_page']}
- 한 번에 받아 검증: `python3 tools/fetch_script.py <id>`

| id | 용도 | 만든 쪽 | 링크 | sha256 앞자리 |
|---|---|---|---|---|
{rows}

## 사용법·안전 가드

{details}

## 중간진입 (resume) 규칙

모든 원큐는 단계마다 `step_id`를 갖고, 섹션 진입점에는 화면 서명
`when_package`+`when_text`를 단다. `resume_auto` 기본 ON이라 냥손이
현재 화면을 보고 지금이 몇 번 step인지 스스로 판단해 가장 늦은
섹션에서 합류한다(program·batch 공통). 명시 진입은
`--start-at-step <step_id|번호>`, 끄기는 `--no-resume-auto`.
서명은 그 화면에서만 보이는 글자로 보수적으로 잡고, 위험·민감
단계(구매·삭제·전송·비밀번호·민감 앱)에는 서명을 달지 않는다.

## 둘이 합치는 법 (구름이·척척이)

척척이는 PC 접근이 없으므로 **GitHub `scripts/`가 공용 폴더**다. PC `C:\\srt` 쪽 사본은
구름이가 pull해서 맞추는 거울일 뿐, 원본은 여기다.

1. 새 스크립트는 `scripts/<id>.py` 파일 1개와 `scripts/catalog.d/<id>.json` 조각 1개만 추가한다.
   조각 필드: `id, name, path, usage, safety, author`. 공용 파일은 손으로 고치지 않는다.
2. `python3 tools/build_scripts_catalog.py`를 돌리면 `catalog.json`과 이 README가 재생성된다.
3. 커밋·푸시 전에 `git pull --rebase`. 각자 자기 파일만 건드리므로 동시 작업해도 충돌이 없다.
   생성 파일(`catalog.json`·README)에서 충돌이 나면 아무 쪽이나 받고 빌더를 다시 돌리면 끝이다.
4. 같은 스크립트를 고칠 때는 만든 쪽이 먼저 고치고, 다른 쪽은 raw로 받아 sha256 확인 후 쓴다.
   고친 뒤에는 빌더를 다시 돌려 해시를 갱신한다.

구매·결제·삭제·송금·비밀번호·인증번호는 어떤 스크립트도 자동 실행하지 않는다.
자기 값(방 이름·기기·금액·계정)은 실행 시 인자/환경변수로만 넣고 저장소에 커밋하지 않는다.
카탈로그 해시 검증: `python3 tools/check_scripts_catalog.py`
"""


def main():
    check_only = "--check" in sys.argv
    try:
        catalog = build()
    except (ValueError, json.JSONDecodeError) as e:
        print("카탈로그 합치기 실패:", e)
        return 1
    catalog_text = json.dumps(catalog, ensure_ascii=False, indent=2) + "\n"
    readme_text = render_readme(catalog)
    targets = [(ROOT / "scripts/catalog.json", catalog_text),
               (ROOT / "scripts/README.md", readme_text)]
    stale = [str(p) for p, text in targets
             if not p.exists() or p.read_text(encoding="utf-8") != text]
    if check_only:
        print(f"스크립트 카탈로그 {len(catalog['scripts'])}개 "
              + ("OK" if not stale else "오래됨: " + ", ".join(stale)))
        return 1 if stale else 0
    for p, text in targets:
        p.write_text(text, encoding="utf-8")
    print(f"스크립트 카탈로그 {len(catalog['scripts'])}개 합침 OK "
          f"({', '.join(s['id'] for s in catalog['scripts'])})")
    return 0


if __name__ == "__main__":
    sys.exit(main())
