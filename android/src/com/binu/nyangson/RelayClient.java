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

/**
 * 릴레이 아웃바운드 클라이언트. 인바운드 포트 없음.
 * 규약 (relay/relay.py와 동일):
 *   POST {relay}/pair/claim {code, device}        -> {device_token, ...}
 *   GET  {relay}/tasks/next?timeout=5             Authorization: Bearer <device_token>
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

    RelayClient(String relayUrl, String deviceToken) {
        this.base = normalize(relayUrl);
        this.deviceToken = deviceToken == null ? "" : deviceToken.trim();
    }

    private static String normalize(String relayUrl) {
        String u = relayUrl.trim();
        while (u.endsWith("/")) u = u.substring(0, u.length() - 1);
        return u;
    }

    /**
     * 페어링 코드 1회 교환. 반환값 device_token만 호출자가 저장하고,
     * 코드 자체는 저장하지 않는다.
     */
    static String claim(String relayUrl, String code, String device) throws Exception {
        JSONObject payload = new JSONObject();
        payload.put("code", code.trim());
        payload.put("device", device);
        HttpURLConnection conn = openRaw(normalize(relayUrl) + "/pair/claim", "POST", null);
        writeJson(conn, payload);
        int status = conn.getResponseCode();
        String body = readBody(conn, status);
        conn.disconnect();
        if (status < 200 || status >= 300) {
            throw new IllegalStateException("pair_claim_http_" + status + errorSuffix(body));
        }
        String token = new JSONObject(body).optString("device_token", "").trim();
        if (token.isEmpty()) throw new IllegalStateException("pair_claim_no_device_token");
        return token;
    }

    /** 작업이 있으면 릴레이 task JSONObject 그대로, 없으면 null. */
    JSONObject pollTask() throws Exception {
        HttpURLConnection conn = open(base + "/tasks/next?timeout=5", "GET");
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
        String path = "/checkpoints/" + URLEncoder.encode(cpId, "UTF-8");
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
        return openRaw(url, method, deviceToken);
    }

    private static HttpURLConnection openRaw(String url, String method, String bearer)
            throws Exception {
        HttpURLConnection conn = (HttpURLConnection) new URL(url).openConnection();
        conn.setRequestMethod(method);
        conn.setConnectTimeout(10_000);
        conn.setReadTimeout(15_000);
        if (bearer != null && !bearer.isEmpty()) {
            conn.setRequestProperty("Authorization", "Bearer " + bearer);
        }
        conn.setRequestProperty("X-Nyangson-Version", "0.4.0");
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
