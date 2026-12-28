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
    static final String KEY_PC_URL = "pc_url";
    static final String KEY_PC_TOKEN = "pc_token";
    static final String KEY_DEVICE_TOKEN = "device_token";
    /** 구버전 키. 읽지 않고, 저장 시 지워서 코드가 기기에 남지 않게 한다. */
    static final String KEY_LEGACY_CODE = "pairing_code";
    static final String KEY_DESIRED_ON = "desired_on";
    /** 랑데부 포인터: VM 리셋/터널 주소 변경 시 폰이 새 주소를 찾는 고정 URL. */
    static final String KEY_RENDEZVOUS_URL = "rendezvous_url";
    static final String KEY_PAIR_ID = "pair_id";
    static final String KEY_RENDEZVOUS_SEQ = "rendezvous_seq";
    /** 랑데부 비콘 v3 전용 비밀(hex). 토큰 해시와 분리돼 relay_data
     *  유출만으로는 비콘을 위조할 수 없다. claim/hello로만 받는다. */
    static final String KEY_RENDEZVOUS_SECRET = "rendezvous_secret";
    static final String KEY_LAST_STATUS = "last_status";
    /** 마지막 토큰 회전(또는 페어링) 시각 epoch ms. 30일 지나면 hello 때 자동 회전. */
    static final String KEY_LAST_ROTATE_AT = "last_rotate_at";
    static final String KEY_LAST_ROTATE_ATTEMPT = "last_rotate_attempt";
    /** 마지막으로 claim 성공한 내장 페어링 payload의 SHA-256 해시.
     *  공간에서 새 키 APK를 덮어쓰기 설치하면 해시가 달라져 재페어링을
     *  제안하고, 같은 APK 재실행 때는 무시한다. 원문은 저장하지 않는다. */
    static final String KEY_EMBEDDED_HASH = "embedded_pairing_hash";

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
        savePairing(c, url, deviceToken, pairId, rendezvousUrl, null);
    }

    /**
     * 새 페어링 결과를 저장한다. 인자가 null/빈 값이면 옛 설정을 남기지
     * 않고 지운다 — 옛 pair/포인터/비밀이 새 토큰과 섞이면 엉뚱한
     * 랑데부 칸을 읽거나 옛 비밀 기준으로 비콘을 검증하게 된다.
     * pair나 랑데부 주소가 바뀌면 포인터 순번(seq)은 0부터 다시 받는다.
     */
    static void savePairing(Context c, String url, String deviceToken,
                            String pairId, String rendezvousUrl,
                            String rendezvousSecret) {
        // 새 페어링은 https 릴레이만 저장한다. 옛 http 설정의 폴링은
        // 건드리지 않지만, 재페어링 시점에는 https로 갈아타야 한다.
        if (!PairingLink.isHttpsUrl(url)) {
            throw new IllegalArgumentException("relay_url_must_be_https");
        }
        String newPairId = pairId == null ? "" : pairId.trim();
        String newRendezvous = rendezvousUrl != null
                && PairingLink.isHttpsUrl(rendezvousUrl)
                ? rendezvousUrl.trim() : null;  // https 아닌 포인터는 저장 안 함
        String oldPairId = pairId(c);
        String oldRendezvous = rendezvousUrl(c);
        android.content.SharedPreferences.Editor e = prefs(c).edit()
                .putString(KEY_URL, url.trim())
                .putString(KEY_DEVICE_TOKEN, deviceToken.trim())
                .remove(KEY_LEGACY_CODE);
        if (newPairId.isEmpty()) {
            e.remove(KEY_PAIR_ID).remove(KEY_RENDEZVOUS_SEQ);
        } else {
            e.putString(KEY_PAIR_ID, newPairId);
            boolean rendezvousChanged = newRendezvous == null
                    ? !oldRendezvous.isEmpty()
                    : !newRendezvous.equals(oldRendezvous);
            if (!newPairId.equals(oldPairId) || rendezvousChanged) {
                e.putLong(KEY_RENDEZVOUS_SEQ, 0);
            }
        }
        if (newRendezvous == null) e.remove(KEY_RENDEZVOUS_URL);
        else e.putString(KEY_RENDEZVOUS_URL, newRendezvous);
        String secret = normalizeSecret(rendezvousSecret);
        if (secret == null) e.remove(KEY_RENDEZVOUS_SECRET);
        else e.putString(KEY_RENDEZVOUS_SECRET, secret);
        // 새 페어링 = 새 토큰이므로 회전 기준 시각도 지금으로 맞춘다.
        e.putLong(KEY_LAST_ROTATE_AT, System.currentTimeMillis());
        e.remove(KEY_LAST_ROTATE_ATTEMPT);
        e.apply();
    }

    /** hex 비밀만 정규화해 돌려준다. 형식이 틀리면 null(저장 안 함). */
    private static String normalizeSecret(String secret) {
        if (secret == null) return null;
        String s = secret.trim().toLowerCase(java.util.Locale.ROOT);
        if (s.length() < 32 || s.length() % 2 != 0) return null;
        for (int i = 0; i < s.length(); i++) {
            if (Character.digit(s.charAt(i), 16) < 0) return null;
        }
        return s;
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

    /** 비콘 v3 비밀(hex). 없으면 빈 문자열 — 그때는 v1/v2 마이그레이션 허용. */
    static String rendezvousSecret(Context c) {
        return prefs(c).getString(KEY_RENDEZVOUS_SECRET, "").trim();
    }

    /** hello 응답으로 받은 비콘 v3 비밀 저장. 형식이 틀리면 저장하지 않는다. */
    static void saveRendezvousSecret(Context c, String secret) {
        String normalized = normalizeSecret(secret);
        if (normalized == null) return;
        prefs(c).edit().putString(KEY_RENDEZVOUS_SECRET, normalized).apply();
    }

    /** 이미 페어링된 폰에 랑데부 주소만 나중에 켜줄 때 (재페어링 없이).
     *  주소가 바뀌면 옛 칸의 seq가 새 칸 포인터를 stale로 막지 않게 0으로. */
    static void saveRendezvousUrl(Context c, String rendezvousUrl) {
        if (!PairingLink.isHttpsUrl(rendezvousUrl)) return;
        String next = rendezvousUrl.trim();
        android.content.SharedPreferences.Editor e = prefs(c).edit()
                .putString(KEY_RENDEZVOUS_URL, next);
        if (!next.equals(rendezvousUrl(c))) e.putLong(KEY_RENDEZVOUS_SEQ, 0);
        e.apply();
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

    static long lastRotateAt(Context c) {
        return prefs(c).getLong(KEY_LAST_ROTATE_AT, 0);
    }

    static long lastRotateAttempt(Context c) {
        return prefs(c).getLong(KEY_LAST_ROTATE_ATTEMPT, 0);
    }

    static void markRotateAttempt(Context c) {
        prefs(c).edit().putLong(KEY_LAST_ROTATE_ATTEMPT,
                System.currentTimeMillis()).apply();
    }

    /**
     * 토큰 회전 성공 시 새 device_token + rendezvous_secret 저장.
     * pair_id·릴레이 주소·랑데부 포인터는 그대로다. 비밀이 비어 오면
     * 기존 비밀을 유지한다(회전 응답이 비밀을 안 주는 옛 릴레이 대비).
     */
    static void saveRotation(Context c, String deviceToken,
                             String rendezvousSecret) {
        android.content.SharedPreferences.Editor e = prefs(c).edit()
                .putString(KEY_DEVICE_TOKEN, deviceToken.trim())
                .putLong(KEY_LAST_ROTATE_AT, System.currentTimeMillis())
                .remove(KEY_LAST_ROTATE_ATTEMPT)
                .remove(KEY_LEGACY_CODE);
        String secret = normalizeSecret(rendezvousSecret);
        if (secret != null) e.putString(KEY_RENDEZVOUS_SECRET, secret);
        e.apply();
    }

    /**
     * 연결 폐기: 토큰·랑데부 비밀·페어링 정보를 로컬에서 전부 지운다.
     * 보안 토글·감사 로그·루틴은 남긴다(루틴은 킬 스위치가 따로 끈다).
     */
    static void clearPairing(Context c) {
        prefs(c).edit()
                .remove(KEY_URL)
                .remove(KEY_DEVICE_TOKEN)
                .remove(KEY_LEGACY_CODE)
                .remove(KEY_PAIR_ID)
                .remove(KEY_RENDEZVOUS_URL)
                .remove(KEY_RENDEZVOUS_SEQ)
                .remove(KEY_RENDEZVOUS_SECRET)
                .remove(KEY_LAST_ROTATE_AT)
                .remove(KEY_LAST_ROTATE_ATTEMPT)
                .remove(KEY_EMBEDDED_HASH)
                .putBoolean(KEY_DESIRED_ON, false)
                .apply();
    }

    static String embeddedHash(Context c) {
        return prefs(c).getString(KEY_EMBEDDED_HASH, "").trim();
    }

    static void saveEmbeddedHash(Context c, String hash) {
        if (hash == null || hash.trim().isEmpty()) return;
        prefs(c).edit().putString(KEY_EMBEDDED_HASH, hash.trim()).apply();
    }

    static String lastStatus(Context c) {
        return prefs(c).getString(KEY_LAST_STATUS, "아직 연결 안 함");
    }
}
