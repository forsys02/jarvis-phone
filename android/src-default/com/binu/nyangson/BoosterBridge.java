package com.binu.nyangson;

import android.content.Context;

import org.json.JSONObject;

/**
 * 기본 빌드용 부스터 브리지. page2 부스터 코드(내장 ADB/Tailscale)는
 * 기본 APK에 아예 들어가지 않는다 — 이 파일이 그 자리의 전부이고,
 * 부스터 액션은 booster_not_included로 거부한다. 부스터 포함 빌드는
 * src-booster의 같은 이름 파일이 대신 컴파일된다(./build.sh --booster).
 */
final class BoosterBridge {
    static final boolean INCLUDED = false;

    private BoosterBridge() {}

    private static SecurityException notIncluded(String what) {
        return new SecurityException("booster_not_included: " + what
                + " (기본 빌드에는 page2 부스터가 없어요)");
    }

    static boolean consent(Context c) { return false; }
    static void setConsent(Context c, boolean on) { throw notIncluded("booster_consent"); }
    static JSONObject status(Context c) { throw notIncluded("booster_status"); }
    static JSONObject openScreen(Context c, String screen) { throw notIncluded("booster_open"); }
    static void showPairNotification(Context c) { throw notIncluded("booster_pair"); }
    static JSONObject pairWithCode(Context c, String code) { throw notIncluded("adb_pair"); }
    static JSONObject connectInternal(Context c) { throw notIncluded("adb_connect"); }
    static JSONObject grantSelf(Context c) { throw notIncluded("adb_grant_self"); }
    static JSONObject wirelessDebug(Context c, boolean on) {
        throw notIncluded(on ? "wireless_debug_on" : "wireless_debug_off");
    }
    static JSONObject tailscale(Context c, boolean on) {
        throw notIncluded(on ? "tailscale_on" : "tailscale_off");
    }
    static boolean fixed5555(Context c) { return false; }
    static JSONObject setFixed5555(Context c, boolean on) {
        throw notIncluded("adb_fixed_5555");
    }
    static boolean shellAllowed(String command) { return false; }
    static void scheduleBootRecovery(Context c) { /* 기본 빌드: 부스터 없음 */ }

    /** 릴레이 부스터 액션 실행. 기본 빌드는 전부 거부한다. */
    static JSONObject run(Context ctx, String action, JSONObject step) {
        throw notIncluded(action);
    }
}
