#!/usr/bin/env bash
# 냥손 수동 빌드: aapt2 -> javac -> d8 -> zipalign -> apksigner. 외부 의존성 0.
set -euo pipefail
cd "$(dirname "$0")"

export JAVA_HOME="${JAVA_HOME:-$HOME/android-tools/jdk}"
export PATH="$JAVA_HOME/bin:$PATH"  # d8/apksigner 래퍼가 java를 PATH에서 찾는다
SDK="${ANDROID_SDK_ROOT:-$HOME/android-tools/sdk}"
BT="$SDK/build-tools/36.0.0"
[ -d "$BT" ] || BT="$SDK/build-tools/37.0.0"
ANDROID_JAR="$SDK/platforms/android-37.0/android.jar"
OUT_DIR="$(cd .. && pwd)/dist"
DOCS_DIR="$(cd .. && pwd)/docs"
APK="$OUT_DIR/nyangson-0.7.0.apk"
KEYSTORE="$PWD/nyangson.keystore"
# 주의: 아래 비밀번호는 실제 비밀이 아니다. 사이드로드 개발용 기본값이며,
# 정식 배포 시에는 자기 키스토어+비밀번호로 교체할 것 (README 참고).
KS_PASS="${NYANGSON_KS_PASS:-nyangson-dev}"
KEY_ALIAS="nyangson"

mkdir -p build/gen build/classes build/dex "$OUT_DIR"
rm -rf build/gen/* build/classes/* build/dex/*

echo "[1/6] aapt2 compile+link"
"$BT/aapt2" compile --dir res -o build/res.zip
"$BT/aapt2" link -o build/unsigned.apk \
  -I "$ANDROID_JAR" \
  --manifest AndroidManifest.xml \
  --java build/gen \
  build/res.zip

echo "[2/6] javac"
find src build/gen -name '*.java' > build/sources.txt
# bootclasspath로 android.jar를 깔면 람다 메타팩토리가 없어 깨진다. classpath로 참조만 한다.
"$JAVA_HOME/bin/javac" -source 8 -target 8 -encoding UTF-8 -nowarn \
  -classpath "$ANDROID_JAR" \
  -d build/classes @build/sources.txt

echo "[3/6] d8"
"$BT/d8" --lib "$ANDROID_JAR" --min-api 26 --output build/dex \
  $(find build/classes -name '*.class')
"$JAVA_HOME/bin/jar" uf build/unsigned.apk -C build/dex classes.dex

echo "[4/6] zipalign"
"$BT/zipalign" -f 4 build/unsigned.apk build/aligned.apk

if [ ! -f "$KEYSTORE" ]; then
  echo "[5/6] keystore 생성 (개발용 기본 비밀번호, 비밀 아님)"
  "$JAVA_HOME/bin/keytool" -genkeypair -v \
    -keystore "$KEYSTORE" -storepass "$KS_PASS" -keypass "$KS_PASS" \
    -alias "$KEY_ALIAS" -keyalg RSA -keysize 2048 -validity 10000 \
    -dname "CN=Nyangson, O=JarvisPhone, C=KR"
else
  echo "[5/6] keystore 재사용"
fi

echo "[6/6] apksigner sign+verify"
"$BT/apksigner" sign --ks "$KEYSTORE" --ks-pass "pass:$KS_PASS" \
  --key-pass "pass:$KS_PASS" --ks-key-alias "$KEY_ALIAS" \
  --out "$APK" build/aligned.apk
"$BT/apksigner" verify --verbose "$APK"
"$BT/aapt2" dump badging "$APK" | head -n 5 || true

# GitHub Pages(docs/)에서 바로 받게 복사하고 MANIFEST sha256을 맞춘다.
mkdir -p "$DOCS_DIR"
cp "$APK" "$DOCS_DIR/nyangson-0.7.0.apk"
SHA256="$(sha256sum "$APK" | cut -d' ' -f1)"
if command -v python3 >/dev/null 2>&1 && [ -f "$DOCS_DIR/MANIFEST.json" ]; then
  SHA256="$SHA256" MANIFEST="$DOCS_DIR/MANIFEST.json" python3 - <<'PY'
import json, os
path = os.environ["MANIFEST"]
with open(path, encoding="utf-8") as f:
    manifest = json.load(f)
manifest["sha256"] = os.environ["SHA256"]
manifest["apk_url"] = "nyangson-0.7.0.apk"
with open(path, "w", encoding="utf-8") as f:
    json.dump(manifest, f, ensure_ascii=False, indent=2)
    f.write("\n")
PY
else
  echo "주의: python3/MANIFEST.json이 없어 sha256을 손으로 채워야 한다: $SHA256"
fi

ls -l "$APK" "$DOCS_DIR/nyangson-0.7.0.apk"
sha256sum "$APK" "$DOCS_DIR/nyangson-0.7.0.apk"
echo "완료: $APK (+ docs/ 복사, MANIFEST sha256=$SHA256)"
