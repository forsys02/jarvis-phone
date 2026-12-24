package com.binu.nyangson;

import android.util.Base64;

import org.json.JSONObject;

import java.nio.charset.StandardCharsets;
import java.security.MessageDigest;
import java.security.SecureRandom;

/**
 * 릴레이 E2E 봉투. 릴레이는 암호문만 중계하고 작업/결과 내용을 못 본다.
 *   키 = SHA-256(rendezvous_secret_bytes || "nyangson-e2e-v1")
 *   봉투 = {"e2e":1,"nonce":b64,"ct":b64}  (ct = ChaCha20-Poly1305 ct||tag)
 *   AAD = pair_id + "|" + 방향(task/result/hello/claim)
 * 페어링 claim은 링크의 일회성 비밀 s로 같은 봉투를 쓴다(릴레이 확정):
 *   키 = SHA-256(SHA-256(s UTF-8) 원본 바이트 || "nyangson-e2e-v1")
 *   AAD = pair_id + "|claim" (pair_id는 봉투에 필드로 동봉된다)
 * 옛 후보 키(SHA-256(s_bytes||"nyangson-claim-v1") 등)도 뒤에 시도한다
 * — AEAD 태그가 맞는 해석만 통과하므로 후보를 여럿 시도해도 안전하다.
 */
final class E2e {
    private E2e() {}

    static boolean isEnvelope(JSONObject json) {
        return json != null && json.optInt("e2e", 0) == 1
                && !json.optString("nonce", "").isEmpty()
                && !json.optString("ct", "").isEmpty();
    }

    /** hex rendezvous_secret -> E2E 키. 비밀이 없거나 깨졌으면 null. */
    static byte[] keyFromSecretHex(String secretHex) {
        byte[] secret = hexToBytes(secretHex);
        if (secret == null || secret.length < 16) return null;
        return derive(secret, "nyangson-e2e-v1");
    }

    private static byte[] derive(byte[] secret, String label) {
        try {
            MessageDigest sha = MessageDigest.getInstance("SHA-256");
            sha.update(secret);
            sha.update(label.getBytes(StandardCharsets.UTF_8));
            return sha.digest();
        } catch (Exception e) {
            throw new IllegalStateException("sha256_unavailable", e);
        }
    }

    static JSONObject seal(byte[] key, String aad, JSONObject plaintext)
            throws Exception {
        byte[] nonce = new byte[12];
        new SecureRandom().nextBytes(nonce);
        byte[] ct = ChaChaPoly.encrypt(key, nonce,
                aad.getBytes(StandardCharsets.UTF_8),
                plaintext.toString().getBytes(StandardCharsets.UTF_8));
        JSONObject envelope = new JSONObject();
        envelope.put("e2e", 1);
        envelope.put("nonce", Base64.encodeToString(nonce, Base64.NO_WRAP));
        envelope.put("ct", Base64.encodeToString(ct, Base64.NO_WRAP));
        return envelope;
    }

    static JSONObject open(byte[] key, String aad, JSONObject envelope)
            throws Exception {
        byte[] nonce = Base64.decode(envelope.optString("nonce", ""), Base64.DEFAULT);
        byte[] ct = Base64.decode(envelope.optString("ct", ""), Base64.DEFAULT);
        byte[] plain = ChaChaPoly.decrypt(key, nonce,
                aad.getBytes(StandardCharsets.UTF_8), ct);
        return new JSONObject(new String(plain, StandardCharsets.UTF_8));
    }

    /**
     * claim 응답 봉투 복호화. s 해석(hex/base64url/utf8)과 AAD 후보를
     * 순서대로 시도하고 태그가 맞는 것만 받는다. 전부 실패면 예외 —
     * 평문으로 내려가지 않는다(다운그레이드 거부).
     */
    static JSONObject openClaim(String claimSecret, String code,
                                JSONObject envelope) throws Exception {
        String pairId = envelope.optString("pair_id", "").trim();
        String[] aads = pairId.isEmpty()
                ? new String[]{"|claim", "claim",
                        (code == null ? "" : code.trim()) + "|claim"}
                : new String[]{pairId + "|claim", "|claim", "claim"};
        Exception last = null;
        for (byte[] key : claimKeyCandidates(claimSecret)) {
            for (String aad : aads) {
                try {
                    return open(key, aad, envelope);
                } catch (Exception e) {
                    last = e;
                }
            }
        }
        throw new SecurityException("e2e_claim_decrypt_failed"
                + (last == null ? "" : ": " + last.getMessage()));
    }

    private static java.util.List<byte[]> claimKeyCandidates(String s) {
        java.util.List<byte[]> out = new java.util.ArrayList<>();
        if (s == null) return out;
        String v = s.trim();
        try {
            // 릴레이 확정 규격: SHA-256(SHA-256(s UTF-8) || "nyangson-e2e-v1")
            byte[] sHash = MessageDigest.getInstance("SHA-256")
                    .digest(v.getBytes(StandardCharsets.UTF_8));
            out.add(derive(sHash, "nyangson-e2e-v1"));
        } catch (Exception ignored) {}
        // 옛/대체 해석 후보 (태그가 맞는 것만 통과한다)
        byte[] hex = hexToBytes(v);
        if (hex != null && hex.length >= 16) {
            out.add(derive(hex, "nyangson-claim-v1"));
            out.add(derive(hex, "nyangson-e2e-v1"));
        }
        try {
            byte[] b64 = Base64.decode(v,
                    Base64.URL_SAFE | Base64.NO_WRAP | Base64.NO_PADDING);
            if (b64 != null && b64.length >= 16) {
                out.add(derive(b64, "nyangson-claim-v1"));
            }
        } catch (Exception ignored) {}
        out.add(derive(v.getBytes(StandardCharsets.UTF_8), "nyangson-claim-v1"));
        return out;
    }

    static byte[] hexToBytes(String hex) {
        if (hex == null) return null;
        String s = hex.trim().toLowerCase(java.util.Locale.ROOT);
        if (s.isEmpty() || s.length() % 2 != 0) return null;
        byte[] out = new byte[s.length() / 2];
        for (int i = 0; i < out.length; i++) {
            int hi = Character.digit(s.charAt(i * 2), 16);
            int lo = Character.digit(s.charAt(i * 2 + 1), 16);
            if (hi < 0 || lo < 0) return null;
            out[i] = (byte) ((hi << 4) | lo);
        }
        return out;
    }
}
