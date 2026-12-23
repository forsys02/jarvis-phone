#!/usr/bin/env python3
"""Verify a Nyangson APK against MANIFEST and optionally compare a rebuild.

The comparison hashes APK zip entry contents while ignoring signature files
and zip timestamps.  It therefore checks dex/resources/manifest content
identity, but does not claim whole-APK byte-for-byte reproducible builds.
"""
import argparse
import hashlib
import json
import sys
import zipfile
from pathlib import Path

SIGNATURE_SUFFIXES = (".SF", ".RSA", ".DSA", ".EC")


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def entry_hashes(path: Path) -> dict[str, str]:
    result: dict[str, str] = {}
    with zipfile.ZipFile(path) as zf:
        for info in zf.infolist():
            name = info.filename
            if name.endswith("/"):
                continue
            upper = name.upper()
            if upper.startswith("META-INF/") and upper.endswith(SIGNATURE_SUFFIXES):
                continue
            if upper == "META-INF/MANIFEST.MF":
                continue
            result[name] = hashlib.sha256(zf.read(name)).hexdigest()
    return result


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("apk", type=Path)
    parser.add_argument("--manifest", type=Path)
    parser.add_argument("--compare", type=Path, help="rebuilt APK to compare entry contents with")
    args = parser.parse_args()

    if not args.apk.is_file():
        print(f"FAIL apk not found: {args.apk}")
        return 2

    digest = sha256_file(args.apk)
    print(f"apk={args.apk}")
    print(f"sha256={digest}")

    ok = True
    if args.manifest:
        manifest = json.loads(args.manifest.read_text(encoding="utf-8"))
        expected = str(manifest.get("sha256", "")).lower()
        print(f"manifest_version={manifest.get('version', '?')}")
        print(f"manifest_sha256={expected or '(missing)'}")
        if expected != digest:
            print("FAIL MANIFEST sha256 mismatch; do not install")
            ok = False
        else:
            print("OK MANIFEST sha256 match")

    entries = entry_hashes(args.apk)
    print(f"entries={len(entries)} (signature files and zip timestamps excluded)")
    for name in sorted(entries):
        print(f"entry {entries[name]}  {name}")

    if args.compare:
        if not args.compare.is_file():
            print(f"FAIL compare apk not found: {args.compare}")
            return 2
        other = entry_hashes(args.compare)
        names = sorted(set(entries) | set(other))
        differing = [n for n in names if entries.get(n) != other.get(n)]
        if differing:
            ok = False
            print("FAIL rebuilt APK entry contents differ:")
            for name in differing:
                print(f"  {name}: distributed={entries.get(name, '(missing)')} rebuilt={other.get(name, '(missing)')}")
        else:
            print("OK rebuilt APK entry contents match (whole-file bytes/signature may still differ)")

    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
