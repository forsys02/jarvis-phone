#!/usr/bin/env bash
# 냥손 수동 빌드: aapt2 -> javac -> d8 -> zipalign -> apksigner.
#
# 맛(flavor):
#   ./build.sh            기본 빌드. page2 부스터 코드(내장 ADB/Tailscale)와
#                         libadb/spake2/BC 의존성, 부스터 권한/수신기가
#                         APK에 들어가지 않는다. dist + docs 복사 + MANIFEST 갱신.
#   ./build.sh --booster  부스터 포함 별도 산출물
#                         dist/nyangson-<버전>-booster.apk (docs에 복사 안 함).
#   ./build.sh --dev      임시 개발 키로 서명, 산출물 이름에 -dev 표시
#                         (docs에 복사 안 함). 릴리스 키가 없을 때의 유일한 예외.
#   ./build.sh --no-docs  docs 복사/MANIFEST 갱신 없이 dist에만 만든다.
#
# 서명: 기본은 새 릴리스 키스토어
#   ~/.config/nyangson/nyangson-release.keystore (비밀번호 파일
#   ~/.config/nyangson/keystore-pass.txt). NYANGSON_KEYSTORE /
#   NYANGSON_KS_PASS 환경변수로 덮을 수 있다. 키스토어가 없으면 명확한
#   오류로 멈춘다 — 개발용 키를 몰래 만들지 않는다(--dev일 때만 임시 키).
set -euo pipefail
cd "$(dirname "$0")"

FLAVOR="default"
DEV=0
NO_DOCS=0
for arg in "$@"; do
  case "$arg" in
    --booster) FLAVOR="booster" ;;
    --dev) DEV=1 ;;
    --no-docs) NO_DOCS=1 ;;
    *) echo "알 수 없는 옵션: $arg (사용법: ./build.sh [--booster] [--dev] [--no-docs])" >&2; exit 2 ;;
  esac
done
if [ "$FLAVOR" = "booster" ]; then NO_DOCS=1; fi
if [ "$DEV" = "1" ]; then NO_DOCS=1; fi

# APK 버전은 루트 versions.json이 원본이다(릴레이/공간 안내와 따로 올린다).
python3 ../tools/sync_versions.py >/dev/null
VERSION="$(python3 -c 'import json;print(json.load(open("../versions.json"))["apk"]["version"])')"
export JAVA_HOME="${JAVA_HOME:-$HOME/android-tools/jdk}"
export PATH="$JAVA_HOME/bin:$PATH"  # d8/apksigner 래퍼가 java를 PATH에서 찾는다
SDK="${ANDROID_SDK_ROOT:-$HOME/android-tools/sdk}"
BT="$SDK/build-tools/36.0.0"
[ -d "$BT" ] || BT="$SDK/build-tools/37.0.0"
ANDROID_JAR="$SDK/platforms/android-37.0/android.jar"
OUT_DIR="${NYANGSON_OUT_DIR:-$(cd .. && pwd)/dist}"
DOCS_DIR="$(cd .. && pwd)/docs"
SUFFIX=""
[ "$FLAVOR" = "booster" ] && SUFFIX="-booster"
[ "$DEV" = "1" ] && SUFFIX="${SUFFIX}-dev"
APK="$OUT_DIR/nyangson-$VERSION$SUFFIX.apk"
DEPS="$PWD/deps"
KEY_ALIAS="${NYANGSON_KEY_ALIAS:-nyangson}"

# ---- 서명 키 결정 ----
if [ "$DEV" = "1" ]; then
  KEYSTORE="$PWD/build/dev-keystore.jks"
  KS_PASS_ARGS=(--ks-pass "pass:nyangson-dev-temp" --key-pass "pass:nyangson-dev-temp")
  mkdir -p build
  if [ ! -f "$KEYSTORE" ]; then
    echo "[dev] 임시 개발 키 생성 (릴리스 서명 아님, 산출물 -dev 표시)"
    "$JAVA_HOME/bin/keytool" -genkeypair -v \
      -keystore "$KEYSTORE" -storepass "nyangson-dev-temp" \
      -keypass "nyangson-dev-temp" \
      -alias "$KEY_ALIAS" -keyalg RSA -keysize 2048 -validity 365 \
      -dname "CN=Nyangson Dev, O=JarvisPhone, C=KR" >/dev/null
  fi
else
  KEYSTORE="${NYANGSON_KEYSTORE:-$HOME/.config/nyangson/nyangson-release.keystore}"
  if [ ! -f "$KEYSTORE" ]; then
    echo "오류: 릴리스 키스토어가 없습니다: $KEYSTORE" >&2
    echo "새 키를 몰래 만들지 않습니다. 키스토어를 복원하거나," >&2
    echo "NYANGSON_KEYSTORE로 위치를 지정하거나, 개발용이면 --dev를 쓰세요." >&2
    exit 1
  fi
  if [ -n "${NYANGSON_KS_PASS:-}" ]; then
    KS_PASS_ARGS=(--ks-pass "env:NYANGSON_KS_PASS" --key-pass "env:NYANGSON_KS_PASS")
  else
    PASS_FILE="${NYANGSON_KS_PASS_FILE:-$HOME/.config/nyangson/keystore-pass.txt}"
    if [ ! -f "$PASS_FILE" ]; then
      echo "오류: 키스토어 비밀번호 파일이 없습니다: $PASS_FILE" >&2
      echo "NYANGSON_KS_PASS 환경변수나 NYANGSON_KS_PASS_FILE로 지정하세요." >&2
      exit 1
    fi
    # apksigner의 file:은 같은 파일을 두 번(ks/key) 읽으면 EOF가 난다.
    # 파일에서 읽어 환경변수로만 넘긴다(명령행에 비밀번호가 안 뜬다).
    NYANGSON_KS_PASS="$(head -n 1 "$PASS_FILE")"
    export NYANGSON_KS_PASS
    KS_PASS_ARGS=(--ks-pass "env:NYANGSON_KS_PASS" --key-pass "env:NYANGSON_KS_PASS")
  fi
fi

# ---- page2 의존성 (버전+해시 고정, 부스터 빌드에서만) ----
# libadb-android 3.1.1 (Apache-2.0, https://github.com/MuntashirAkon/libadb-android)
LIBADB_URL="https://jitpack.io/com/github/MuntashirAkon/libadb-android/3.1.1/libadb-android-3.1.1.aar"
LIBADB_SHA="e6fcb495a20a507ca4a125afc9c554e838a84b3a15fbcc29f7deafd0f88bbb58"
# spake2-android 2.2.1 (https://github.com/MuntashirAkon/spake2-java)
SPAKE2_URL="https://jitpack.io/com/github/MuntashirAkon/spake2-java/spake2-android/2.2.1/spake2-android-2.2.1.aar"
SPAKE2_SHA="8798fb6c04b5d53a6307ed9481e9afe563227abd4e8b9e917c8514fa850071bb"
# BouncyCastle bcprov 1.81: libadb가 쓰는 AES-GCM/HKDF/SHA256/Base64 부분만 추린다.
BCPROV_URL="https://repo1.maven.org/maven2/org/bouncycastle/bcprov-jdk15to18/1.81/bcprov-jdk15to18-1.81.jar"
BCPROV_SHA="0ef9c4d9536719aaa1c92a7c694d87981fa9d4d64dd9479cc322a08aebbc651e"
# Conscrypt 2.5.2: 플랫폼 숨은 com.android.org.conscrypt의
# exportKeyingMaterial가 막혀 페어링 실패(2026-12-31 실측).
# 공개 org.conscrypt를 번들하면 libadb가 이쪽을 쓴다.
CONSCRYPT_URL="https://repo1.maven.org/maven2/org/conscrypt/conscrypt-android/2.5.2/conscrypt-android-2.5.2.aar"
CONSCRYPT_SHA="42d18979caf53f5ef68548c76d4c98b41adb910a32ad9448133f9c5b20bd65a3"

prepare_booster_deps() {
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
  fetch_dep "$CONSCRYPT_URL" "$CONSCRYPT_SHA" "$DEPS/conscrypt-android-2.5.2.aar"
  rm -rf build/deps && mkdir -p build/deps/libadb build/deps/spake2 build/deps/bcmin build/deps/conscrypt
  (cd build/deps/libadb && "$JAVA_HOME/bin/jar" xf "$DEPS/libadb-android-3.1.1.aar" classes.jar)
  (cd build/deps/spake2 && "$JAVA_HOME/bin/jar" xf "$DEPS/spake2-android-2.2.1.aar" classes.jar jni)
  (cd build/deps/conscrypt && "$JAVA_HOME/bin/jar" xf "$DEPS/conscrypt-android-2.5.2.aar" classes.jar jni)
  # BouncyCastle 최소 부분만: AES-GCM/HKDF/SHA256/Base64 실행 경로 클래스.
  (cd build/deps/bcmin && "$JAVA_HOME/bin/jar" xf "$DEPS/bcprov-jdk15to18-1.81.jar" \
    org/bouncycastle/crypto/BlockCipher.class \
    org/bouncycastle/crypto/MultiBlockCipher.class \
    org/bouncycastle/crypto/CipherParameters.class \
    org/bouncycastle/crypto/Digest.class \
    org/bouncycastle/crypto/ExtendedDigest.class \
    org/bouncycastle/crypto/SavableDigest.class \
    org/bouncycastle/util/MemoableResetException.class \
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
    org/bouncycastle/crypto/digests/EncodableDigest.class \
    'org/bouncycastle/crypto/digests/Utils$DefaultProperties.class' \
    'org/bouncycastle/crypto/digests/Utils$DefaultPropertiesWithPRF.class' \
    org/bouncycastle/util/StringList.class \
    'org/bouncycastle/util/Arrays$Iterator.class' \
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
    org/bouncycastle/asn1 \
    org/bouncycastle/math \
    org/bouncycastle/util \
    org/bouncycastle/math/raw/Interleave.class \
    org/bouncycastle/math/raw/Bits.class)
  (cd build/deps/bcmin && "$JAVA_HOME/bin/jar" cf ../bcmin.jar org)
  DEP_JARS="$PWD/build/deps/libadb/classes.jar:$PWD/build/deps/spake2/classes.jar:$PWD/build/deps/bcmin.jar"

}

mkdir -p build/gen build/classes build/dex "$OUT_DIR" "$DEPS"
rm -rf build/gen/* build/classes/* build/dex/*

DEP_JARS=""
if [ "$FLAVOR" = "booster" ]; then
  prepare_booster_deps
  DEP_JARS="$PWD/build/deps/libadb/classes.jar:$PWD/build/deps/spake2/classes.jar:$PWD/build/deps/bcmin.jar"
else
  echo "[0/6] 기본 빌드: 부스터 의존성 없음"
  rm -rf build/deps
fi

# 매니페스트: 기본본이 원본. 부스터 빌드는 권한+수신기를 얹어 생성한다
# (버전 숫자는 기본본에서 따라오므로 따로 맞출 일이 없다).
MANIFEST="AndroidManifest.xml"
if [ "$FLAVOR" = "booster" ]; then
  MANIFEST="build/AndroidManifest-booster.xml"
  python3 - "$MANIFEST" <<'PYEOF'
import sys
src = open("AndroidManifest.xml", encoding="utf-8").read()
perms = """    <uses-permission android:name="android.permission.CHANGE_WIFI_MULTICAST_STATE" />
    <uses-permission android:name="android.permission.WRITE_SECURE_SETTINGS" />
"""
src = src.replace(
    '    <!-- 고정 주소에서 새 APK를 가져와 설치 화면 열기 (설치 확인은 본인) -->',
    perms + '    <!-- 고정 주소에서 새 APK를 가져와 설치 화면 열기 (설치 확인은 본인) -->')
receiver = """        <receiver
            android:name=".BoosterReceiver"
            android:exported="false">
            <intent-filter>
                <action android:name="com.binu.nyangson.BOOSTER_PAIR_REPLY" />
                <action android:name="com.binu.nyangson.BOOSTER_BOOT_RETRY" />
            </intent-filter>
        </receiver>

"""
src = src.replace(
    '        <!-- BoosterReceiver 선언은 부스터 빌드 매니페스트에만 들어간다. -->',
    receiver.rstrip())
open(sys.argv[1], "w", encoding="utf-8").write(src)
PYEOF
fi

echo "[1/6] aapt2 compile+link (flavor=$FLAVOR)"
"$BT/aapt2" compile --dir res -o build/res.zip
"$BT/aapt2" link -o build/unsigned.apk \
  -I "$ANDROID_JAR" \
  --manifest "$MANIFEST" \
  --java build/gen \
  build/res.zip

echo "[2/6] javac"
if [ "$FLAVOR" = "booster" ]; then
  find src src-booster build/gen -name '*.java' > build/sources.txt
else
  find src src-default build/gen -name '*.java' > build/sources.txt
fi
# bootclasspath로 android.jar를 깔면 람다 메타팩토리가 없어 깨진다. classpath로 참조만 한다.
CP="$ANDROID_JAR"
[ -n "$DEP_JARS" ] && CP="$ANDROID_JAR:$DEP_JARS"
"$JAVA_HOME/bin/javac" -source 8 -target 8 -encoding UTF-8 -nowarn \
  -classpath "$CP" \
  -d build/classes @build/sources.txt

echo "[3/6] d8"
if [ "$FLAVOR" = "booster" ]; then
  "$BT/d8" --lib "$ANDROID_JAR" --min-api 26 --output build/dex \
    $(find build/classes -name '*.class') \
    build/deps/libadb/classes.jar build/deps/spake2/classes.jar build/deps/bcmin.jar build/deps/conscrypt/classes.jar
else
  "$BT/d8" --lib "$ANDROID_JAR" --min-api 26 --output build/dex \
    $(find build/classes -name '*.class')
fi
for dex in build/dex/classes*.dex; do
  "$JAVA_HOME/bin/jar" uf build/unsigned.apk -C build/dex "$(basename "$dex")"
done
# spake2 네이티브 라이브러리 (부스터 빌드만, ABI별)
if [ "$FLAVOR" = "booster" ] && [ -d build/deps/spake2/jni ]; then
  rm -rf build/native && mkdir -p build/native/lib
  cp -r build/deps/spake2/jni/* build/native/lib/
  cp -r build/deps/conscrypt/jni/* build/native/lib/
  (cd build/native && "$JAVA_HOME/bin/jar" uf ../unsigned.apk lib)
fi

echo "[4/6] zipalign"
"$BT/zipalign" -f 4 build/unsigned.apk build/aligned.apk

echo "[5/6] apksigner sign+verify (flavor=$FLAVOR dev=$DEV)"
"$BT/apksigner" sign --ks "$KEYSTORE" "${KS_PASS_ARGS[@]}" \
  --ks-key-alias "$KEY_ALIAS" \
  --out "$APK" build/aligned.apk
"$BT/apksigner" verify --verbose "$APK" | head -n 6
"$BT/aapt2" dump badging "$APK" | head -n 5 || true

SHA256="$(sha256sum "$APK" | cut -d' ' -f1)"
if [ "$NO_DOCS" = "1" ]; then
  ls -l "$APK"
  sha256sum "$APK"
  echo "완료: $APK (docs 복사 없음, sha256=$SHA256)"
  exit 0
fi

# GitHub Pages(docs/)에서 바로 받게 복사하고 MANIFEST sha256을 맞춘다.
# 주의: MANIFEST 서명(signed_payload_b64 등)은 이 스크립트가 만들지 않는다.
# sha/version을 바꾸면 기존 서명은 무효가 되므로, 배포 전에 서명 도구로
# 다시 서명해야 한다. 서명 필드는 여기서 지워서 낡은 서명이 남지 않게 한다.
mkdir -p "$DOCS_DIR"
cp "$APK" "$DOCS_DIR/nyangson-$VERSION.apk"
if command -v python3 >/dev/null 2>&1 && [ -f "$DOCS_DIR/MANIFEST.json" ]; then
  SHA256="$SHA256" VERSION="$VERSION" MANIFEST="$DOCS_DIR/MANIFEST.json" python3 - <<'PYEOF'
import json, os
path = os.environ["MANIFEST"]
with open(path, encoding="utf-8") as f:
    manifest = json.load(f)
manifest["sha256"] = os.environ["SHA256"]
manifest["version"] = os.environ["VERSION"]  # 옛 판독기 호환: APK 버전
manifest["apk_version"] = os.environ["VERSION"]
manifest["apk_url"] = "internal://not-in-repo"
for key in ("signed_payload_b64", "signature_b64", "signature_alg",
            "signing_key_fingerprint"):
    manifest.pop(key, None)
with open(path, "w", encoding="utf-8") as f:
    json.dump(manifest, f, ensure_ascii=False, indent=2)
    f.write("\n")
PYEOF
  # 릴레이/공간/프로토콜 필드까지 MANIFEST·문서에 다시 전파(sha256 보존)
  python3 ../tools/sync_versions.py >/dev/null
  echo "주의: MANIFEST 서명이 지워졌습니다. 배포 전에 다시 서명하세요."
else
  echo "주의: python3/MANIFEST.json이 없어 sha256을 손으로 채워야 한다: $SHA256"
fi

ls -l "$APK" "$DOCS_DIR/nyangson-$VERSION.apk"
sha256sum "$APK" "$DOCS_DIR/nyangson-$VERSION.apk"
echo "완료: $APK (+ docs/ 복사, MANIFEST sha256=$SHA256)"
