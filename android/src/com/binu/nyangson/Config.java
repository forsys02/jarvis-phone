package com.binu.nyangson;

import android.content.ComponentName;
import android.content.Context;
import android.content.SharedPreferences;
import android.os.Build;
import android.provider.Settings;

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
    /** 랑데부 포인터: VM 리셋/터널 주소 변경 시 폰이 새 주소를 찾는 고정 URL. */
    static final String KEY_RENDEZVOUS_URL = "rendezvous_url";
    static final String KEY_PAIR_ID = "pair_id";
    static final String KEY_RENDEZVOUS_SEQ = "rendezvous_seq";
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
        savePairing(c, url, deviceToken, null, null);
    }

    static void savePairing(Context c, String url, String deviceToken,
                            String pairId, String rendezvousUrl) {
        // 새 페어링은 https 릴레이만 저장한다. 옛 http 설정의 폴링은
        // 건드리지 않지만, 재페어링 시점에는 https로 갈아타야 한다.
        if (!PairingLink.isHttpsUrl(url)) {
            throw new IllegalArgumentException("relay_url_must_be_https");
        }
        if (rendezvousUrl != null && !PairingLink.isHttpsUrl(rendezvousUrl)) {
            rendezvousUrl = null;  // https 아닌 포인터는 저장하지 않는다
        }
        android.content.SharedPreferences.Editor e = prefs(c).edit()
                .putString(KEY_URL, url.trim())
                .putString(KEY_DEVICE_TOKEN, deviceToken.trim())
                .remove(KEY_LEGACY_CODE);
        if (pairId != null && !pairId.trim().isEmpty()) {
            // 새 페어링이면 포인터 순번을 처음부터 받는다.
            if (!pairId.trim().equals(pairId(c))) e.putLong(KEY_RENDEZVOUS_SEQ, 0);
            e.putString(KEY_PAIR_ID, pairId.trim());
        }
        if (rendezvousUrl != null && !rendezvousUrl.trim().isEmpty()) {
            e.putString(KEY_RENDEZVOUS_URL, rendezvousUrl.trim());
        }
        e.apply();
    }

    static String rendezvousUrl(Context c) {
        return prefs(c).getString(KEY_RENDEZVOUS_URL, "").trim();
    }

    static String pairId(Context c) {
        return prefs(c).getString(KEY_PAIR_ID, "").trim();
    }

    static long rendezvousSeq(Context c) {
        return prefs(c).getLong(KEY_RENDEZVOUS_SEQ, 0);
    }

    /** 이미 페어링된 폰에 랑데부 주소만 나중에 켜줄 때 (재페어링 없이). */
    static void saveRendezvousUrl(Context c, String rendezvousUrl) {
        if (!PairingLink.isHttpsUrl(rendezvousUrl)) return;
        prefs(c).edit().putString(KEY_RENDEZVOUS_URL, rendezvousUrl.trim()).apply();
    }

    /** 서명 검증된 포인터로 릴레이 주소만 갈아탄다. 토큰은 그대로다. */
    static void applyRendezvous(Context c, String relayUrl, String pairId, long seq) {
        if (!PairingLink.isHttpsUrl(relayUrl)) {
            throw new IllegalArgumentException("rendezvous_relay_must_be_https");
        }
        prefs(c).edit()
                .putString(KEY_URL, relayUrl.trim())
                .putString(KEY_PAIR_ID, pairId.trim())
                .putLong(KEY_RENDEZVOUS_SEQ, seq)
                .apply();
    }

    static void setDesiredOn(Context c, boolean on) {
        prefs(c).edit().putBoolean(KEY_DESIRED_ON, on).apply();
    }

    static void setLastStatus(Context c, String s) {
        prefs(c).edit().putString(KEY_LAST_STATUS, s).apply();
    }

    /** 설치된 패키지의 실제 versionName. 릴레이 보고·관제 자동 대조용.
     *  하드코딩하면 업데이트 뒤에도 옛 버전으로 보고돼 관제가 틀린다. */
    static String appVersion(Context c) {
        try {
            String v = c.getPackageManager()
                    .getPackageInfo(c.getPackageName(), 0).versionName;
            return v == null ? "" : v.trim();
        } catch (Exception e) {
            return "";
        }
    }

    /** 접근성 서비스가 실제로 켜져 있는가. 광고 패킷·활성화 버튼 공용. */
    static boolean accessibilityEnabled(Context c) {
        if (HandService.instance != null) return true;
        try {
            String enabled = Settings.Secure.getString(
                    c.getContentResolver(), Settings.Secure.ENABLED_ACCESSIBILITY_SERVICES);
            if (enabled == null) return false;
            ComponentName me = new ComponentName(c, HandService.class);
            for (String part : enabled.split(":")) {
                if (me.equals(ComponentName.unflattenFromString(part))) return true;
            }
        } catch (Exception ignored) {}
        return false;
    }

    static long versionCode(Context c) {
        try {
            android.content.pm.PackageInfo info =
                    c.getPackageManager().getPackageInfo(c.getPackageName(), 0);
            return Build.VERSION.SDK_INT >= 28
                    ? info.getLongVersionCode() : info.versionCode;
        } catch (Exception e) {
            return 0;
        }
    }

    static String lastStatus(Context c) {
        return prefs(c).getString(KEY_LAST_STATUS, "아직 연결 안 함");
    }
}
