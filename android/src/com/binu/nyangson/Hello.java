package com.binu.nyangson;

import android.content.Context;
import android.os.Build;
import android.os.PowerManager;

import org.json.JSONObject;

/**
 * 광고 패킷(hello): 냥손이 스스로 현재 상태를 관제(릴레이)에 알린다.
 *
 * 예전에는 폴링 헤더(X-Nyangson-Version)로만 버전을 실어 보내서,
 * 업데이트 후 앱을 열어도 서비스가 안 돌거나 접근성이 꺼져 있으면
 * 관제가 옛 기록만 보여줬다. 그래서 실행/활성화 터치/접근성 변경
 * 순간에 이 패킷을 먼저 보낸다. 받는 쪽은 POST /hello이며, 관제는
 * health device_summary로 바로 읽는다.
 */
final class Hello {

    interface Callback {
        void onResult(JSONObject result, String error);
    }

    private static volatile long lastSentAtMs;

    private Hello() {}

    static JSONObject payload(Context c, boolean serviceRunning) throws Exception {
        JSONObject p = new JSONObject();
        p.put("apk_version", Config.appVersion(c));
        p.put("version_code", Config.versionCode(c));
        p.put("accessibility_enabled", Config.accessibilityEnabled(c));
        p.put("battery_exempt", isBatteryExempt(c));
        p.put("desired_on", Config.desiredOn(c));
        p.put("service_running", serviceRunning);
        p.put("device", deviceName());
        p.put("device_fp_hash", DeviceFingerprint.hash(c));
        p.put("protocol_version", "1.0");
        p.put("e2e", !Config.rendezvousSecret(c).isEmpty());
        p.put("booster_included", BoosterBridge.INCLUDED);
        // 비콘 v3 비밀이 아직 없으면 릴레이에 달라고 한다. 이미 있으면
        // 매번 실어 보내지 않는다(비밀은 응답으로만 오고, 자주 오갈수록 샌다).
        if (Config.rendezvousSecret(c).isEmpty()) {
            p.put("want_rendezvous_secret", true);
        }
        return p;
    }

    private static final long ROTATE_AFTER_MS = 30L * 24 * 3600 * 1000;
    private static final long ROTATE_RETRY_MS = 24L * 3600 * 1000;

    /**
     * 마지막 회전(또는 페어링) 후 30일이 지났으면 토큰 회전을 시도한다.
     * 실패하면 기존 토큰·비밀을 유지하고 하루 뒤 다시 시도한다.
     * 회전 기록이 없는 기존 설치는 즉시 한 번 시도한다.
     */
    static boolean maybeAutoRotate(Context c) {
        if (!Config.configured(c)) return false;
        long now = System.currentTimeMillis();
        long last = Config.lastRotateAt(c);
        if (last > 0 && now - last < ROTATE_AFTER_MS) return false;
        if (now - Config.lastRotateAttempt(c) < ROTATE_RETRY_MS
                && Config.lastRotateAttempt(c) > 0) return false;
        Config.markRotateAttempt(c);
        try {
            RelayClient client = new RelayClient(
                    Config.relayUrl(c), Config.deviceToken(c), Config.pairId(c),
                    Config.appVersion(c), Config.rendezvousSecret(c));
            RelayClient.ClaimResult rotated = client.rotate();
            Config.saveRotation(c, rotated.deviceToken, rotated.rendezvousSecret);
            Security.audit(c, "token_rotate", "ok",
                    !Config.rendezvousSecret(c).isEmpty(), "auto_rotate_30d");
            return true;
        } catch (Exception e) {
            Security.audit(c, "token_rotate", "failed", null,
                    "auto_rotate_failed_keep_existing");
            return false;
        }
    }

    /** 동기 전송. 페어링 안 됐으면 예외. 옛 릴레이(hello 없음)는 404로 구분된다. */
    static JSONObject send(Context c, boolean serviceRunning) throws Exception {
        if (!Config.configured(c)) {
            throw new IllegalStateException("아직 페어링 안 됨");
        }
        maybeAutoRotate(c);
        RelayClient client = new RelayClient(
                Config.relayUrl(c), Config.deviceToken(c), Config.pairId(c),
                Config.appVersion(c), Config.rendezvousSecret(c));
        JSONObject out = client.hello(payload(c, serviceRunning));
        // 비콘 v3 비밀을 받았으면 저장한다. 이후 비콘은 v3만 받는다.
        String secret = out.optString("rendezvous_secret", "").trim();
        if (!secret.isEmpty()) Config.saveRendezvousSecret(c, secret);
        // 릴레이가 비콘 칸을 새로 만들었으면 그 주소를 저장한다.
        // 기존 페어링 폰도 재페어링 없이 자동 재연결이 켜진다.
        // 단 이미 주소가 있으면 교체하지 않는다 — hello 응답으로 기존
        // 랑데부 칸을 다른 칸으로 갈아치우는 경로를 만들지 않는다.
        String rendezvous = out.optString("rendezvous_url", "").trim();
        if (rendezvous.startsWith("https://")
                && Config.rendezvousUrl(c).isEmpty()) {
            Config.saveRendezvousUrl(c, rendezvous);
        }
        lastSentAtMs = System.currentTimeMillis();
        return out;
    }

    /**
     * 비동기 전송. force=false면 10초 안에 이미 보낸 경우 건너뛴다
     * (앱 재개가 연달아 일어날 때 중복 방지). 활성화 버튼은 force=true.
     */
    static void sendAsync(final Context c, final boolean serviceRunning,
                          boolean force, final Callback callback) {
        if (!Config.configured(c)) {
            if (callback != null) callback.onResult(null, "아직 페어링 안 됨");
            return;
        }
        long now = System.currentTimeMillis();
        if (!force && now - lastSentAtMs < 10_000) {
            if (callback != null) callback.onResult(null, null); // 방금 보냄
            return;
        }
        lastSentAtMs = now;
        final Context app = c.getApplicationContext();
        new Thread(() -> {
            try {
                JSONObject out = send(app, serviceRunning);
                if (callback != null) callback.onResult(out, null);
            } catch (Exception e) {
                if (callback != null) {
                    callback.onResult(null,
                            e.getMessage() == null ? String.valueOf(e) : e.getMessage());
                }
            }
        }, "nyangson-hello").start();
    }

    private static boolean isBatteryExempt(Context c) {
        try {
            PowerManager pm = c.getSystemService(PowerManager.class);
            return pm != null && pm.isIgnoringBatteryOptimizations(c.getPackageName());
        } catch (Exception e) {
            return false;
        }
    }

    private static String deviceName() {
        String maker = Build.MANUFACTURER == null ? "" : Build.MANUFACTURER.trim();
        String model = Build.MODEL == null ? "" : Build.MODEL.trim();
        String name = (maker + " " + model).trim();
        return name.isEmpty() ? "android" : name;
    }
}
