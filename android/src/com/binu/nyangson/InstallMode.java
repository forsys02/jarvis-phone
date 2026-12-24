package com.binu.nyangson;

import android.content.Context;
import android.content.SharedPreferences;

import java.util.HashSet;
import java.util.Set;

/**
 * 설치 모드 허가증. 사용자가 냥손 앱에서 직접 "설치 도움 시작"을 누른 경우에만
 * 10분간 발급된다. 릴레이/Muse가 임의로 켤 수 없다.
 *
 * 완화하는 것은 설치 중 앱을 오갈 때 걸리는 창 가드(target_package)뿐이다.
 * 구매·결제·삭제·송금·비밀번호 위험 가드는 설치 모드에서도 그대로 고정된다.
 * 허용 패키지 밖 화면은 전체 snapshot 없이 패키지만 보고하고 멈춘다.
 */
final class InstallMode {
    static final long DURATION_MS = 10 * 60 * 1000L;
    static final int MAX_SNAPSHOTS = 30;
    static final long MIN_SNAPSHOT_INTERVAL_MS = 1000L;

    private static final String KEY_UNTIL = "install_mode_until";
    private static final String KEY_SNAPSHOTS = "install_mode_snapshots";
    private static final String KEY_LAST_SNAPSHOT = "install_mode_last_snapshot";

    /** 설치 흐름에서 오가는 패키지만 허용. OEM 설정/설치 프로그램 변형 포함. */
    private static final Set<String> ALLOWED_PACKAGES = new HashSet<>();
    static {
        String[] pkgs = {
                "com.binu.nyangson",
                "com.android.settings",
                "com.samsung.android.settings",
                "com.miui.securitycenter",
                "com.miui.packageinstaller",
                "com.android.packageinstaller",
                "com.google.android.packageinstaller",
                "com.samsung.android.packageinstaller",
                "com.android.vending",               // Play 스토어
                "com.google.android.gms",
                "com.android.chrome",
                "com.sec.android.app.sbrowser",      // 삼성 인터넷
                "org.mozilla.firefox",
                "com.microsoft.emmx",                // Edge
                "com.nhn.android.search",            // 네이버
                "com.kakao.talk",
                "com.tailscale.ipn",                // page2 Tailscale 설치/로그인
        };
        for (String p : pkgs) ALLOWED_PACKAGES.add(p);
    }

    /** 설치 모드에서 탭을 허용하는 정확한 라벨. 최종 승인(제한된 설정 허용/설치/지문)은 사용자 직접. */
    private static final Set<String> ALLOWED_TAP_LABELS = new HashSet<>();
    static {
        String[] labels = {"다음", "계속", "완료", "열기", "확인", "닫기"};
        for (String l : labels) ALLOWED_TAP_LABELS.add(l);
    }

    private InstallMode() {}

    static void start(Context c) {
        prefs(c).edit()
                .putLong(KEY_UNTIL, System.currentTimeMillis() + DURATION_MS)
                .putInt(KEY_SNAPSHOTS, 0)
                .putLong(KEY_LAST_SNAPSHOT, 0)
                .apply();
    }

    static void stop(Context c) {
        prefs(c).edit().remove(KEY_UNTIL).remove(KEY_SNAPSHOTS)
                .remove(KEY_LAST_SNAPSHOT).apply();
    }

    static boolean active(Context c) {
        if (c == null) return false;
        long until = prefs(c).getLong(KEY_UNTIL, 0);
        if (until <= System.currentTimeMillis()) {
            if (until != 0) stop(c);  // 만료 = 자동 폐기
            return false;
        }
        return true;
    }

    static long remainingMs(Context c) {
        if (!active(c)) return 0;
        return Math.max(0, prefs(c).getLong(KEY_UNTIL, 0) - System.currentTimeMillis());
    }

    static boolean packageAllowed(String pkg) {
        return pkg != null && ALLOWED_PACKAGES.contains(pkg);
    }

    static boolean tapLabelAllowed(String label) {
        return label != null && ALLOWED_TAP_LABELS.contains(label.trim());
    }

    /** snapshot 1회 사용 기록. 상한/간격 초과면 SecurityException. */
    static void consumeSnapshot(Context c) {
        consumeSnapshot(c, true);
    }

    /**
     * snapshot 1회 사용 기록. 30회 상한은 모든 요약 경로(명시 snapshot,
     * observe, 실패 관찰, 체크포인트)에 공통으로 적용한다. 간격 제한은
     * 명시 snapshot에만 걸어, 액션 직후 observe가 너무 빠르다는 이유로
     * 통째로 버려지는 일은 없게 한다(상한은 그대로 센다).
     */
    static void consumeSnapshot(Context c, boolean enforceInterval) {
        SharedPreferences p = prefs(c);
        long now = System.currentTimeMillis();
        long last = p.getLong(KEY_LAST_SNAPSHOT, 0);
        if (enforceInterval && last != 0
                && now - last < MIN_SNAPSHOT_INTERVAL_MS) {
            throw new SecurityException("install_mode_snapshot_too_fast");
        }
        int used = p.getInt(KEY_SNAPSHOTS, 0);
        if (used >= MAX_SNAPSHOTS) {
            stop(c);
            throw new SecurityException("install_mode_snapshot_limit");
        }
        SharedPreferences.Editor e = p.edit().putInt(KEY_SNAPSHOTS, used + 1);
        // 간격 기준 시각은 명시 snapshot만 갱신한다. observe가 갱신하면
        // 직후 명시 snapshot이 too_fast로 튕겨 정상 동선이 끊긴다.
        if (enforceInterval) e.putLong(KEY_LAST_SNAPSHOT, now);
        e.apply();
    }

    static int snapshotsUsed(Context c) {
        return prefs(c).getInt(KEY_SNAPSHOTS, 0);
    }

    private static SharedPreferences prefs(Context c) {
        return Config.prefs(c);
    }
}
