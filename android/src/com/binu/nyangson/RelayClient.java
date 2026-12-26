package com.binu.nyangson;

import android.os.Build;

import org.json.JSONArray;
import org.json.JSONObject;

import java.io.BufferedReader;
import java.io.InputStream;
import java.io.InputStreamReader;
import java.io.OutputStream;
import java.net.HttpURLConnection;
import java.net.URL;
import java.net.URLEncoder;
import java.nio.charset.StandardCharsets;
import java.security.MessageDigest;
import java.security.SecureRandom;
import javax.crypto.Cipher;
import javax.crypto.Mac;
import javax.crypto.spec.GCMParameterSpec;
import javax.crypto.spec.SecretKeySpec;

/**
 * 릴레이 아웃바운드 클라이언트. 인바운드 포트 없음.
 * 규약 (relay/relay.py와 동일):
 *   POST {relay}/pair/claim {code, device}        -> {device_token, pair_id,
 *                                                     rendezvous_url,
 *                                                     rendezvous_secret, ...}
 *   GET  {relay}/identity?pair_id=&nonce= (인증 헤더 없음)
 *        -> {ok, pair_id, proof=HMAC-SHA256(SHA-256(device_token),
 *           "nyangson-identity-v1\n{pair_id}\n{nonce}")}. 토큰을 보내기
 *           전에 상대가 우리 릴레이인지 확인한다 — 터널 주소가 남에게
 *           재활용돼도 device_token이 그쪽으로 새지 않는다.
 *   GET  {rendezvous pointer URL} (고정 공개 주소, 인증 헤더 없음)
 *        -> v1 {v, pair_id, relay_url, seq, issued_at, sig} (내 도메인/
 *           GitHub Pages 파일), 랑데부 비콘 v2: JSON 문자열로 감싼
 *           {v:2, pair_id, seq, issued_at, nonce, ct, sig}
 *           (ct = AES-GCM 암호화된 relay_url), 또는 비콘 v3 (v2와 같은
 *           필드/평문 relay_url 형, 키는 rendezvous_secret에서 유도).
 *           HMAC 서명 검증 후 릴레이 주소만 교체 (VM 리셋/터널 주소
 *           변경 자동 재연결). 비밀을 아는 폰은 v3만 받는다(다운그레이드 거부).
 *   GET  {relay}/tasks/next?timeout=10             Authorization: Bearer <device_token>
 *        -> 204 작업 없음 / 200 task {id, action, payload, target_package, expires_at(초)}
 *   POST {relay}/tasks/{id}/result                Authorization: Bearer <device_token>
 *        {ok, result} 또는 {ok:false, error, result:{error,...}}
 */
final class RelayClient {

    /** 기기 토큰이 거부됨(401). 재폴링해도 안 풀리니 새 페어링이 필요하다. */
    static final class UnauthorizedException extends Exception {
        UnauthorizedException(String message) { super(message); }
    }

    private final String base;
    private final String deviceToken;
    private final String pairId;
    private final String appVersion;
    /** E2E 키. rendezvous_secret이 있을 때만 non-null. */
    private final byte[] e2eKey;

    /** 신원 검증 성공 캐시 (base+pair_id+토큰 해시 -> 만료 시각).
     *  클라이언트는 폴링마다 새로 만들어지므로 static이어야 한다. */
    private static final long IDENTITY_CACHE_MS = 10L * 60_000L;
    private static volatile String identityCachedKey;
    private static volatile long identityCacheUntilMs;

    RelayClient(String relayUrl, String deviceToken, String pairId,
                String appVersion) {
        this(relayUrl, deviceToken, pairId, appVersion, null);
    }

    RelayClient(String relayUrl, String deviceToken, String pairId,
                String appVersion, String rendezvousSecret) {
        this.base = normalize(relayUrl);
        this.deviceToken = deviceToken == null ? "" : deviceToken.trim();
        this.pairId = pairId == null ? "" : pairId.trim();
        this.appVersion = appVersion == null ? "" : appVersion.trim();
        this.e2eKey = E2e.keyFromSecretHex(rendezvousSecret);
    }

    boolean e2eEnabled() { return e2eKey != null; }

    private String aad(String direction) {
        return pairId + "|" + direction;
    }

    /** 봉투면 복호화, 평문이면 그대로(마이그레이션). 복호화 실패는 예외. */
    private JSONObject maybeOpen(JSONObject json, String direction)
            throws Exception {
        if (!E2e.isEnvelope(json)) return json;
        if (e2eKey == null) {
            throw new SecurityException("e2e_envelope_but_no_secret");
        }
        return E2e.open(e2eKey, aad(direction), json);
    }

    private JSONObject maybeSeal(JSONObject payload, String direction)
            throws Exception {
        return e2eKey == null ? payload : E2e.seal(e2eKey, aad(direction), payload);
    }

    private static String normalize(String relayUrl) {
        String u = relayUrl.trim();
        while (u.endsWith("/")) u = u.substring(0, u.length() - 1);
        return u;
    }

    static final class ClaimResult {
        final String deviceToken;
        final String pairId;
        final String rendezvousUrl;
        /** 비콘 v3 비밀(hex). 옛 릴레이면 null. */
        final String rendezvousSecret;
        ClaimResult(String deviceToken, String pairId, String rendezvousUrl,
                    String rendezvousSecret) {
            this.deviceToken = deviceToken;
            this.pairId = pairId;
            this.rendezvousUrl = rendezvousUrl;
            this.rendezvousSecret = rendezvousSecret;
        }
    }

    /** 서명 검증된 랑데부 포인터. */
    static final class Pointer {
        final String relayUrl;
        final String pairId;
        final long seq;
        Pointer(String relayUrl, String pairId, long seq) {
            this.relayUrl = relayUrl;
            this.pairId = pairId;
            this.seq = seq;
        }
    }

    /**
     * 페어링 코드 1회 교환. 반환값 device_token만 호출자가 저장하고,
     * 코드 자체는 저장하지 않는다.
     */
    static ClaimResult claim(String relayUrl, String code, String device,
                             String appVersion) throws Exception {
        return claim(relayUrl, code, device, appVersion, null);
    }

    /**
     * claimSecret(&s= 일회성 비밀)이 있으면 e2e_claim:1을 보내고 응답
     * 봉투를 그 비밀로 복호화한다. s 자체는 릴레이에 보내지 않는다.
     * s가 있는데 평문 응답이 오면 다운그레이드로 거부한다.
     * s가 없는 옛 링크는 기존 평문 claim을 허용한다.
     */
    static ClaimResult claim(String relayUrl, String code, String device,
                             String appVersion, String claimSecret)
            throws Exception {
        return claim(relayUrl, code, device, appVersion, claimSecret, null, null);
    }

    static ClaimResult claim(String relayUrl, String code, String device,
                             String appVersion, String claimSecret,
                             String deviceFpHash, String bindPassword)
            throws Exception {
        // 페어링 코드는 https 릴레이에만 보낸다. http면 코드가 평문으로 샌다.
        if (!PairingLink.isHttpsUrl(relayUrl)) {
            throw new IllegalArgumentException("relay_url_must_be_https");
        }
        boolean e2eClaim = claimSecret != null && !claimSecret.trim().isEmpty();
        JSONObject payload = new JSONObject();
        payload.put("code", code.trim());
        payload.put("device", device);
        // 모델 바인딩 최종 검사는 릴레이가 한다(앱 로컬 검사 우회 방지).
        String model = Build.MODEL == null ? "" : Build.MODEL.trim();
        if (!model.isEmpty()) payload.put("device_model", model);
        if (e2eClaim) payload.put("e2e_claim", 1);
        if (deviceFpHash != null && !deviceFpHash.isEmpty()) {
            payload.put("device_fp_hash", deviceFpHash);
        }
        if (bindPassword != null && !bindPassword.isEmpty()) {
            // https 릴레이로만 보낸다(위 https 검증). 릴레이는 해시만 대조.
            payload.put("bind_password", bindPassword);
        }
        HttpURLConnection conn = openRaw(normalize(relayUrl) + "/pair/claim",
                "POST", null, appVersion);
        writeJson(conn, payload);
        int status = conn.getResponseCode();
        String body = readBody(conn, status);
        conn.disconnect();
        if (status < 200 || status >= 300) {
            throw new IllegalStateException("pair_claim_http_" + status + errorSuffix(body));
        }
        JSONObject json = new JSONObject(body);
        if (E2e.isEnvelope(json)) {
            if (!e2eClaim) {
                throw new SecurityException("e2e_claim_envelope_without_secret");
            }
            json = E2e.openClaim(claimSecret, code, json);
        } else if (e2eClaim) {
            throw new SecurityException("e2e_claim_downgrade_rejected");
        }
        String token = json.optString("device_token", "").trim();
        if (token.isEmpty()) throw new IllegalStateException("pair_claim_no_device_token");
        String rendezvous = json.optString("rendezvous_url", "").trim();
        String secret = json.optString("rendezvous_secret", "").trim();
        return new ClaimResult(token, json.optString("pair_id", "").trim(),
                PairingLink.isHttpsUrl(rendezvous) ? rendezvous : null,
                secret.isEmpty() ? null : secret);
    }

    /**
     * 랑데부 포인터를 고정 주소에서 읽어 서명을 검증한다.
     * 인증 헤더를 보내지 않는다(토큰이 포인터 호스트에 새면 안 된다).
     * 검증: https 주소만, pair_id 일치(알고 있을 때), seq 단조 증가,
     * issued_at 신선도(7일), HMAC 서명.
     * v1/v2 키는 SHA-256(device_token) 유도라 relay_data(토큰 해시)가
     * 유출되면 위조할 수 있다. 그래서 rendezvous_secret을 아는 폰은
     * 비밀에서 유도한 키로 서명된 v3만 받고 v1/v2 다운그레이드를
     * 거부한다. 비밀이 아직 없을 때만(마이그레이션) v1/v2를 허용한다.
     * 통과 못 하면 예외 — 주소는 바꾸지 않는다.
     */
    static Pointer fetchRendezvous(String pointerUrl, String deviceToken,
                                   String knownPairId, long lastSeq,
                                   String rendezvousSecret) throws Exception {
        if (!PairingLink.isHttpsUrl(pointerUrl)) {
            throw new IllegalStateException("rendezvous_url_must_be_https");
        }
        // 랑데부 포인터 호스트에는 토큰도 앱 버전도 보내지 않는다.
        HttpURLConnection conn = openRaw(pointerUrl, "GET", null, null);
        int status = conn.getResponseCode();
        String body = readBody(conn, status);
        conn.disconnect();
        if (status != 200) throw new IllegalStateException("rendezvous_http_" + status);
        if (body.length() > 16384) throw new IllegalStateException("rendezvous_too_large");
        String trimmed = body.trim();
        if (trimmed.isEmpty() || trimmed.equals("null")) {
            throw new IllegalStateException("rendezvous_empty");
        }
        // 비콘 칸은 규칙상 문자열이라 비콘 JSON이 문자열로 감싸여 온다.
        JSONObject json = trimmed.startsWith("\"")
                ? new JSONObject(new org.json.JSONTokener(trimmed).nextValue().toString())
                : new JSONObject(trimmed);
        int version = json.optInt("v", 0);
        if (version < 1 || version > 3) {
            throw new IllegalStateException("rendezvous_bad_version");
        }
        byte[] secretBytes = parseSecret(rendezvousSecret);
        if (secretBytes != null && version != 3) {
            // 비밀을 아는 폰에 옛 버전 비콘을 내미는 건 다운그레이드 공격이다.
            throw new IllegalStateException("rendezvous_downgrade_rejected");
        }
        if (secretBytes == null && version == 3) {
            throw new IllegalStateException("rendezvous_secret_missing");
        }
        String pairId = json.optString("pair_id", "").trim();
        long seq = json.optLong("seq", 0);
        long issuedAt = json.optLong("issued_at", 0);
        String sig = json.optString("sig", "").trim().toLowerCase(java.util.Locale.ROOT);
        if (pairId.isEmpty() || seq <= 0) {
            throw new IllegalStateException("rendezvous_bad_fields");
        }
        if (knownPairId != null && !knownPairId.isEmpty() && !knownPairId.equals(pairId)) {
            throw new IllegalStateException("rendezvous_pair_mismatch");
        }
        if (seq <= lastSeq) throw new IllegalStateException("rendezvous_stale_seq");
        long nowSec = System.currentTimeMillis() / 1000L;
        if (issuedAt <= 0 || issuedAt > nowSec + 3600 || issuedAt < nowSec - 7L * 86400L) {
            throw new IllegalStateException("rendezvous_stale_pointer");
        }
        String relayUrl;
        if (version == 3) {
            relayUrl = verifyV3(json, secretBytes, pairId, seq, issuedAt, sig);
        } else {
            byte[] key = MessageDigest.getInstance("SHA-256")
                    .digest(deviceToken.trim().getBytes(StandardCharsets.UTF_8));
            if (version == 1) {
                relayUrl = normalize(json.optString("relay_url", "").trim());
                if (!PairingLink.isHttpsUrl(relayUrl)) {
                    throw new IllegalStateException("rendezvous_bad_fields");
                }
                verifySignature(key, "nyangson-rendezvous-v1\n" + pairId + "\n"
                        + relayUrl + "\n" + seq + "\n" + issuedAt, sig);
            } else {
                // v2: 서명을 먼저 검증하고, 통과한 암호문만 복호화한다.
                String nonceB64 = json.optString("nonce", "").trim();
                String ctB64 = json.optString("ct", "").trim();
                if (nonceB64.isEmpty() || ctB64.isEmpty()) {
                    throw new IllegalStateException("rendezvous_bad_fields");
                }
                verifySignature(key, "nyangson-rendezvous-v2\n" + pairId + "\n"
                        + seq + "\n" + issuedAt + "\n" + nonceB64 + "\n" + ctB64,
                        sig);
                MessageDigest sha = MessageDigest.getInstance("SHA-256");
                sha.update(key);
                sha.update("nyangson-board-v2".getBytes(StandardCharsets.UTF_8));
                relayUrl = normalize(decryptPointer(sha.digest(),
                        "nyangson-rendezvous-v2\n" + pairId + "\n" + seq + "\n"
                                + issuedAt, nonceB64, ctB64));
            }
        }
        if (!PairingLink.isHttpsUrl(relayUrl)) {
            throw new IllegalStateException("rendezvous_bad_fields");
        }
        return new Pointer(relayUrl, pairId, seq);
    }

    /**
     * 비콘 v3 검증. 키는 rendezvous_secret에서만 유도한다:
     *   sig_key = SHA-256(secret + "nyangson-rendezvous-v3-sig")
     *   enc_key = SHA-256(secret + "nyangson-rendezvous-v3-enc")
     * 암호형(nonce/ct)은 v2와 같은 필드에 접두만 v3, 평문형은
     * relay_url 필드 + sig. 둘 다 있거나 둘 다 없으면 거부한다.
     */
    private static String verifyV3(JSONObject json, byte[] secretBytes,
                                   String pairId, long seq, long issuedAt,
                                   String sig) throws Exception {
        byte[] sigKey = deriveV3Key(secretBytes, "nyangson-rendezvous-v3-sig");
        String nonceB64 = json.optString("nonce", "").trim();
        String ctB64 = json.optString("ct", "").trim();
        String plainUrl = json.optString("relay_url", "").trim();
        boolean encrypted = !nonceB64.isEmpty() || !ctB64.isEmpty();
        if (encrypted == !plainUrl.isEmpty()) {
            throw new IllegalStateException("rendezvous_bad_fields");
        }
        if (!encrypted) {
            String relayUrl = normalize(plainUrl);
            if (!PairingLink.isHttpsUrl(relayUrl)) {
                throw new IllegalStateException("rendezvous_bad_fields");
            }
            verifySignature(sigKey, "nyangson-rendezvous-v3\n" + pairId + "\n"
                    + relayUrl + "\n" + seq + "\n" + issuedAt, sig);
            return relayUrl;
        }
        if (nonceB64.isEmpty() || ctB64.isEmpty()) {
            throw new IllegalStateException("rendezvous_bad_fields");
        }
        // 서명을 먼저 검증하고, 통과한 암호문만 복호화한다.
        verifySignature(sigKey, "nyangson-rendezvous-v3\n" + pairId + "\n"
                + seq + "\n" + issuedAt + "\n" + nonceB64 + "\n" + ctB64, sig);
        byte[] encKey = deriveV3Key(secretBytes, "nyangson-rendezvous-v3-enc");
        return normalize(decryptPointer(encKey,
                "nyangson-rendezvous-v3\n" + pairId + "\n" + seq + "\n" + issuedAt,
                nonceB64, ctB64));
    }

    private static byte[] deriveV3Key(byte[] secretBytes, String label)
            throws Exception {
        MessageDigest sha = MessageDigest.getInstance("SHA-256");
        sha.update(secretBytes);
        sha.update(label.getBytes(StandardCharsets.UTF_8));
        return sha.digest();
    }

    /** hex 비밀 파싱. 비어 있으면 null(마이그레이션), 형식이 틀리면 예외로
     *  막는다 — 깨진 비밀로 조용히 v1/v2로 내려가면 안 된다. */
    private static byte[] parseSecret(String secret) {
        if (secret == null || secret.trim().isEmpty()) return null;
        byte[] bytes = hexToBytes(secret.trim().toLowerCase(java.util.Locale.ROOT));
        if (bytes == null || bytes.length < 16) {
            throw new IllegalStateException("rendezvous_bad_secret");
        }
        return bytes;
    }

    private static byte[] hmacSha256(byte[] key, String message) throws Exception {
        Mac mac = Mac.getInstance("HmacSHA256");
        mac.init(new SecretKeySpec(key, "HmacSHA256"));
        return mac.doFinal(message.getBytes(StandardCharsets.UTF_8));
    }

    private static void verifySignature(byte[] key, String message, String sig)
            throws Exception {
        byte[] expected = hmacSha256(key, message);
        byte[] actual = hexToBytes(sig);
        if (actual == null || !MessageDigest.isEqual(expected, actual)) {
            throw new IllegalStateException("rendezvous_bad_signature");
        }
    }

    /** 암호형 비콘(v2/v3) 복호화. 키·AAD 유도는 호출자가 버전별로 한다. */
    private static String decryptPointer(byte[] encKey, String aad,
                                         String nonceB64, String ctB64)
            throws Exception {
        byte[] nonce = android.util.Base64.decode(nonceB64, android.util.Base64.DEFAULT);
        byte[] ct = android.util.Base64.decode(ctB64, android.util.Base64.DEFAULT);
        if (nonce.length != 12) {
            throw new IllegalStateException("rendezvous_bad_nonce");
        }
        Cipher cipher = Cipher.getInstance("AES/GCM/NoPadding");
        cipher.init(Cipher.DECRYPT_MODE, new SecretKeySpec(encKey, "AES"),
                new GCMParameterSpec(128, nonce));
        cipher.updateAAD(aad.getBytes(StandardCharsets.UTF_8));
        try {
            return new String(cipher.doFinal(ct), StandardCharsets.UTF_8).trim();
        } catch (Exception e) {
            throw new IllegalStateException("rendezvous_decrypt_failed");
        }
    }

    private static byte[] hexToBytes(String hex) {
        if (hex.length() % 2 != 0) return null;
        byte[] out = new byte[hex.length() / 2];
        for (int i = 0; i < out.length; i++) {
            int hi = Character.digit(hex.charAt(i * 2), 16);
            int lo = Character.digit(hex.charAt(i * 2 + 1), 16);
            if (hi < 0 || lo < 0) return null;
            out[i] = (byte) ((hi << 4) | lo);
        }
        return out;
    }

    private static String bytesToHex(byte[] bytes) {
        StringBuilder sb = new StringBuilder(bytes.length * 2);
        for (byte b : bytes) sb.append(String.format("%02x", b & 0xff));
        return sb.toString();
    }

    /**
     * 토큰을 보내기 전 릴레이 신원 확인. 인증 헤더 없이 랜덤 nonce를
     * 던지고, 우리 토큰 해시를 아는 쪽만 만들 수 있는 proof를 검증한다.
     * 실패/404면 토큰을 보내지 않고 예외 — 터널 주소가 남에게 재활용된
     * 경우 그쪽 서버가 device_token을 받아 가짜 비콘을 위조하는 걸 막는다.
     * 성공한 base+pair_id는 10분 캐시한다(토큰이 바뀌면 캐시 키도 바뀐다).
     *
     * 잔여 위험: pair_id가 없는 옛 페어링은 확인할 기준이 없어 검증을
     * 생략한다. 그 폰은 재페어링 전까지 주소 재활용 시 토큰이 샐 수 있다.
     */
    private void verifyIdentity() throws Exception {
        if (pairId.isEmpty()) return;
        String cacheKey = identityCacheKey();
        long nowMs = android.os.SystemClock.elapsedRealtime();
        if (cacheKey.equals(identityCachedKey) && nowMs < identityCacheUntilMs) {
            return;
        }
        byte[] nonceBytes = new byte[16];
        new SecureRandom().nextBytes(nonceBytes);
        String nonce = bytesToHex(nonceBytes);
        String url = base + "/identity?pair_id="
                + URLEncoder.encode(pairId, "UTF-8") + "&nonce=" + nonce;
        // 신원 확인에는 토큰도 앱 버전도 보내지 않는다.
        HttpURLConnection conn = openRaw(url, "GET", null, null);
        int status = conn.getResponseCode();
        String body = readBody(conn, status);
        conn.disconnect();
        if (status != 200) {
            throw new IllegalStateException("relay_identity_failed_http_" + status);
        }
        JSONObject json;
        try {
            json = new JSONObject(body);
        } catch (Exception e) {
            throw new IllegalStateException("relay_identity_failed");
        }
        String proof = json.optString("proof", "").trim()
                .toLowerCase(java.util.Locale.ROOT);
        if (!json.optBoolean("ok", false)
                || !pairId.equals(json.optString("pair_id", "").trim())) {
            throw new IllegalStateException("relay_identity_failed");
        }
        byte[] key = MessageDigest.getInstance("SHA-256")
                .digest(deviceToken.getBytes(StandardCharsets.UTF_8));
        byte[] expected = hmacSha256(key,
                "nyangson-identity-v1\n" + pairId + "\n" + nonce);
        byte[] actual = hexToBytes(proof);
        if (actual == null || !MessageDigest.isEqual(expected, actual)) {
            throw new IllegalStateException("relay_identity_failed");
        }
        identityCachedKey = cacheKey;
        identityCacheUntilMs = android.os.SystemClock.elapsedRealtime()
                + IDENTITY_CACHE_MS;
    }

    private String identityCacheKey() throws Exception {
        byte[] tokenHash = MessageDigest.getInstance("SHA-256")
                .digest(deviceToken.getBytes(StandardCharsets.UTF_8));
        return base + "\n" + pairId + "\n" + bytesToHex(tokenHash);
    }

    /** 401을 받으면 신원 캐시를 버린다 — 다음 호출은 다시 확인부터 한다. */
    private void invalidateIdentityCache() {
        try {
            if (identityCacheKey().equals(identityCachedKey)) {
                identityCachedKey = null;
                identityCacheUntilMs = 0;
            }
        } catch (Exception ignored) {}
    }

    /**
     * 광고 패킷: 실행/활성화 즉시 현재 버전·접근성 상태를 릴레이에 알린다.
     * 옛 릴레이(0.10.7 이하)에는 이 엔드포인트가 없어 404가 온다.
     * 그 경우 폴링 헤더만으로는 관제가 안 바뀌니, 호출자가
     * "릴레이 옛것"으로 안내해야 한다.
     */
    JSONObject hello(JSONObject payload) throws Exception {
        verifyIdentity();
        HttpURLConnection conn = open(base + "/hello", "POST");
        writeJson(conn, maybeSeal(payload, "hello"));
        int status = conn.getResponseCode();
        String body = readBody(conn, status);
        conn.disconnect();
        if (status == 401) {
            invalidateIdentityCache();
            throw new UnauthorizedException("bad_device_token");
        }
        if (status == 404) {
            throw new IllegalStateException(
                    "릴레이가 옛것이라 광고 패킷을 못 받아요 (bootstrap 한 줄 필요)");
        }
        if (status < 200 || status >= 300) {
            throw new IllegalStateException("hello_http_" + status + errorSuffix(body));
        }
        JSONObject json = body.trim().isEmpty()
                ? new JSONObject() : new JSONObject(body);
        // 응답 봉투(비밀 포함 가능)는 hello 방향 AAD로 연다. 평문은 마이그레이션 허용.
        return maybeOpen(json, "hello");
    }

    /** 연결 폐기. 기기 토큰 인증으로 자기 페어링을 릴레이에서 지운다. */
    void revoke() throws Exception {
        verifyIdentity();
        HttpURLConnection conn = open(base + "/pair/revoke", "POST");
        writeJson(conn, new JSONObject());
        int status = conn.getResponseCode();
        String body = readBody(conn, status);
        conn.disconnect();
        if (status == 401) {
            invalidateIdentityCache();
            throw new UnauthorizedException("bad_device_token");
        }
        if (status < 200 || status >= 300) {
            throw new IllegalStateException("revoke_http_" + status + errorSuffix(body));
        }
    }

    /**
     * 토큰 회전. 새 device_token + rendezvous_secret을 받는다.
     * 응답이 봉투면 옛 비밀로 연다(AAD hello 우선, claim/result 후보도
     * 태그가 맞는 것만 통과). 평문 응답은 마이그레이션으로 허용한다.
     */
    ClaimResult rotate() throws Exception {
        verifyIdentity();
        HttpURLConnection conn = open(base + "/pair/rotate", "POST");
        // 요청은 내용 없는 평문, 응답(새 토큰·비밀)만 hello 방향 봉투다.
        writeJson(conn, new JSONObject());
        int status = conn.getResponseCode();
        String body = readBody(conn, status);
        conn.disconnect();
        if (status == 401) {
            invalidateIdentityCache();
            throw new UnauthorizedException("bad_device_token");
        }
        if (status < 200 || status >= 300) {
            throw new IllegalStateException("rotate_http_" + status + errorSuffix(body));
        }
        JSONObject json = body.trim().isEmpty()
                ? new JSONObject() : new JSONObject(body);
        if (E2e.isEnvelope(json)) {
            if (e2eKey == null) {
                throw new SecurityException("e2e_envelope_but_no_secret");
            }
            Exception last = null;
            JSONObject opened = null;
            for (String direction : new String[]{"hello", "claim", "result"}) {
                try {
                    opened = E2e.open(e2eKey, aad(direction), json);
                    break;
                } catch (Exception e) {
                    last = e;
                }
            }
            if (opened == null) {
                throw new SecurityException("e2e_rotate_decrypt_failed"
                        + (last == null ? "" : ": " + last.getMessage()));
            }
            json = opened;
        }
        String token = json.optString("device_token", "").trim();
        if (token.isEmpty()) {
            throw new IllegalStateException("rotate_no_device_token");
        }
        String secret = json.optString("rendezvous_secret", "").trim();
        return new ClaimResult(token,
                json.optString("pair_id", pairId).trim(), null,
                secret.isEmpty() ? null : secret);
    }

    /** 폴링 결과. e2e=false면 평문 수신(마이그레이션)이라 감사 로그에 남긴다. */
    static final class PollResult {
        final JSONObject task;
        final boolean e2e;
        PollResult(JSONObject task, boolean e2e) {
            this.task = task;
            this.e2e = e2e;
        }
    }

    /** 작업이 있으면 PollResult, 없으면 null. 봉투 응답은 복호화해서 준다. */
    PollResult pollTask() throws Exception {
        verifyIdentity();
        HttpURLConnection conn = open(base + "/tasks/next?timeout=10", "GET");
        int status = conn.getResponseCode();
        if (status == 204) {
            conn.disconnect();
            return null;
        }
        String body = readBody(conn, status);
        conn.disconnect();
        if (status == 401) {
            invalidateIdentityCache();
            throw new UnauthorizedException("bad_device_token");
        }
        if (status != 200) {
            throw new IllegalStateException("tasks_next_http_" + status + errorSuffix(body));
        }
        if (body.trim().isEmpty()) return null;
        JSONObject json = new JSONObject(body);
        if (E2e.isEnvelope(json)) {
            if (e2eKey == null) {
                throw new SecurityException("e2e_envelope_but_no_secret");
            }
            return new PollResult(E2e.open(e2eKey, aad("task"), json), true);
        }
        return new PollResult(json, false);
    }

    void postResult(String taskId, JSONObject result) throws Exception {
        boolean ok = result.optBoolean("ok", false);
        JSONObject payload = new JSONObject();
        payload.put("ok", ok);
        payload.put("result", result);
        if (!ok) {
            // 릴레이는 result만 저장하므로 error는 result 안에도 들어 있다.
            // 최상위 error는 규약 {ok, result/error}를 눈으로 확인하기 위한 중복이다.
            payload.put("error", result.optString("error", "unknown_error"));
        }
        String path = "/tasks/" + URLEncoder.encode(taskId, "UTF-8") + "/result";
        verifyIdentity();
        HttpURLConnection conn = open(base + path, "POST");
        writeJson(conn, maybeSeal(payload, "result"));
        int status = conn.getResponseCode();
        String body = readBody(conn, status);
        conn.disconnect();
        if (status == 401) {
            invalidateIdentityCache();
            throw new UnauthorizedException("bad_device_token");
        }
        if (status < 200 || status >= 300) {
            throw new IllegalStateException("result_http_" + status + errorSuffix(body));
        }
    }

    /** 체크포인트 등록. 반환 checkpoint id. */
    String postCheckpoint(String routineId, String question, JSONObject snapshot)
            throws Exception {
        JSONObject payload = new JSONObject();
        payload.put("routine_id", routineId == null ? "" : routineId);
        payload.put("question", question == null ? "" : question);
        if (snapshot != null) payload.put("snapshot", snapshot);
        verifyIdentity();
        HttpURLConnection conn = open(base + "/checkpoints", "POST");
        writeJson(conn, payload);
        int status = conn.getResponseCode();
        String body = readBody(conn, status);
        conn.disconnect();
        if (status == 401) {
            invalidateIdentityCache();
            throw new UnauthorizedException("bad_device_token");
        }
        if (status < 200 || status >= 300) {
            throw new IllegalStateException("checkpoint_http_" + status + errorSuffix(body));
        }
        return new JSONObject(body).optString("id", "");
    }

    /** 판단이 왔으면 {status:decided, decision, branch_steps}, 아직이면 pending. */
    JSONObject pollCheckpoint(String cpId) throws Exception {
        String path = "/checkpoints/" + URLEncoder.encode(cpId, "UTF-8") + "?timeout=5";
        verifyIdentity();
        HttpURLConnection conn = open(base + path, "GET");
        int status = conn.getResponseCode();
        String body = readBody(conn, status);
        conn.disconnect();
        if (status == 401) {
            invalidateIdentityCache();
            throw new UnauthorizedException("bad_device_token");
        }
        if (status != 200) {
            throw new IllegalStateException("checkpoint_poll_http_" + status
                    + errorSuffix(body));
        }
        return new JSONObject(body);
    }

    private HttpURLConnection open(String url, String method) throws Exception {
        HttpURLConnection conn = openRaw(url, method, deviceToken, appVersion);
        if (e2eKey != null) {
            // 릴레이가 작업 응답을 봉투로 감싸도록 알린다.
            conn.setRequestProperty("X-Nyangson-E2E", "1");
        }
        return conn;
    }

    private static HttpURLConnection openRaw(String url, String method, String bearer,
                                             String appVersion)
            throws Exception {
        HttpURLConnection conn = (HttpURLConnection) new URL(url).openConnection();
        // 리다이렉트를 따라가면 토큰/코드가 다른 호스트로 샐 수 있다.
        conn.setInstanceFollowRedirects(false);
        conn.setRequestMethod(method);
        conn.setConnectTimeout(5_000);
        conn.setReadTimeout(15_000);
        if (bearer != null && !bearer.isEmpty()) {
            conn.setRequestProperty("Authorization", "Bearer " + bearer);
        }
        if (appVersion != null && !appVersion.trim().isEmpty()) {
            // 실제 설치 버전 보고: 관제가 MANIFEST apk_version과 자동 대조한다.
            conn.setRequestProperty("X-Nyangson-Version", appVersion.trim());
        }
        conn.setRequestProperty("Connection", "keep-alive");
        return conn;
    }

    private static void writeJson(HttpURLConnection conn, JSONObject payload) throws Exception {
        conn.setDoOutput(true);
        conn.setRequestProperty("Content-Type", "application/json; charset=utf-8");
        byte[] bytes = payload.toString().getBytes(StandardCharsets.UTF_8);
        conn.setFixedLengthStreamingMode(bytes.length);
        try (OutputStream os = conn.getOutputStream()) {
            os.write(bytes);
        }
    }

    private static String errorSuffix(String body) {
        try {
            String error = new JSONObject(body).optString("error", "");
            return error.isEmpty() ? "" : ": " + error;
        } catch (Exception ignored) {
            return "";
        }
    }

    private static String readBody(HttpURLConnection conn, int status) throws Exception {
        InputStream in = status >= 400 ? conn.getErrorStream() : conn.getInputStream();
        if (in == null) return "";
        StringBuilder sb = new StringBuilder();
        try (BufferedReader r = new BufferedReader(
                new InputStreamReader(in, StandardCharsets.UTF_8))) {
            String line;
            while ((line = r.readLine()) != null) sb.append(line);
        }
        return sb.toString();
    }
}
