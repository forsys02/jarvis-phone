package com.binu.nyangson;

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
import javax.crypto.Mac;
import javax.crypto.spec.SecretKeySpec;

/**
 * 릴레이 아웃바운드 클라이언트. 인바운드 포트 없음.
 * 규약 (relay/relay.py와 동일):
 *   POST {relay}/pair/claim {code, device}        -> {device_token, pair_id,
 *                                                     rendezvous_url, ...}
 *   GET  {rendezvous pointer URL} (고정 공개 주소, 인증 헤더 없음)
 *        -> {v, pair_id, relay_url, seq, issued_at, sig}  HMAC 서명 검증 후
 *           릴레이 주소만 교체 (VM 리셋/터널 주소 변경 자동 재연결)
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
    private final String appVersion;

    RelayClient(String relayUrl, String deviceToken, String appVersion) {
        this.base = normalize(relayUrl);
        this.deviceToken = deviceToken == null ? "" : deviceToken.trim();
        this.appVersion = appVersion == null ? "" : appVersion.trim();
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
        ClaimResult(String deviceToken, String pairId, String rendezvousUrl) {
            this.deviceToken = deviceToken;
            this.pairId = pairId;
            this.rendezvousUrl = rendezvousUrl;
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
        JSONObject payload = new JSONObject();
        payload.put("code", code.trim());
        payload.put("device", device);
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
        String token = json.optString("device_token", "").trim();
        if (token.isEmpty()) throw new IllegalStateException("pair_claim_no_device_token");
        String rendezvous = json.optString("rendezvous_url", "").trim();
        return new ClaimResult(token, json.optString("pair_id", "").trim(),
                rendezvous.isEmpty() ? null : rendezvous);
    }

    /**
     * 랑데부 포인터를 고정 주소에서 읽어 서명을 검증한다.
     * 인증 헤더를 보내지 않는다(토큰이 포인터 호스트에 새면 안 된다).
     * 검증: https 주소만, pair_id 일치(알고 있을 때), seq 단조 증가,
     * issued_at 신선도(7일), HMAC-SHA256(키=SHA-256(device_token)).
     * 통과 못 하면 예외 — 주소는 바꾸지 않는다.
     */
    static Pointer fetchRendezvous(String pointerUrl, String deviceToken,
                                   String knownPairId, long lastSeq) throws Exception {
        if (pointerUrl == null || !pointerUrl.startsWith("https://")) {
            throw new IllegalStateException("rendezvous_url_must_be_https");
        }
        // 랑데부 포인터 호스트에는 토큰도 앱 버전도 보내지 않는다.
        HttpURLConnection conn = openRaw(pointerUrl, "GET", null, null);
        int status = conn.getResponseCode();
        String body = readBody(conn, status);
        conn.disconnect();
        if (status != 200) throw new IllegalStateException("rendezvous_http_" + status);
        if (body.length() > 16384) throw new IllegalStateException("rendezvous_too_large");
        JSONObject json = new JSONObject(body);
        if (json.optInt("v", 0) != 1) throw new IllegalStateException("rendezvous_bad_version");
        String pairId = json.optString("pair_id", "").trim();
        String relayUrl = normalize(json.optString("relay_url", "").trim());
        long seq = json.optLong("seq", 0);
        long issuedAt = json.optLong("issued_at", 0);
        String sig = json.optString("sig", "").trim().toLowerCase(java.util.Locale.ROOT);
        if (pairId.isEmpty() || !relayUrl.startsWith("https://") || seq <= 0) {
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
        byte[] key = MessageDigest.getInstance("SHA-256")
                .digest(deviceToken.trim().getBytes(StandardCharsets.UTF_8));
        Mac mac = Mac.getInstance("HmacSHA256");
        mac.init(new SecretKeySpec(key, "HmacSHA256"));
        String message = "nyangson-rendezvous-v1\n" + pairId + "\n" + relayUrl
                + "\n" + seq + "\n" + issuedAt;
        byte[] expected = mac.doFinal(message.getBytes(StandardCharsets.UTF_8));
        byte[] actual = hexToBytes(sig);
        if (actual == null || !MessageDigest.isEqual(expected, actual)) {
            throw new IllegalStateException("rendezvous_bad_signature");
        }
        return new Pointer(relayUrl, pairId, seq);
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

    /**
     * 광고 패킷: 실행/활성화 즉시 현재 버전·접근성 상태를 릴레이에 알린다.
     * 옛 릴레이(0.10.7 이하)에는 이 엔드포인트가 없어 404가 온다.
     * 그 경우 폴링 헤더만으로는 관제가 안 바뀌니, 호출자가
     * "릴레이 옛것"으로 안내해야 한다.
     */
    JSONObject hello(JSONObject payload) throws Exception {
        HttpURLConnection conn = open(base + "/hello", "POST");
        writeJson(conn, payload);
        int status = conn.getResponseCode();
        String body = readBody(conn, status);
        conn.disconnect();
        if (status == 401) throw new UnauthorizedException("bad_device_token");
        if (status == 404) {
            throw new IllegalStateException(
                    "릴레이가 옛것이라 광고 패킷을 못 받아요 (bootstrap 한 줄 필요)");
        }
        if (status < 200 || status >= 300) {
            throw new IllegalStateException("hello_http_" + status + errorSuffix(body));
        }
        return body.trim().isEmpty() ? new JSONObject() : new JSONObject(body);
    }

    /** 작업이 있으면 릴레이 task JSONObject 그대로, 없으면 null. */
    JSONObject pollTask() throws Exception {
        HttpURLConnection conn = open(base + "/tasks/next?timeout=10", "GET");
        int status = conn.getResponseCode();
        if (status == 204) {
            conn.disconnect();
            return null;
        }
        String body = readBody(conn, status);
        conn.disconnect();
        if (status == 401) throw new UnauthorizedException("bad_device_token");
        if (status != 200) {
            throw new IllegalStateException("tasks_next_http_" + status + errorSuffix(body));
        }
        if (body.trim().isEmpty()) return null;
        return new JSONObject(body);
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
        HttpURLConnection conn = open(base + path, "POST");
        writeJson(conn, payload);
        int status = conn.getResponseCode();
        String body = readBody(conn, status);
        conn.disconnect();
        if (status == 401) throw new UnauthorizedException("bad_device_token");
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
        HttpURLConnection conn = open(base + "/checkpoints", "POST");
        writeJson(conn, payload);
        int status = conn.getResponseCode();
        String body = readBody(conn, status);
        conn.disconnect();
        if (status == 401) throw new UnauthorizedException("bad_device_token");
        if (status < 200 || status >= 300) {
            throw new IllegalStateException("checkpoint_http_" + status + errorSuffix(body));
        }
        return new JSONObject(body).optString("id", "");
    }

    /** 판단이 왔으면 {status:decided, decision, branch_steps}, 아직이면 pending. */
    JSONObject pollCheckpoint(String cpId) throws Exception {
        String path = "/checkpoints/" + URLEncoder.encode(cpId, "UTF-8") + "?timeout=5";
        HttpURLConnection conn = open(base + path, "GET");
        int status = conn.getResponseCode();
        String body = readBody(conn, status);
        conn.disconnect();
        if (status == 401) throw new UnauthorizedException("bad_device_token");
        if (status != 200) {
            throw new IllegalStateException("checkpoint_poll_http_" + status
                    + errorSuffix(body));
        }
        return new JSONObject(body);
    }

    private HttpURLConnection open(String url, String method) throws Exception {
        return openRaw(url, method, deviceToken, appVersion);
    }

    private static HttpURLConnection openRaw(String url, String method, String bearer,
                                             String appVersion)
            throws Exception {
        HttpURLConnection conn = (HttpURLConnection) new URL(url).openConnection();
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
