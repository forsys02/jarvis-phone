#!/usr/bin/env bash
# 냥손 수동 빌드: aapt2 -> javac -> d8 -> zipalign -> apksigner.
# page2 내장 ADB 의존성(libadb-android/spake2/BouncyCastle 최소 부분)은
# 버전+SHA-256 고정으로 내려받아 해시를 검증한 뒤에만 쓴다. 저장소에는 넣지 않는다.
set -euo pipefail
cd "$(dirname "$0")"

# APK 버전은 루트 versions.json이 원본이다(릴레이/공간 안내와 따로 올린다).
# 빌드 전에 전파해서 AndroidManifest·문서 링크·MANIFEST 필드를 맞춘다.
python3 ../tools/sync_versions.py >/dev/null
VERSION="$(python3 -c 'import json;print(json.load(open("../versions.json"))["apk"]["version"])')"
export JAVA_HOME="${JAVA_HOME:-$HOME/android-tools/jdk}"
export PATH="$JAVA_HOME/bin:$PATH"  # d8/apksigner 래퍼가 java를 PATH에서 찾는다
SDK="${ANDROID_SDK_ROOT:-$HOME/android-tools/sdk}"
BT="$SDK/build-tools/36.0.0"
[ -d "$BT" ] || BT="$SDK/build-tools/37.0.0"
ANDROID_JAR="$SDK/platforms/android-37.0/android.jar"
OUT_DIR="$(cd .. && pwd)/dist"
DOCS_DIR="$(cd .. && pwd)/docs"
APK="$OUT_DIR/nyangson-$VERSION.apk"
KEYSTORE="$PWD/nyangson.keystore"
DEPS="$PWD/deps"
# 주의: 아래 비밀번호는 실제 비밀이 아니다. 사이드로드 개발용 기본값이며,
# 정식 배포 시에는 자기 키스토어+비밀번호로 교체할 것 (README 참고).
KS_PASS="${NYANGSON_KS_PASS:-nyangson-dev}"
KEY_ALIAS="nyangson"

# ---- page2 의존성 (버전+해시 고정) ----
# libadb-android 3.1.1 (Apache-2.0, https://github.com/MuntashirAkon/libadb-android)
LIBADB_URL="https://jitpack.io/com/github/MuntashirAkon/libadb-android/3.1.1/libadb-android-3.1.1.aar"
LIBADB_SHA="e6fcb495a20a507ca4a125afc9c554e838a84b3a15fbcc29f7deafd0f88bbb58"
# spake2-android 2.2.1 (https://github.com/MuntashirAkon/spake2-java)
SPAKE2_URL="https://jitpack.io/com/github/MuntashirAkon/spake2-java/spake2-android/2.2.1/spake2-android-2.2.1.aar"
SPAKE2_SHA="8798fb6c04b5d53a6307ed9481e9afe563227abd4e8b9e917c8514fa850071bb"
# BouncyCastle bcprov 1.81: libadb가 쓰는 AES-GCM/HKDF/SHA256/Base64 부분만 추린다.
BCPROV_URL="https://repo1.maven.org/maven2/org/bouncycastle/bcprov-jdk15to18/1.81/bcprov-jdk15to18-1.81.jar"
BCPROV_SHA="0ef9c4d9536719aaa1c92a7c694d87981fa9d4d64dd9479cc322a08aebbc651e"

fetch_dep() {  # $1=url $2=sha256 $3=dest
  if [ -f "$3" ] && echo "$2  $3" | sha256sum -c - >/dev/null 2>&1; then
    return 0
  fi
  echo "의존성 다운로드: $3"
  curl -fsSL -o "$3.tmp" "$1"
  echo "$2  $3.tmp" | sha256sum -c -
  mv "$3.tmp" "$3"
}

mkdir -p build/gen build/classes build/dex "$OUT_DIR" "$DEPS"
rm -rf build/gen/* build/classes/* build/dex/*

echo "[0/6] page2 의존성 준비 (해시 검증)"
fetch_dep "$LIBADB_URL" "$LIBADB_SHA" "$DEPS/libadb-android-3.1.1.aar"
fetch_dep "$SPAKE2_URL" "$SPAKE2_SHA" "$DEPS/spake2-android-2.2.1.aar"
fetch_dep "$BCPROV_URL" "$BCPROV_SHA" "$DEPS/bcprov-jdk15to18-1.81.jar"
rm -rf build/deps && mkdir -p build/deps/libadb build/deps/spake2 build/deps/bcmin
(cd build/deps/libadb && "$JAVA_HOME/bin/jar" xf "$DEPS/libadb-android-3.1.1.aar" classes.jar)
(cd build/deps/spake2 && "$JAVA_HOME/bin/jar" xf "$DEPS/spake2-android-2.2.1.aar" classes.jar jni)
# BouncyCastle 최소 부분만: AES-GCM/HKDF/SHA256/Base64 실행 경로 클래스.
(cd build/deps/bcmin && "$JAVA_HOME/bin/jar" xf "$DEPS/bcprov-jdk15to18-1.81.jar" \
  org/bouncycastle/crypto/BlockCipher.class \
  org/bouncycastle/crypto/MultiBlockCipher.class \
  org/bouncycastle/crypto/CipherParameters.class \
  org/bouncycastle/crypto/Digest.class \
  org/bouncycastle/crypto/ExtendedDigest.class \
  org/bouncycastle/crypto/DerivationFunction.class \
  org/bouncycastle/crypto/DerivationParameters.class \
  org/bouncycastle/crypto/InvalidCipherTextException.class \
  org/bouncycastle/crypto/DataLengthException.class \
  org/bouncycastle/crypto/CryptoException.class \
  org/bouncycastle/crypto/OutputLengthException.class \
  org/bouncycastle/crypto/RuntimeCryptoException.class \
  org/bouncycastle/crypto/CryptoServiceProperties.class \
  org/bouncycastle/crypto/CryptoServicePurpose.class \
  org/bouncycastle/crypto/CryptoServicesRegistrar.class \
  'org/bouncycastle/crypto/CryptoServicesRegistrar$1.class' \
  'org/bouncycastle/crypto/CryptoServicesRegistrar$2.class' \
  'org/bouncycastle/crypto/CryptoServicesRegistrar$3.class' \
  'org/bouncycastle/crypto/CryptoServicesRegistrar$Property.class' \
  'org/bouncycastle/crypto/CryptoServicesRegistrar$ThreadLocalSecureRandomProvider.class' \
  org/bouncycastle/crypto/CryptoServiceConstraintsException.class \
  org/bouncycastle/crypto/CryptoServicesConstraints.class \
  org/bouncycastle/crypto/CryptoServicesPermission.class \
  org/bouncycastle/crypto/SecureRandomProvider.class \
  org/bouncycastle/crypto/DefaultMultiBlockCipher.class \
  org/bouncycastle/crypto/constraints \
  org/bouncycastle/crypto/engines/AESEngine.class \
  org/bouncycastle/crypto/engines/Utils.class \
  org/bouncycastle/crypto/modes/AEADBlockCipher.class \
  org/bouncycastle/crypto/modes/AEADCipher.class \
  org/bouncycastle/crypto/modes/GCMBlockCipher.class \
  org/bouncycastle/crypto/modes/GCMModeCipher.class \
  org/bouncycastle/crypto/modes/gcm \
  org/bouncycastle/crypto/digests/SHA256Digest.class \
  org/bouncycastle/crypto/digests/GeneralDigest.class \
  org/bouncycastle/crypto/digests/Utils.class \
  org/bouncycastle/crypto/generators/HKDFBytesGenerator.class \
  org/bouncycastle/crypto/Mac.class \
  org/bouncycastle/crypto/macs/HMac.class \
  org/bouncycastle/crypto/params/KeyParameter.class \
  org/bouncycastle/crypto/params/AEADParameters.class \
  org/bouncycastle/crypto/params/HKDFParameters.class \
  org/bouncycastle/crypto/params/ParametersWithIV.class \
  org/bouncycastle/crypto/params/DHParameters.class \
  org/bouncycastle/crypto/params/DHValidationParameters.class \
  org/bouncycastle/crypto/params/DSAParameters.class \
  org/bouncycastle/crypto/params/DSAValidationParameters.class \
  org/bouncycastle/util/Arrays.class \
  org/bouncycastle/util/Strings.class \
  'org/bouncycastle/util/Strings$1.class' \
  'org/bouncycastle/util/Strings$StringListImpl.class' \
  org/bouncycastle/util/Integers.class \
  org/bouncycastle/util/Longs.class \
  org/bouncycastle/util/Objects.class \
  org/bouncycastle/util/Pack.class \
  org/bouncycastle/util/Memoable.class \
  org/bouncycastle/util/Properties.class \
  'org/bouncycastle/util/Properties$1.class' \
  'org/bouncycastle/util/Properties$2.class' \
  org/bouncycastle/util/encoders/Base64.class \
  org/bouncycastle/util/encoders/Base64Encoder.class \
  org/bouncycastle/util/encoders/Hex.class \
  org/bouncycastle/util/encoders/HexEncoder.class \
  org/bouncycastle/util/encoders/Encoder.class \
  org/bouncycastle/util/encoders/DecoderException.class \
  org/bouncycastle/util/encoders/EncoderException.class \
  org/bouncycastle/util/encoders/Translator.class \
  org/bouncycastle/util/encoders/UTF8.class \
  org/bouncycastle/math/raw/Interleave.class \
  org/bouncycastle/math/raw/Bits.class)
(cd build/deps/bcmin && "$JAVA_HOME/bin/jar" cf ../bcmin.jar org)
DEP_JARS="$PWD/build/deps/libadb/classes.jar:$PWD/build/deps/spake2/classes.jar:$PWD/build/deps/bcmin.jar"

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
  -classpath "$ANDROID_JAR:$DEP_JARS" \
  -d build/classes @build/sources.txt

echo "[3/6] d8"
"$BT/d8" --lib "$ANDROID_JAR" --min-api 26 --output build/dex \
  $(find build/classes -name '*.class') \
  build/deps/libadb/classes.jar build/deps/spake2/classes.jar build/deps/bcmin.jar
for dex in build/dex/classes*.dex; do
  "$JAVA_HOME/bin/jar" uf build/unsigned.apk -C build/dex "$(basename "$dex")"
done
# spake2 네이티브 라이브러리 (ABI별)
if [ -d build/deps/spake2/jni ]; then
  mkdir -p build/native/lib
  cp -r build/deps/spake2/jni/* build/native/lib/
  (cd build/native && "$JAVA_HOME/bin/jar" uf ../unsigned.apk lib)
fi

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
cp "$APK" "$DOCS_DIR/nyangson-$VERSION.apk"
SHA256="$(sha256sum "$APK" | cut -d' ' -f1)"
if command -v python3 >/dev/null 2>&1 && [ -f "$DOCS_DIR/MANIFEST.json" ]; then
  SHA256="$SHA256" VERSION="$VERSION" MANIFEST="$DOCS_DIR/MANIFEST.json" python3 - <<'PY'
import json, os
path = os.environ["MANIFEST"]
with open(path, encoding="utf-8") as f:
    manifest = json.load(f)
manifest["sha256"] = os.environ["SHA256"]
manifest["version"] = os.environ["VERSION"]  # 옛 판독기 호환: APK 버전
manifest["apk_version"] = os.environ["VERSION"]
manifest["apk_url"] = "nyangson-%s.apk" % os.environ["VERSION"]
with open(path, "w", encoding="utf-8") as f:
    json.dump(manifest, f, ensure_ascii=False, indent=2)
    f.write("\n")
PY
  # 릴레이/공간/프로토콜 필드까지 MANIFEST·문서에 다시 전파(sha256 보존)
  python3 ../tools/sync_versions.py >/dev/null
else
  echo "주의: python3/MANIFEST.json이 없어 sha256을 손으로 채워야 한다: $SHA256"
fi

ls -l "$APK" "$DOCS_DIR/nyangson-$VERSION.apk"
sha256sum "$APK" "$DOCS_DIR/nyangson-$VERSION.apk"
echo "완료: $APK (+ docs/ 복사, MANIFEST sha256=$SHA256)"
