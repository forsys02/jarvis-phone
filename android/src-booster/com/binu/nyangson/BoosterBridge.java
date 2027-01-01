package com.binu.nyangson;

import android.content.Context;

import org.json.JSONObject;

/**
 * 부스터 포함 빌드용 브리지(./build.sh --booster). page2 코드
 * (Booster/AdbManager/BoosterReceiver + libadb/spake2/BC)는 이 빌드에만
 * 들어간다. 기본 빌드는 src-default의 거부 전용 브리지가 대신 들어간다.
 * 릴레이 부스터 액션은 사용자가 앱에서 켠 허용(기능 토글, 기본 OFF)이
 * 있어야 실행된다 — booster_status 읽기 전용만 예외다.
 */
final class BoosterBridge {
    static final boolean INCLUDED = true;

    private BoosterBridge() {}

    static boolean consent(Context c) { return Booster.consent(c); }
    static void setConsent(Context c, boolean on) { Booster.setConsent(c, on); }
    static JSONObject status(Context c) throws Exception { return Booster.status(c); }
    static JSONObject openScreen(Context c, String screen) throws Exception {
        return Booster.openScreen(c, screen);
    }
    static void showPairNotification(Context c) { Booster.showPairNotification(c); }
    static JSONObject pairWithCode(Context c, String code) throws Exception {
        return AdbManager.get(c).pairWithCode(code);
    }
    static JSONObject connectInternal(Context c) throws Exception {
        return AdbManager.get(c).connectInternal();
    }
    static JSONObject grantSelf(Context c) throws Exception {
        return AdbManager.get(c).grantSelf();
    }
    static JSONObject wirelessDebug(Context c, boolean on) throws Exception {
        return Booster.wirelessDebug(c, on);
    }
    static JSONObject tailscale(Context c, boolean on) throws Exception {
        return Booster.tailscale(c, on);
    }
    static boolean fixed5555(Context c) { return Booster.fixed5555(c); }
    static JSONObject setFixed5555(Context c, boolean on) throws Exception {
        return AdbManager.get(c).applyFixed5555(on);
    }
    static boolean shellAllowed(String command) { return AdbManager.shellAllowed(command); }
    static void scheduleBootRecovery(Context c) { BoosterReceiver.scheduleBootRecovery(c); }

    /** 릴레이 부스터 액션 실행. 허용 토글이 꺼져 있으면 feature_disabled. */
    static JSONObject run(Context ctx, String action, JSONObject step) throws Exception {
        switch (action) {
            case "booster_status":
                return Booster.status(ctx);
            case "booster_open":
                Booster.requireConsent(ctx, action);
                return Booster.openScreen(ctx, step.optString("screen", ""));
            case "adb_pair":
                Booster.requireConsent(ctx, action);
                return AdbManager.get(ctx).pairWithCode(step.optString("code", ""), step.optInt("pairing_port", -1));
            case "adb_connect":
                Booster.requireConsent(ctx, action);
                return AdbManager.get(ctx).connectInternal(step.optInt("connect_port", -1));
            case "adb_batch":
                Booster.requireConsent(ctx, action);
                return AdbManager.get(ctx).batch(step.optJSONArray("commands"));
            case "adb_one_cue":
                Booster.requireConsent(ctx, action);
                return AdbManager.get(ctx).oneCue(step.optJSONArray("ops"));
            case "adb_shell":
                Booster.requireConsent(ctx, action);
                return AdbManager.get(ctx).shell(step.optString("command", ""));
            case "adb_grant_self":
                Booster.requireConsent(ctx, action);
                return AdbManager.get(ctx).grantSelf();
            case "adb_fixed_5555":
                Booster.requireConsent(ctx, action);
                return AdbManager.get(ctx).applyFixed5555(step.optBoolean("on", true));
            case "wireless_debug_on":
                Booster.requireConsent(ctx, action);
                return Booster.wirelessDebug(ctx, true);
            case "wireless_debug_off":
                Booster.requireConsent(ctx, action);
                return Booster.wirelessDebug(ctx, false);
            case "tailscale_on":
                Booster.requireConsent(ctx, action);
                return Booster.tailscale(ctx, true);
            case "tailscale_off":
                Booster.requireConsent(ctx, action);
                return Booster.tailscale(ctx, false);
            default:
                throw new IllegalArgumentException("unknown_booster_action: " + action);
        }
    }
}
