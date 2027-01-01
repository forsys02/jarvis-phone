package com.binu.nyangson;

import android.app.Notification;
import android.app.NotificationChannel;
import android.app.NotificationManager;
import android.app.PendingIntent;
import android.app.RemoteInput;
import android.content.ComponentName;
import android.content.Context;
import android.content.Intent;
import android.content.pm.PackageInfo;
import android.content.pm.PackageManager;
import android.net.ConnectivityManager;
import android.net.Network;
import android.net.NetworkCapabilities;
import android.net.Uri;
import android.os.Build;
import android.provider.Settings;

import org.json.JSONArray;
import org.json.JSONObject;

import java.net.Inet4Address;
import java.net.InetAddress;
import java.net.NetworkInterface;
import java.util.Collections;

/**
 * page2 고급 부스터 (필요한 사람만). 기본 온보딩(page1: 접근성+페어링)과 분리한다.
 *
 * A. 무선디버깅+내장 ADB: 개발자 옵션/무선디버깅 화면으로 데려가고, 페어링 코드
 *    입력(알림 RemoteInput/앱 입력칸), mDNS 포트 발견, 페어링/접속, 자기 권한
 *    부여(WRITE_SECURE_SETTINGS), 재부팅 후 무선디버깅 자동 재켜기까지 자동화한다.
 *    사람 게이트: PIN, "이 네트워크에서 허용", 페어링 코드 직접 입력.
 * B. Tailscale: 설치 화면 이동, 앱 열기, VPN 설정 화면, CONNECT/DISCONNECT
 *    인텐트, 상태(설치/버전/VPN 활성/always-on/tailnet IP) 감지.
 *    사람 게이트: 설치 확인, VPN 연결 요청 OK, 로그인(SSO/auth key).
 *
 * 릴레이 경유 부스터 액션은 사용자가 앱에서 "고급 부스터 허용"을 켠 경우에만
 * 실행된다(booster_status 읽기 전용 제외). 구매·결제·삭제·비밀번호 가드는 그대로다.
 */
final class Booster {
    static final String TAILSCALE_PKG = "com.tailscale.ipn";
    static final String ACTION_PAIR_REPLY = "com.binu.nyangson.BOOSTER_PAIR_REPLY";
    static final String KEY_CONSENT = "booster_consent";
    static final String KEY_ADB_PAIRED = "booster_adb_paired";
    static final String KEY_BOOT_RECOVER = "booster_boot_recover";
    static final String KEY_FIXED_5555 = "booster_fixed_5555";
    private static final String CHANNEL = "nyangson_booster";
    static final int PAIR_NOTIFICATION_ID = 4242;

    private Booster() {}

    static boolean consent(Context c) {
        return c != null && Config.prefs(c).getBoolean(KEY_CONSENT, false);
    }

    static void setConsent(Context c, boolean on) {
        Config.prefs(c).edit().putBoolean(KEY_CONSENT, on).apply();
        // 허용을 끄면 예약된 부팅 복구 재시도 알람도 즉시 취소한다.
        // 꺼진 상태에서는 헛스크롤·반복 알람이 돌지 않는다.
        if (!on) BoosterReceiver.cancelBootRecovery(c);
    }

    static boolean adbPaired(Context c) {
        return Config.prefs(c).getBoolean(KEY_ADB_PAIRED, false);
    }

    static void setAdbPaired(Context c, boolean paired) {
        Config.prefs(c).edit().putBoolean(KEY_ADB_PAIRED, paired)
                .putBoolean(KEY_BOOT_RECOVER, paired).apply();
    }

    static boolean fixed5555(Context c) {
        return c != null && Config.prefs(c).getBoolean(KEY_FIXED_5555, false);
    }

    static void setFixed5555(Context c, boolean on) {
        Config.prefs(c).edit().putBoolean(KEY_FIXED_5555, on).apply();
    }

    static void recordFixed5555(Context c, String result) {
        Config.prefs(c).edit()
                .putString("booster_fixed_5555_last_result", result)
                .putLong("booster_fixed_5555_last_at", System.currentTimeMillis())
                .apply();
    }

    static boolean bootRecover(Context c) {
        return consent(c) && Config.prefs(c).getBoolean(KEY_BOOT_RECOVER, false);
    }

    /** 릴레이 부스터 액션 공통 게이트. 상태 조회만 동의 없이 허용한다. */
    static void requireConsent(Context c, String action) {
        if ("booster_status".equals(action)) return;
        if (!consent(c)) {
            throw new SecurityException("feature_disabled: booster_consent_off"
                    + " 냥손 앱 page2에서 \"고급 부스터 허용\"을 먼저 켜주세요");
        }
    }

    // ---- 상태 감지 -----------------------------------------------------

    static JSONObject status(Context ctx) throws Exception {
        JSONObject o = new JSONObject();
        o.put("ok", true);
        o.put("page2", true);
        o.put("consent", consent(ctx));
        o.put("sdk", Build.VERSION.SDK_INT);
        o.put("developer_options", Settings.Global.getInt(
                ctx.getContentResolver(), Settings.Global.DEVELOPMENT_SETTINGS_ENABLED, 0) == 1);
        o.put("adb_enabled", Settings.Global.getInt(
                ctx.getContentResolver(), Settings.Global.ADB_ENABLED, 0) == 1);
        o.put("wireless_debugging_supported", Build.VERSION.SDK_INT >= 30);
        o.put("wireless_debugging_on", Settings.Global.getInt(
                ctx.getContentResolver(), "adb_wifi_enabled", 0) == 1);
        o.put("write_secure_settings_granted", ctx.checkSelfPermission(
                "android.permission.WRITE_SECURE_SETTINGS")
                == PackageManager.PERMISSION_GRANTED);
        o.put("adb_paired", adbPaired(ctx));
        o.put("adb_connected", AdbManager.connectedNow());
        o.put("boot_recover", bootRecover(ctx));
        o.put("fixed_5555", fixed5555(ctx));
        o.put("listening_5555", AdbManager.fixed5555Listening());
        o.put("fixed_5555_last_result", Config.prefs(ctx)
                .getString("booster_fixed_5555_last_result", ""));
        o.put("fixed_5555_last_at", Config.prefs(ctx)
                .getLong("booster_fixed_5555_last_at", 0));
        o.put("pair_stage", Config.prefs(ctx).getString("booster_pair_stage", ""));
        // 무선 디버깅 임의 포트 확정값(mDNS/저장 포트). 포트 스캔 결과와
        // 대조해 어느 포트가 adbd인지 값으로 구분한다.
        o.put("adb_connect_port", Config.prefs(ctx)
                .getInt("booster_connect_port", -1));
        o.put("adb_connect_source", Config.prefs(ctx)
                .getString("booster_connect_source", ""));
        o.put("last_repair_result", Config.prefs(ctx)
                .getString("booster_last_repair_result", ""));
        o.put("last_repair_at", Config.prefs(ctx)
                .getLong("booster_last_repair_at", 0));
        o.put("boot_retry_attempt", Config.prefs(ctx)
                .getInt("booster_boot_retry_attempt", 0));
        o.put("boot_retry_exhausted", Config.prefs(ctx)
                .getBoolean("booster_boot_retry_exhausted", false));
        // 자동 복구가 안 도는 이유를 값으로 명확히 한다.
        o.put("auto_recover_blocked_reason", !consent(ctx) ? "consent_off"
                : !adbPaired(ctx) ? "not_paired"
                : Settings.Global.getInt(ctx.getContentResolver(),
                        "adb_wifi_enabled", 0) != 1
                        ? "wireless_debugging_off" : "");
        // 5555 포트 여는 최후 경로는 냥손 릴레이다(2027-01-02 사용자
        // 지시, 까먹지 말 것). ADB 5555가 죽어도 릴레이 온라인+
        // 접근성 손이 살아 있으면 그걸로 설정 열어 무선 디버깅 켜고
        // 5555를 수동으로 연다. 단 consent 꺼짐이면 릴레이 부스터
        // 액션은 막히고, 자기 앱 consent 토글은 손으로 못 누르며
        // (own_app_tap_blocked), 삼성은 무선 디버깅 행을 접근성
        // 트리에서 숨겨 좌표 탭도 토글이 안 먹을 수 있다
        // (2027-01-02 S23 FE 실측). 그때는 사람이 consent 또는
        // 무선 디버깅 토글을 한 번 켜면 나머지는 릴레이로 된다.
        o.put("manual_5555_last_resort",
                "relay+accessibility_hand: consent_on -> wireless_debug_on"
                + " -> adb_fixed_5555; consent_off면 사람 손 1회 필요");

        JSONObject ts = new JSONObject();
        String version = packageVersion(ctx, TAILSCALE_PKG);
        ts.put("installed", version != null);
        if (version != null) ts.put("version", version);
        ts.put("vpn_active", vpnActive(ctx));
        // Android 12+에서는 always_on_vpn_app을 시스템 앱만 읽을 수 있어
        // 일반 앱에서는 SecurityException이 난다. 상태 조회 전체를 실패시키지
        // 않고, 읽을 수 없음을 명시해 나머지는 정상 반환한다.
        String alwaysOn = null;
        boolean alwaysOnReadable = true;
        try {
            alwaysOn = Settings.Secure.getString(
                    ctx.getContentResolver(), "always_on_vpn_app");
        } catch (SecurityException e) {
            alwaysOnReadable = false;
        }
        ts.put("always_on_readable", alwaysOnReadable);
        ts.put("always_on_vpn_app", alwaysOn == null ? JSONObject.NULL : alwaysOn);
        ts.put("always_on_tailscale", alwaysOnReadable
                ? TAILSCALE_PKG.equals(alwaysOn) : JSONObject.NULL);
        ts.put("tailnet_ips", tailnetIps());
        o.put("tailscale", ts);
        return o;
    }

    private static String packageVersion(Context ctx, String pkg) {
        try {
            PackageInfo info = ctx.getPackageManager().getPackageInfo(pkg, 0);
            return info.versionName;
        } catch (Exception e) {
            return null;
        }
    }

    private static boolean vpnActive(Context ctx) {
        try {
            ConnectivityManager cm = ctx.getSystemService(ConnectivityManager.class);
            for (Network n : cm.getAllNetworks()) {
                NetworkCapabilities caps = cm.getNetworkCapabilities(n);
                if (caps != null && caps.hasTransport(NetworkCapabilities.TRANSPORT_VPN)) {
                    return true;
                }
            }
        } catch (Exception ignored) {}
        return false;
    }

    /** Tailscale CGNAT 대역(100.64.0.0/10) 주소만 보고한다. */
    private static JSONArray tailnetIps() {
        JSONArray arr = new JSONArray();
        try {
            for (NetworkInterface ni : Collections.list(NetworkInterface.getNetworkInterfaces())) {
                if (!ni.isUp()) continue;
                for (InetAddress addr : Collections.list(ni.getInetAddresses())) {
                    if (!(addr instanceof Inet4Address)) continue;
                    byte[] b = addr.getAddress();
                    if ((b[0] & 0xff) == 100 && (b[1] & 0xc0) == 64) {
                        arr.put(addr.getHostAddress());
                    }
                }
            }
        } catch (Exception ignored) {}
        return arr;
    }

    // ---- 화면 이동 (화이트리스트만) -------------------------------------

    static JSONObject openScreen(Context ctx, String screen) throws Exception {
        Intent i;
        switch (screen == null ? "" : screen.trim()) {
            case "device_info":
                i = new Intent(Settings.ACTION_DEVICE_INFO_SETTINGS);
                break;
            case "developer":
            case "wireless_debug":
                if (Settings.Global.getInt(ctx.getContentResolver(),
                        Settings.Global.DEVELOPMENT_SETTINGS_ENABLED, 0) != 1) {
                    // 개발자 옵션이 꺼져 있으면 정보 화면(빌드번호 7연타)으로 보낸다.
                    i = new Intent(Settings.ACTION_DEVICE_INFO_SETTINGS);
                    i.addFlags(Intent.FLAG_ACTIVITY_NEW_TASK);
                    ctx.startActivity(i);
                    JSONObject out = okScreen("device_info");
                    out.put("developer_options_off", true);
                    out.put("guide", "빌드번호를 7번 눌러 개발자 옵션을 켜세요. PIN은 직접 입력하세요.");
                    return out;
                }
                i = new Intent(Settings.ACTION_APPLICATION_DEVELOPMENT_SETTINGS);
                break;
            case "vpn":
                i = new Intent(Settings.ACTION_VPN_SETTINGS);
                break;
            case "tailscale_install":
                i = new Intent(Intent.ACTION_VIEW,
                        Uri.parse("market://details?id=" + TAILSCALE_PKG));
                i.setPackage("com.android.vending");
                try {
                    i.addFlags(Intent.FLAG_ACTIVITY_NEW_TASK);
                    ctx.startActivity(i);
                    return okScreen(screen);
                } catch (Exception e) {
                    i = new Intent(Intent.ACTION_VIEW, Uri.parse(
                            "https://play.google.com/store/apps/details?id=" + TAILSCALE_PKG));
                }
                break;
            case "tailscale_app": {
                Intent launch = ctx.getPackageManager()
                        .getLaunchIntentForPackage(TAILSCALE_PKG);
                if (launch == null) {
                    throw new IllegalStateException("tailscale_not_installed");
                }
                i = launch;
                break;
            }
            case "tailscale_app_info":
                i = new Intent(Settings.ACTION_APPLICATION_DETAILS_SETTINGS,
                        Uri.parse("package:" + TAILSCALE_PKG));
                break;
            default:
                throw new IllegalArgumentException("bad_booster_screen: " + screen);
        }
        i.addFlags(Intent.FLAG_ACTIVITY_NEW_TASK);
        ctx.startActivity(i);
        return okScreen(screen);
    }

    private static JSONObject okScreen(String screen) throws Exception {
        JSONObject o = new JSONObject();
        o.put("ok", true);
        o.put("screen", screen);
        return o;
    }

    // ---- 무선디버깅 켜기/끄기 (되돌리기 포함) ----------------------------

    /**
     * WRITE_SECURE_SETTINGS가 부여돼 있으면 adb_wifi_enabled를 직접 바꾼다.
     * 없으면 개발자 옵션 화면을 열고 사람 게이트로 멈춘다.
     */
    static JSONObject wirelessDebug(Context ctx, boolean on) throws Exception {
        if (Build.VERSION.SDK_INT < 30) {
            throw new IllegalStateException("wireless_debugging_needs_android11");
        }
        boolean granted = ctx.checkSelfPermission(
                "android.permission.WRITE_SECURE_SETTINGS")
                == PackageManager.PERMISSION_GRANTED;
        if (granted) {
            Settings.Global.putInt(ctx.getContentResolver(),
                    "adb_wifi_enabled", on ? 1 : 0);
            long deadline = System.currentTimeMillis() + 5000;
            while (System.currentTimeMillis() < deadline) {
                if ((Settings.Global.getInt(ctx.getContentResolver(),
                        "adb_wifi_enabled", 0) == 1) == on) break;
                Thread.sleep(100);
            }
            JSONObject o = new JSONObject();
            o.put("ok", true);
            o.put("wireless_debugging_on", Settings.Global.getInt(
                    ctx.getContentResolver(), "adb_wifi_enabled", 0) == 1);
            o.put("method", "write_secure_settings");
            return o;
        }
        openScreen(ctx, "developer");
        throw new IllegalStateException("wireless_debug_toggle_needs_user: "
                + "개발자 옵션에서 무선 디버깅을 직접 " + (on ? "켜" : "꺼")
                + "주세요 (페어링 후 권한 부여되면 자동화됩니다)");
    }

    // ---- Tailscale 켜기/끄기 ---------------------------------------------

    /**
     * Tailscale 공개 자동화 인텐트. 최신 버전은 AutomationActivity(액티비티)가
     * 절전 상태에서도 깨우고, 구버전은 IPNReceiver 브로드캐스트를 쓴다.
     * 최초 VPN 동의/로그인은 앱이 직접 띄우며 사람이 눌러야 한다.
     */
    static JSONObject tailscale(Context ctx, boolean on) throws Exception {
        if (packageVersion(ctx, TAILSCALE_PKG) == null) {
            throw new IllegalStateException("tailscale_not_installed");
        }
        String action = on ? "com.tailscale.ipn.CONNECT_VPN"
                : "com.tailscale.ipn.DISCONNECT_VPN";
        String method;
        try {
            Intent activity = new Intent(action);
            activity.setComponent(new ComponentName(
                    TAILSCALE_PKG, "com.tailscale.ipn.AutomationActivity"));
            activity.addFlags(Intent.FLAG_ACTIVITY_NEW_TASK);
            ctx.startActivity(activity);
            method = "automation_activity";
        } catch (Exception e) {
            Intent broadcast = new Intent(action);
            broadcast.setComponent(new ComponentName(
                    TAILSCALE_PKG, "com.tailscale.ipn.IPNReceiver"));
            ctx.sendBroadcast(broadcast);
            method = "broadcast";
        }
        // 상태가 실제로 바뀔 때까지 짧게 확인한다(로그인/동의 대기면 그대로 보고).
        long deadline = System.currentTimeMillis() + 8000;
        while (System.currentTimeMillis() < deadline) {
            if (vpnActive(ctx) == on) break;
            Thread.sleep(200);
        }
        JSONObject o = new JSONObject();
        o.put("ok", true);
        o.put("tailscale_requested", on ? "connect" : "disconnect");
        o.put("method", method);
        o.put("vpn_active", vpnActive(ctx));
        o.put("tailnet_ips", tailnetIps());
        if (vpnActive(ctx) != on) {
            o.put("note", "아직 상태가 안 바뀌었어요. 로그인/VPN 동의 화면이 떠 있으면 직접 눌러주세요.");
        }
        return o;
    }

    // ---- 페어링 코드 알림 입력 (Shizuku 방식) ----------------------------

    /**
     * 무선 디버깅 페어링 다이얼로그를 띄운 채 코드를 넣을 수 있게,
     * 알림 답장(RemoteInput)으로 6자리 코드를 받는다. 코드는 저장하지 않는다.
     */
    static void showPairNotification(Context ctx) {
        NotificationManager nm = ctx.getSystemService(NotificationManager.class);
        if (nm.getNotificationChannel(CHANNEL) == null) {
            nm.createNotificationChannel(new NotificationChannel(
                    CHANNEL, "냥손 고급 부스터", NotificationManager.IMPORTANCE_HIGH));
        }
        RemoteInput remoteInput = new RemoteInput.Builder("pair_code")
                .setLabel("페어링 코드 6자리 (포트 알면 코드 포트)")
                .build();
        Intent reply = new Intent(ACTION_PAIR_REPLY).setPackage(ctx.getPackageName());
        PendingIntent pending = PendingIntent.getBroadcast(ctx, 0, reply,
                PendingIntent.FLAG_UPDATE_CURRENT | PendingIntent.FLAG_MUTABLE);
        Notification.Action action = new Notification.Action.Builder(
                R.drawable.ic_stat_nyangson, "코드 입력", pending)
                .addRemoteInput(remoteInput)
                .build();
        Notification n = new Notification.Builder(ctx, CHANNEL)
                .setContentTitle("냥손 무선디버깅 페어링")
                .setContentText("설정 → 개발자 옵션 → 무선 디버깅 → 페어링 코드로 기기 페어링을 열고, "
                        + "화면에 뜬 6자리 코드를 여기에 답장으로 입력하세요.")
                .setStyle(new Notification.BigTextStyle().bigText(
                        "설정 → 개발자 옵션 → 무선 디버깅 → \"페어링 코드로 기기 페어링\"을 열고, "
                                + "다이얼로그를 닫지 않은 채 이 알림에 6자리 코드를 답장으로 입력하세요. "
                                + "포트는 냥손이 mDNS로 자동 발견합니다. 코드는 저장하지 않아요."))
                .setSmallIcon(R.drawable.ic_stat_nyangson)
                .addAction(action)
                .setAutoCancel(false)
                .build();
        nm.notify(PAIR_NOTIFICATION_ID, n);
    }

    static void cancelPairNotification(Context ctx) {
        NotificationManager nm = ctx.getSystemService(NotificationManager.class);
        nm.cancel(PAIR_NOTIFICATION_ID);
    }

    static void notifyResult(Context ctx, String title, String text) {
        NotificationManager nm = ctx.getSystemService(NotificationManager.class);
        if (nm.getNotificationChannel(CHANNEL) == null) {
            nm.createNotificationChannel(new NotificationChannel(
                    CHANNEL, "냥손 고급 부스터", NotificationManager.IMPORTANCE_DEFAULT));
        }
        Notification n = new Notification.Builder(ctx, CHANNEL)
                .setContentTitle(title)
                .setContentText(text)
                .setSmallIcon(R.drawable.ic_stat_nyangson)
                .setAutoCancel(true)
                .build();
        nm.notify(PAIR_NOTIFICATION_ID + 1, n);
    }
}
