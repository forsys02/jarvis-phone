package com.binu.nyangson;

import android.util.Base64;

import org.json.JSONObject;

import java.math.BigInteger;
import java.nio.charset.StandardCharsets;
import java.security.KeyFactory;
import java.security.Signature;
import java.security.spec.RSAPublicKeySpec;

/**
 * MANIFEST 서명 검증. 업데이트는 고정 공개키(RSA-3072, PKCS#1 v1.5 +
 * SHA-256)로 서명된 payload 안의 apk_url/sha256/apk_version만 신뢰한다.
 * top-level의 서명 밖 필드는 표시용일 뿐 설치 판단에 쓰지 않는다.
 * 검증 실패 = 업데이트 거부(옛 unsigned MANIFEST도 거부).
 */
final class UpdateVerifier {
    /** DER(SubjectPublicKeyInfo) SHA-256 지문. */
    static final String FINGERPRINT =
            "25528c1463c93d5620cc378aa59ec54338780c44fd97060206018412a1dcdb1e";

    private static final String MODULUS_HEX = ""
            + "d16096c69f208787d028c0786a35f7bf0fcb5a614f15b10fcc49f0eb3f095a15"
            + "774a658bd5331eee5e4669ba95c18f9c4bd35e0372e18e8b4b1ee391ae057446"
            + "1a248c8898a32198cff244844d0638b498f8616a6815fac6c29c2314b402c3b1"
            + "463f2da718040499945a67de09e1e28cb1bf5d8c6da6adf01266feb0d9966f5f"
            + "c70ba7d3446318c786e0cba8b46c1ebce5e683eaff710d40517baf66382ecf1c"
            + "54a785182d743c8a4a3da2cdec7e9caf00659122a122899e87030bf32e114318"
            + "a1563c9e9335cfa5b8634e82b243fe91c11712917c0e20fb16411ea0b1d64b4a"
            + "6e9c170e54db0f7858ee2a32c6b6895f6c3e63c9863f7e6f3f33663c4f717ca3"
            + "226c175bc29f387600f1c96dc7f66bd7cdff7fe078eeb3f94a17e2f6833ed2df"
            + "51e579f89fd9fbb20b9ea630cd414fc41bec1d6a1527d6c30865acfab2a6e6ba"
            + "0412303bd1ff4fc5154c8c7debb58111a7fdd85fe84e5d559aad09e3bd655abf"
            + "7d744a936c014de5a316fd9f268a1b9ea31c8c50f82adf6d05de99cd42d4b883";
    private static final BigInteger EXPONENT = BigInteger.valueOf(65537);

    private UpdateVerifier() {}

    /**
     * MANIFEST JSON을 검증하고 서명된 payload JSONObject를 반환한다.
     * 어떤 단계든 실패하면 SecurityException — 호출자는 업데이트를
     * 거부해야 한다.
     */
    static JSONObject verify(JSONObject manifest) throws Exception {
        if (manifest == null) {
            throw new SecurityException("manifest_signature_missing");
        }
        if (!"RS256".equals(manifest.optString("signature_alg", ""))) {
            throw new SecurityException("manifest_signature_alg_rejected");
        }
        String fingerprint = manifest.optString("signing_key_fingerprint", "")
                .trim().toLowerCase(java.util.Locale.ROOT);
        if (!FINGERPRINT.equals(fingerprint)) {
            throw new SecurityException("manifest_signing_key_mismatch");
        }
        String payloadB64 = manifest.optString("signed_payload_b64", "").trim();
        String signatureB64 = manifest.optString("signature_b64", "").trim();
        if (payloadB64.isEmpty() || signatureB64.isEmpty()) {
            throw new SecurityException("manifest_signature_missing");
        }
        byte[] payloadBytes = Base64.decode(payloadB64, Base64.DEFAULT);
        byte[] signatureBytes = Base64.decode(signatureB64, Base64.DEFAULT);
        BigInteger modulus = new BigInteger(MODULUS_HEX, 16);
        java.security.PublicKey key = KeyFactory.getInstance("RSA")
                .generatePublic(new RSAPublicKeySpec(modulus, EXPONENT));
        Signature verifier = Signature.getInstance("SHA256withRSA");
        verifier.initVerify(key);
        verifier.update(payloadBytes);
        if (!verifier.verify(signatureBytes)) {
            throw new SecurityException("manifest_signature_invalid");
        }
        JSONObject payload = new JSONObject(
                new String(payloadBytes, StandardCharsets.UTF_8));
        // 설치 판단에 쓰는 필드는 payload 안에서 완결돼야 한다.
        String apkUrl = payload.optString("apk_url", "").trim();
        String sha256 = payload.optString("sha256", "").trim()
                .toLowerCase(java.util.Locale.ROOT);
        String apkVersion = payload.optString("apk_version", "").trim();
        if (apkUrl.isEmpty() || apkVersion.isEmpty()
                || !sha256.matches("[0-9a-f]{64}")) {
            throw new SecurityException("manifest_payload_incomplete");
        }
        return payload;
    }

    /** 점 숫자 버전 비교: a>b면 양수, 같으면 0, a<b면 음수. */
    static int compareVersions(String a, String b) {
        String[] pa = (a == null ? "" : a).trim().split("\\.");
        String[] pb = (b == null ? "" : b).trim().split("\\.");
        int n = Math.max(pa.length, pb.length);
        for (int i = 0; i < n; i++) {
            long va = i < pa.length ? leadingNumber(pa[i]) : 0;
            long vb = i < pb.length ? leadingNumber(pb[i]) : 0;
            if (va != vb) return va > vb ? 1 : -1;
        }
        return 0;
    }

    private static long leadingNumber(String part) {
        long value = 0;
        for (int i = 0; i < part.length(); i++) {
            char c = part.charAt(i);
            if (c < '0' || c > '9') break;
            value = value * 10 + (c - '0');
        }
        return value;
    }
}
