package com.binu.nyangson;

import android.content.Context;
import android.content.SharedPreferences;

/**
 * 릴레이 주소·기기 토큰·희망 상태 저장.
 * 페어링 코드는 1회용이라 저장하지 않는다. claim으로 받은 device_token만 저장한다.
 */
final class Config {
    static final String PREFS = "nyangson";
    static final String KEY_URL = "relay_url";
    static final String KEY_DEVICE_TOKEN = "device_token";
    /** 구버전 키. 읽지 않고, 저장 시 지워서 코드가 기기에 남지 않게 한다. */
    static final String KEY_LEGACY_CODE = "pairing_code";
    static final String KEY_DESIRED_ON = "desired_on";
    static final String KEY_LAST_STATUS = "last_status";

    private Config() {}

    static SharedPreferences prefs(Context c) {
        return c.getSharedPreferences(PREFS, Context.MODE_PRIVATE);
    }

    static String relayUrl(Context c) {
        return prefs(c).getString(KEY_URL, "").trim();
    }

    static String deviceToken(Context c) {
        return prefs(c).getString(KEY_DEVICE_TOKEN, "").trim();
    }

    static boolean desiredOn(Context c) {
        return prefs(c).getBoolean(KEY_DESIRED_ON, false);
    }

    static boolean configured(Context c) {
        return !relayUrl(c).isEmpty() && !deviceToken(c).isEmpty();
    }

    /** 페어링 성공 후에만 호출한다. 코드 자체는 어디에도 저장하지 않는다. */
    static void savePairing(Context c, String url, String deviceToken) {
        prefs(c).edit()
                .putString(KEY_URL, url.trim())
                .putString(KEY_DEVICE_TOKEN, deviceToken.trim())
                .remove(KEY_LEGACY_CODE)
                .apply();
    }

    static void setDesiredOn(Context c, boolean on) {
        prefs(c).edit().putBoolean(KEY_DESIRED_ON, on).apply();
    }

    static void setLastStatus(Context c, String s) {
        prefs(c).edit().putString(KEY_LAST_STATUS, s).apply();
    }

    static String lastStatus(Context c) {
        return prefs(c).getString(KEY_LAST_STATUS, "아직 연결 안 함");
    }
}
