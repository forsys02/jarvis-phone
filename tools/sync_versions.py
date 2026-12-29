#!/usr/bin/env python3
"""구성요소별 버전 분리·자동 전파.

버전 원본은 저장소 루트 versions.json 하나다. APK·릴레이·관제 공간 안내·
프로토콜은 숫자가 서로 같을 필요가 없고, 바뀐 구성요소만 올린다.
특히 관제 메뉴 안내는 space 버전이 바뀔 때만 공간 갱신 대상이다.
APK나 릴레이만 바뀌었다고 공간을 다시 만들지 않는다.

사용:
  python3 tools/sync_versions.py                 # versions.json -> 전 파일 전파
  python3 tools/sync_versions.py --check         # 어긋난 곳만 보고(수정 없음)
  python3 tools/sync_versions.py bump relay      # 릴레이 patch +1 후 전파
  python3 tools/sync_versions.py bump apk minor  # APK minor +1, version_code +1
  python3 tools/sync_versions.py bump space      # 관제 안내 patch +1
  python3 tools/sync_versions.py bump protocol   # 프로토콜 patch +1
  python3 tools/sync_versions.py show            # 현재 구성요소 버전 표시
  python3 tools/sync_versions.py gate            # 전수 검색 게이트만 실행
  python3 tools/sync_versions.py gate --showcase <apps_showcase.html 경로>

전파 대상: relay/relay.py 상수, relay/test_relay.py 기대값,
docs/relay.py(릴레이 자동 업데이트 배포본 복사본)+docs/bootstrap_relay.py
(옛 릴레이 한 줄 끌어올리기)+MANIFEST relay_url·relay_sha256·bootstrap_url,
android/AndroidManifest.xml, docs/MANIFEST.json(sha256은 보존),
docs/index.html·install.html 정적 폴백(x 표기), README·blueprint·
android/README·relay/README의 현재 버전 줄과 APK 파일명.
과거 이력에 적힌 옛 버전 표기는 건드리지 않는다.

전수 검색 게이트(sync/check/bump 뒤 자동 실행, 실패 시 종료 코드 1):
대상은 README.md·docs/index.html·docs/install.html·docs/MANIFEST.json과
--showcase로 준 쇼케이스 파일이다. 판정 기준은 다음과 같다.
  통과: 현재값(apk/relay/space/pc) exact, 또는 현재 계열 x 표기(0.11.x 등).
  역사 기록(목록화하되 실패 아님): MANIFEST notes 안의 변경 이력,
    실측·도입·이하 문맥의 옛 버전, 제목 괄호 안 도입 버전.
  실패: 그 외 현재값과 다른 세부 버전 전부. 정적 폴백
    (data-manifest-version·manifestMeta)은 예외가 없어 x 표기만 통과하고
    현재값 exact도 실패다(다음 bump에서 바로 낡기 때문).
    '현재' 바로 뒤 버전은 역사 문맥이어도 현재값/x가 아니면 실패다.
  쇼케이스는 냥손 항목의 version/subver 줄만 본다(타 앱 버전 제외).
"""
import argparse
import base64
import hashlib
import json
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
VERSIONS = ROOT / "versions.json"
COMPONENTS = ("apk", "relay", "space", "protocol", "pc")
SIGNATURE_FIELDS = ("signature", "signature_b64", "signed_payload_b64",
                    "signature_alg", "signing_key_fingerprint")


def manifest_payload_bytes(manifest):
    """서명 대상 바이트(sign_manifest.py와 같은 규격)."""
    payload = {k: v for k, v in manifest.items()
               if k not in ("signature", "signature_b64",
                            "signed_payload_b64")}
    return json.dumps(payload, sort_keys=True, separators=(",", ":"),
                      ensure_ascii=False).encode("utf-8")


def strip_stale_signature(manifest):
    """payload와 어긋난 낡은 서명을 제거한다. 제거했으면 True.

    MANIFEST 필드가 바뀌면 기존 서명은 더 이상 payload와 맞지 않으므로
    남겨 두면 릴레이가 거부한다. sync 뒤 tools/sign_manifest.py로
    재서명해야 한다."""
    if not any(k in manifest for k in SIGNATURE_FIELDS):
        return False
    try:
        signed_payload = base64.b64decode(
            manifest.get("signed_payload_b64") or "", validate=True)
    except Exception:
        signed_payload = None
    if signed_payload == manifest_payload_bytes(manifest) \
            and manifest.get("signature_b64"):
        return False
    for key in SIGNATURE_FIELDS:
        manifest.pop(key, None)
    return True


def load():
    with open(VERSIONS, encoding="utf-8") as f:
        return json.load(f)


def save(data):
    with open(VERSIONS, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)
        f.write("\n")


def bump_version(v, part):
    parts = [int(x) for x in v.split(".")]
    if len(parts) == 2:  # 프로토콜 1.0 형식은 2자리 유지
        if part == "major":
            return "%d.0" % (parts[0] + 1)
        return "%d.%d" % (parts[0], parts[1] + 1)
    while len(parts) < 3:
        parts.append(0)
    if part == "major":
        parts = [parts[0] + 1, 0, 0]
    elif part == "minor":
        parts = [parts[0], parts[1] + 1, 0]
    else:
        parts[2] += 1
    return ".".join(str(n) for n in parts)


def xform(version):
    """0.11.47 -> 0.11.x (설명서·정적 폴백 표기)."""
    parts = version.split(".")
    return ".".join(parts[:2] + ["x"]) if len(parts) >= 3 else version


# 게이트 대상(저장소 안). 쇼케이스는 --showcase로 따로 받는다.
GATE_TARGETS = ("README.md", "docs/index.html", "docs/install.html",
                "docs/MANIFEST.json")
# v0.11.x 같은 v 접두도 잡되, 127.0.0.1 같은 IP는 잡지 않는다.
VERSION_RE = re.compile(r"(?<![0-9A-Za-z.])v?(0\.\d+\.(?:\d+|x))(?![0-9])")
HISTORY_MARKERS = ("실측", "도입", "이하")
FALLBACK_MARKERS = ("data-manifest-version", "manifestMeta")


def _is_history_line(line):
    if any(marker in line for marker in HISTORY_MARKERS):
        return True
    # 제목 괄호 안 도입 버전: "### 설치 모드 허가증 (0.6.0)"
    return bool(re.match(r"#{1,4}\s", line)) and "(" in line


def scan_gate_text(label, text, currents, showcase=False):
    """(검사 건수, 실패 [(줄,값,사유)], 역사 [(줄,값)])를 돌려준다."""
    current_set = set(currents.values())
    x_set = {xform(v) for v in currents.values()}
    fails, history, checked = [], [], 0
    lines = text.splitlines()
    # MANIFEST notes 구간(변경 이력)과 서명 인코딩 줄은 역사/제외로 구분한다.
    notes_range = None
    if label.endswith("MANIFEST.json"):
        start = next((i for i, ln in enumerate(lines)
                      if '"notes"' in ln), None)
        if start is not None:
            end = next((i for i in range(start + 1, len(lines))
                        if lines[i].strip() in ("],", "]")), len(lines) - 1)
            notes_range = (start, end)
    # 쇼케이스: 냥손 항목(name 줄에 냥손) 뒤 version/subver 줄만 검사한다.
    showcase_lines = set()
    if showcase:
        for i, ln in enumerate(lines):
            if "name:" in ln and "냥손" in ln:
                for j in range(i, min(i + 5, len(lines))):
                    if "version:" in lines[j] or "subver:" in lines[j]:
                        showcase_lines.add(j)
    for i, line in enumerate(lines):
        if showcase and i not in showcase_lines:
            continue
        if '"signed_payload_b64"' in line or '"signature_b64"' in line:
            continue  # 인코딩된 서명 페이로드, 표시 버전이 아니다
        if '"pc_bg_addon_version"' in line:
            continue  # 제3자 애드온 고정 버전, 우리 구성요소 버전이 아니다
        for match in VERSION_RE.finditer(line):
            value = match.group(1)
            checked += 1
            in_notes = notes_range and notes_range[0] <= i <= notes_range[1]
            is_fallback = any(m in line for m in FALLBACK_MARKERS)
            # '현재 0.10.1'처럼 현재를 주장하는 옛 숫자는 역사 문맥이어도 실패.
            claims_current = bool(re.search(
                r"현재\s*(?:버전\s*)?" + re.escape(value), line))
            if value in x_set:
                continue
            if is_fallback:
                fails.append((i + 1, value,
                              "정적 폴백은 x 표기만 통과(예외 없음)"))
            elif value in current_set:
                continue
            elif claims_current:
                fails.append((i + 1, value, "'현재' 표기인데 현재값과 다름"))
            elif in_notes or _is_history_line(line):
                history.append((i + 1, value))
            else:
                fails.append((i + 1, value, "현재값과 다른 옛 세부 버전"))
    return checked, fails, history


def run_gate(data, showcase_paths=()):
    """전수 검색 게이트. 실패가 있으면 False."""
    currents = {c: data[c]["version"] for c in ("apk", "relay", "space", "pc")}
    targets = [(rel, ROOT / rel, False) for rel in GATE_TARGETS]
    targets += [(str(p), Path(p), True) for p in showcase_paths]
    total_checked, total_fails, total_history = 0, 0, 0
    print("게이트 기준: 현재값 exact/x 표기 통과 · 역사 기록(notes/실측/도입/"
          "이하/제목 괄호)은 목록화만 · 그 외 옛 세부 버전은 실패 · "
          "정적 폴백은 x 표기만 통과(예외 없음)")
    print("게이트 현재값: " + " ".join(
        "%s=%s" % kv for kv in currents.items()))
    for label, path, showcase in targets:
        if not path.exists():
            print("게이트 실패: %s 파일 없음" % label)
            total_fails += 1
            continue
        checked, fails, history = scan_gate_text(
            label, path.read_text(encoding="utf-8"), currents,
            showcase=showcase)
        total_checked += checked
        total_fails += len(fails)
        total_history += len(history)
        for lineno, value, reason in fails:
            print("게이트 실패: %s:%d %s (%s)" % (label, lineno, value, reason))
        if history:
            print("게이트 역사 기록: %s %d건 %s" % (
                label, len(history),
                " ".join("%d:%s" % item for item in history)))
    print("게이트 검색 파일 %d개 · 버전 표기 %d건 · 역사 기록 %d건 · "
          "불일치 %d건 · %s" % (
              len(targets), total_checked, total_history, total_fails,
              "실패" if total_fails else "통과"))
    return total_fails == 0


class Sync:
    def __init__(self, data, check=False):
        self.apk = data["apk"]["version"]
        self.code = int(data["apk"]["version_code"])
        self.relay = data["relay"]["version"]
        self.space = data["space"]["version"]
        self.protocol = data["protocol"]["version"]
        self.pc = data.get("pc", {}).get("version", "0.2.0")
        self.check = check
        self.changed = []
        self.drift = []
        self.manifest_needs_resign = False

    def edit(self, rel, subs):
        """subs: [(regex, replacement)] — 매치가 없으면 어긋남으로 기록."""
        path = ROOT / rel
        text = path.read_text(encoding="utf-8")
        new = text
        for pattern, repl in subs:
            new, n = re.subn(pattern, repl, new, flags=re.M)
            if n == 0:
                self.drift.append("%s: 패턴 없음 %s" % (rel, pattern[:60]))
        if new != text:
            self.changed.append(rel)
            if not self.check:
                path.write_text(new, encoding="utf-8")

    def run(self):
        apk_file = "nyangson-%s.apk" % self.apk
        # 냥손PC Cargo 버전: [package]의 첫 version만 바꾼다.
        # 의존성 version 줄까지 바꾸면 windows-sys 같은 핀이 깨진다.
        cargo_path = ROOT / "pc-nyangson/app/Cargo.toml"
        if cargo_path.exists():
            cargo_text = cargo_path.read_text(encoding="utf-8")
            cargo_new, n = re.subn(r'^version = "[^"]*"',
                                   'version = "%s"' % self.pc,
                                   cargo_text, count=1, flags=re.M)
            if n == 0:
                self.drift.append("pc-nyangson/app/Cargo.toml: version 패턴 없음")
            elif cargo_new != cargo_text:
                self.changed.append("pc-nyangson/app/Cargo.toml")
                if not self.check:
                    cargo_path.write_text(cargo_new, encoding="utf-8")
        # 릴레이 상수 (릴레이만 복사해 가도 동작하게 상수로 박는다)
        self.edit("relay/relay.py", [
            (r'^VERSION = "[^"]*"', 'VERSION = "%s"' % self.relay),
            (r'^BLUEPRINT_VERSION = "[^"]*".*$',
             'BLUEPRINT_VERSION = "%s"  # 관제 공간 안내 버전. 안내가 바뀔 때만 올리고, 그때만 공간 갱신 대상' % self.space),
            (r'^SPACE_VERSION = .*$',
             'SPACE_VERSION = BLUEPRINT_VERSION  # 같은 값의 별칭'),
            (r'^PROTOCOL_VERSION = "[^"]*".*$',
             'PROTOCOL_VERSION = "%s"  # APK-릴레이 규약. 메이저가 다르면 호환 불가' % self.protocol),
        ])
        self.edit("relay/test_relay.py", [
            (r'(body\["version"\], )"[^"]*"', r'\g<1>"%s"' % self.relay),
            (r'(body\["blueprint_version"\], )"[^"]*"', r'\g<1>"%s"' % self.space),
            (r'(body\["space_prompt_version"\], )"[^"]*"', r'\g<1>"%s"' % self.space),
            (r'(cap\["catalog_version"\], )"[^"]*"', r'\g<1>"%s"' % self.space),
        ])
        # APK 매니페스트
        self.edit("android/AndroidManifest.xml", [
            (r'android:versionCode="\d+"', 'android:versionCode="%d"' % self.code),
            (r'android:versionName="[^"]*"', 'android:versionName="%s"' % self.apk),
        ])
        # 문서 현재 버전 줄 + APK 파일명 (이력 표기는 패턴이 달라 안 건드림)
        self.edit("README.md", [
            (r'^구성요소 버전 —.*$',
             '구성요소 버전 — APK **%s** (내부 배포, 소스에서 자기 서명키로 빌드) · PC **%s** (직접 HTTPS 8989, 출발지 서명+토큰) · 릴레이 **%s** · 관제 공간 안내 **%s** · 프로토콜 **%s** '
             '(숫자는 따로 올린다. 원본은 `versions.json`, 전파는 `tools/sync_versions.py`)' % (
                 self.apk, self.pc, self.relay, self.space, self.protocol)),
            (r'nyangson-[0-9][^)\s`]*\.apk', apk_file),
            (r'^(## 기능 카탈로그 — 관제 Muse는 여기서 확인 \()[^)]*(\))',
             r'\g<1>%s\g<2>' % self.space),
        ])
        self.edit("docs/blueprint.md", [
            (r'^# 냥손 자비스 — 설계도 \(단계1, 관제 안내 [^)]*\)',
             '# 냥손 자비스 — 설계도 (단계1, 관제 안내 %s)' % self.space),
            (r'^구성요소 버전 —.*$',
             '구성요소 버전 — APK **%s** · 릴레이 **%s** · 관제 공간 안내 **%s** · 프로토콜 **%s**. '
             '숫자는 서로 같을 필요가 없고 바뀐 것만 올린다. 관제 메뉴 안내는 안내 버전이 바뀔 때만 공간을 갱신한다.' % (
                 self.apk, self.relay, self.space, self.protocol)),
            (r'^(## 기능 카탈로그 — 관제 Muse는 여기서 확인 \()[^)]*(\))',
             r'\g<1>%s\g<2>' % self.space),
        ])
        self.edit("android/README.md", [
            (r'^# 냥손 \(Nyangson\) [^ ]+ —', '# 냥손 (Nyangson) %s —' % self.apk),
            (r'nyangson-[0-9][^)\s`]*\.apk', apk_file),
        ])
        self.edit("relay/README.md", [
            (r'^현재 릴레이 버전 —.*$',
             '현재 릴레이 버전 — 릴레이 **%s** · 관제 공간 안내 **%s** · 프로토콜 **%s** '
             '(`versions.json` 원본, `tools/sync_versions.py` 전파. health로 공간 업데이트 버튼에 제공)' % (
                 self.relay, self.space, self.protocol)),
        ])
        # 설치 페이지 정적 폴백은 세부 숫자를 박지 않는다. MANIFEST를
        # 읽은 JS가 실제값을 표시하고, 폴백은 x 표기라 bump에도 안 낡는다.
        for page in ("docs/index.html", "docs/install.html"):
            self.edit(page, [
                (r'(data-manifest-version="apk_version">)[^<]*(</b>)',
                 r'\g<1>%s\g<2>' % xform(self.apk)),
                (r'(data-manifest-version="relay_version">)[^<]*(</b>)',
                 r'\g<1>%s\g<2>' % xform(self.relay)),
                (r'(data-manifest-version="space_version">)[^<]*(</b>)',
                 r'\g<1>%s\g<2>' % xform(self.space)),
                (r'(data-manifest-version="pc_exe_version">)[^<]*(</b>)',
                 r'\g<1>%s\g<2>' % xform(self.pc)),
                (r"(textContent = 'APK 버전 )[^']*(')",
                 r'\g<1>%s\g<2>' % xform(self.apk)),
            ])
        # 릴레이 자동 업데이트 배포본: relay/relay.py를 docs/relay.py로
        # 복사해 Pages로 서빙하고, 해시를 MANIFEST에 박는다. 릴레이는
        # 이 해시가 일치할 때만 스스로 교체한다. docs/relay.py는 생성
        # 파일이라 직접 고치지 않는다.
        relay_bytes = (ROOT / "relay/relay.py").read_bytes()
        relay_sha = hashlib.sha256(relay_bytes).hexdigest()
        dist = ROOT / "docs/relay.py"
        if not dist.exists() or dist.read_bytes() != relay_bytes:
            self.changed.append("docs/relay.py")
            if not self.check:
                dist.write_bytes(relay_bytes)
        # 부트스트랩 배포본: 옛 릴레이를 한 줄로 끌어올리는 도구도 Pages로
        # 서빙한다. tools/bootstrap_relay.py가 원본, docs/ 복사본은 생성 파일.
        boot_bytes = (ROOT / "tools/bootstrap_relay.py").read_bytes()
        boot_sha = hashlib.sha256(boot_bytes).hexdigest()
        boot_dist = ROOT / "docs/bootstrap_relay.py"
        if not boot_dist.exists() or boot_dist.read_bytes() != boot_bytes:
            self.changed.append("docs/bootstrap_relay.py")
            if not self.check:
                boot_dist.write_bytes(boot_bytes)
        # keepalive 배포본: 1분 크론이 한 줄로 실행하는 가벼운 스크립트.
        # tools/keepalive.py가 원본, docs/ 복사본은 생성 파일.
        keep_bytes = (ROOT / "tools/keepalive.py").read_bytes()
        keep_sha = hashlib.sha256(keep_bytes).hexdigest()
        keep_dist = ROOT / "docs/keepalive.py"
        if not keep_dist.exists() or keep_dist.read_bytes() != keep_bytes:
            self.changed.append("docs/keepalive.py")
            if not self.check:
                keep_dist.write_bytes(keep_bytes)
        # 진단 보고 배포본: 릴레이가 죽어도 도는 독립 스크립트.
        # tools/diagnose.py가 원본, docs/ 복사본은 생성 파일.
        diag_bytes = (ROOT / "tools/diagnose.py").read_bytes()
        diag_sha = hashlib.sha256(diag_bytes).hexdigest()
        diag_dist = ROOT / "docs/diagnose.py"
        if not diag_dist.exists() or diag_dist.read_bytes() != diag_bytes:
            self.changed.append("docs/diagnose.py")
            if not self.check:
                diag_dist.write_bytes(diag_bytes)
        # 설치 스크립트 배포본: 소스 복제 설치 본체. tools/install.py가
        # 원본, docs/ 복사본은 생성 파일.
        inst_bytes = (ROOT / "tools/install.py").read_bytes()
        inst_sha = hashlib.sha256(inst_bytes).hexdigest()
        inst_dist = ROOT / "docs/install.py"
        if not inst_dist.exists() or inst_dist.read_bytes() != inst_bytes:
            self.changed.append("docs/install.py")
            if not self.check:
                inst_dist.write_bytes(inst_bytes)
        # 퀵터널 감독자 배포본: 설치 시 한 줄로 내려받아 1분 cron에 건다.
        sup_bytes = (ROOT / "tools/tunnel_supervisor.py").read_bytes()
        sup_sha = hashlib.sha256(sup_bytes).hexdigest()
        sup_dist = ROOT / "docs/tunnel_supervisor.py"
        if not sup_dist.exists() or sup_dist.read_bytes() != sup_bytes:
            self.changed.append("docs/tunnel_supervisor.py")
            if not self.check:
                sup_dist.write_bytes(sup_bytes)
        # 관제 껍데기 소스 번들: 프론트+백엔드 참조 구현이 docs/에
        # 그대로 배포되고, 해시가 MANIFEST에 박혀 설치 Muse가 검증 후
        # 복사한다(손구현·미러 금지 강제 장치).
        shell_sha = hashlib.sha256(
            (ROOT / "docs/control-shell-reference.tsx").read_bytes()
        ).hexdigest()
        backend_sha = hashlib.sha256(
            (ROOT / "docs/control-shell-backend-reference.ts").read_bytes()
        ).hexdigest()
        # 냥손PC 공식 exe 배포본 해시 (공간 개인화의 검증 게이트)
        pc_exe = ROOT / "docs/pc-nyangson.exe"
        pc_exe_sha = (hashlib.sha256(pc_exe.read_bytes()).hexdigest()
                      if pc_exe.exists() else "")
        # MANIFEST: 구성요소별 최신 버전 랑데부 비콘. APK sha256/notes는 보존.
        mpath = ROOT / "docs/MANIFEST.json"
        manifest = json.loads(mpath.read_text(encoding="utf-8"))
        before = json.dumps(manifest, sort_keys=True)
        manifest.update({
            "version": self.apk,            # 옛 판독기 호환: APK 버전
            "apk_version": self.apk,
            "apk_version_code": self.code,
            "relay_version": self.relay,
            "space_version": self.space,
            "protocol_version": self.protocol,
            "apk_url": "internal://not-in-repo",
            "relay_url": "relay.py",
            "relay_sha256": relay_sha,
            "bootstrap_url": "bootstrap_relay.py",
            "bootstrap_sha256": boot_sha,
            "keepalive_url": "keepalive.py",
            "keepalive_sha256": keep_sha,
            "diagnose_url": "diagnose.py",
            "diagnose_sha256": diag_sha,
            "install_url": "install.py",
            "install_sha256": inst_sha,
            "supervisor_url": "tunnel_supervisor.py",
            "supervisor_sha256": sup_sha,
            "control_shell_url": "control-shell-reference.tsx",
            "control_shell_sha256": shell_sha,
            "control_backend_url": "control-shell-backend-reference.ts",
            "control_backend_sha256": backend_sha,
            "pc_exe_url": "internal://not-in-repo",
            "pc_exe_sha256": pc_exe_sha,
            "pc_exe_version": self.pc,
            "pc_source_version": self.pc,
        })
        # 필드가 바뀌었거나 서명이 낡았으면 서명을 제거해 재서명을 강제한다.
        if strip_stale_signature(manifest):
            self.manifest_needs_resign = True
        if json.dumps(manifest, sort_keys=True) != before:
            self.changed.append("docs/MANIFEST.json")
            if not self.check:
                with open(mpath, "w", encoding="utf-8") as f:
                    json.dump(manifest, f, ensure_ascii=False, indent=2)
                    f.write("\n")
        return self.changed, self.drift


def main():
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("cmd", nargs="?", default="sync",
                    choices=["sync", "check", "show", "bump", "gate"])
    ap.add_argument("component", nargs="?", choices=COMPONENTS)
    ap.add_argument("part", nargs="?", default="patch",
                    choices=["patch", "minor", "major"])
    ap.add_argument("--check", action="store_true")
    ap.add_argument("--showcase", action="append", default=[],
                    metavar="PATH",
                    help="쇼케이스 파일(apps_showcase.html)도 게이트에 포함")
    args = ap.parse_args()
    data = load()
    if args.cmd == "gate":
        return 0 if run_gate(data, args.showcase) else 1
    if args.cmd == "show":
        for c in COMPONENTS:
            extra = " (code %s)" % data[c]["version_code"] if c == "apk" else ""
            print("%s %s%s" % (c, data[c]["version"], extra))
        return 0
    if args.cmd == "bump":
        if not args.component:
            ap.error("bump에는 구성요소가 필요하다: apk|relay|space|protocol|pc")
        old = data[args.component]["version"]
        data[args.component]["version"] = bump_version(old, args.part)
        if args.component == "apk":
            data["apk"]["version_code"] = int(data["apk"]["version_code"]) + 1
        save(data)
        print("%s %s -> %s" % (args.component, old, data[args.component]["version"]))
        if args.component == "space":
            print("관제 안내가 바뀌었으니 기존 공간 갱신 안내 대상이다.")
        else:
            print("관제 안내(space)는 그대로다. 공간 갱신은 필요 없다.")
    check = args.check or args.cmd == "check"
    sync = Sync(data, check=check)
    changed, drift = sync.run()
    for rel in changed:
        print("%s %s" % ("어긋남" if check else "전파", rel))
    for d in drift:
        print("주의:", d)
    if sync.manifest_needs_resign:
        print("MANIFEST 서명이 제거됐다(낡은 서명 방지). "
              "tools/sign_manifest.py로 재서명해야 릴레이가 받는다.")
    # 전파 뒤 전수 검색 게이트: 옛 세부 버전이 남으면 동기화 실패다.
    # check 모드에서는 전파 전 파일 상태 그대로 게이트를 돌린다.
    gate_ok = run_gate(data, args.showcase)
    if check and (changed or drift):
        return 1
    if not gate_ok:
        print("동기화 실패: 전수 검색 게이트 불일치가 남아 있다(위 목록).")
        return 1
    print("%s: apk=%s relay=%s space=%s protocol=%s pc=%s" % (
        "동기화 확인 완료(수정 없음)" if check else "동기화 완료",
        data["apk"]["version"], data["relay"]["version"],
        data["space"]["version"], data["protocol"]["version"],
        data.get("pc", {}).get("version", "-")))
    return 0


if __name__ == "__main__":
    sys.exit(main())
