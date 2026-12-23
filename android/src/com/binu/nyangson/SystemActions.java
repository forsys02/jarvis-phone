package com.binu.nyangson;

import android.app.Notification;
import android.app.NotificationChannel;
import android.app.NotificationManager;
import android.content.Context;
import android.content.Intent;
import android.hardware.camera2.CameraCharacteristics;
import android.hardware.camera2.CameraManager;
import android.media.AudioManager;
import android.net.Uri;
import android.net.wifi.WifiManager;
import android.os.Build;
import android.provider.Settings;

import org.json.JSONObject;

import java.net.URLEncoder;

/**
 * 시스템 액션. Android 10+는 앱이 와이파이/블루투스를 직접 못 꺼서
 * 시스템 패널을 열고 접근성으로 스위치를 눌러 실제 상태를 검증한다.
 */
final class SystemActions {
    private SystemActions() {}

    static JSONObject run(Context ctx, String action, JSONObject step) throws Exception {
        switch (action) {
            case "wifi_on": return wifi(ctx, true);
            case "wifi_off": return wifi(ctx, false);
            case "bluetooth_on": return bluetooth(ctx, true);
            case "bluetooth_off": return bluetooth(ctx, false);
            case "dnd_on": return dnd(ctx, true);
            case "dnd_off": return dnd(ctx, false);
            case "volume_set": return volume(ctx, step.optInt("percent", 40));
            case "brightness_set": return brightness(ctx, step.optInt("percent", 50));
            case "flashlight_on": return flashlight(ctx, true);
            case "flashlight_off": return flashlight(ctx, false);
            case "youtube_play": return youtube(ctx, step);
            case "notify": return notify(ctx, step.optString("text", ""));
            default: throw new IllegalArgumentException("unknown_system_action: " + action);
        }
    }

    private static JSONObject ok(String key, Object value) throws Exception {
        JSONObject o = new JSONObject();
        o.put("ok", true);
        if (key != null) o.put(key, value);
        return o;
    }

    private static JSONObject wifi(Context ctx, boolean on) throws Exception {
        WifiManager wm = (WifiManager) ctx.getApplicationContext()
                .getSystemService(Context.WIFI_SERVICE);
        if (wm.isWifiEnabled() == on) return ok("wifi_on", on).put("already", true);
        if (Build.VERSION.SDK_INT < 29) {
            wm.setWifiEnabled(on);
            Thread.sleep(800);
            if (wm.isWifiEnabled() == on) return ok("wifi_on", on);
            throw new IllegalStateException("wifi_toggle_failed");
        }
        Intent panel = new Intent(Settings.Panel.ACTION_WIFI)
                .addFlags(Intent.FLAG_ACTIVITY_NEW_TASK);
        ctx.startActivity(panel);
        Thread.sleep(1200);
        HandService hand = HandService.instance;
        if (hand == null) throw new IllegalStateException(
                "wifi_panel_opened_accessibility_off");
        // 패널 스위치 라벨은 OEM마다 달라 후보를 순서대로 시도한다.
        String[] labels = {"Wi-Fi", "와이파이", "WLAN"};
        Exception last = null;
        for (String label : labels) {
            try {
                hand.tapText(label, false);
                break;
            } catch (Exception e) {
                last = e;
            }
        }
        Thread.sleep(1200);
        if (wm.isWifiEnabled() == on) {
            hand.global(android.accessibilityservice.AccessibilityService
                    .GLOBAL_ACTION_BACK);
            return ok("wifi_on", on).put("method", "panel+accessibility");
        }
        throw new IllegalStateException("wifi_toggle_verify_failed"
                + (last == null ? "" : ": " + last.getMessage()));
    }

    private static JSONObject bluetooth(Context ctx, boolean on) throws Exception {
        android.bluetooth.BluetoothAdapter adapter =
                android.bluetooth.BluetoothManager.class.cast(
                        ctx.getSystemService(Context.BLUETOOTH_SERVICE)).getAdapter();
        if (adapter == null) throw new IllegalStateException("no_bluetooth");
        if (adapter.isEnabled() == on) return ok("bluetooth_on", on).put("already", true);
        Intent i = new Intent(Settings.ACTION_BLUETOOTH_SETTINGS)
                .addFlags(Intent.FLAG_ACTIVITY_NEW_TASK);
        ctx.startActivity(i);
        Thread.sleep(1200);
        HandService hand = HandService.instance;
        if (hand == null) throw new IllegalStateException(
                "bluetooth_settings_opened_accessibility_off");
        String[] labels = {"블루투스", "Bluetooth", "사용"};
        for (String label : labels) {
            try {
                hand.tapText(label, false);
                break;
            } catch (Exception ignored) {}
        }
        Thread.sleep(1200);
        if (adapter.isEnabled() == on) return ok("bluetooth_on", on);
        throw new IllegalStateException("bluetooth_toggle_verify_failed");
    }

    private static JSONObject dnd(Context ctx, boolean on) throws Exception {
        NotificationManager nm = ctx.getSystemService(NotificationManager.class);
        if (!nm.isNotificationPolicyAccessGranted()) {
            Intent i = new Intent(Settings.ACTION_NOTIFICATION_POLICY_ACCESS_SETTINGS)
                    .addFlags(Intent.FLAG_ACTIVITY_NEW_TASK);
            ctx.startActivity(i);
            throw new IllegalStateException("dnd_permission_needed_settings_opened");
        }
        nm.setInterruptionFilter(on
                ? NotificationManager.INTERRUPTION_FILTER_PRIORITY
                : NotificationManager.INTERRUPTION_FILTER_ALL);
        return ok("dnd_on", on);
    }

    private static JSONObject volume(Context ctx, int percent) throws Exception {
        AudioManager am = ctx.getSystemService(AudioManager.class);
        int max = am.getStreamMaxVolume(AudioManager.STREAM_MUSIC);
        int target = Math.round(max * Math.max(0, Math.min(100, percent)) / 100f);
        am.setStreamVolume(AudioManager.STREAM_MUSIC, target, 0);
        return ok("volume_percent", percent).put("stream_volume", target);
    }

    private static JSONObject brightness(Context ctx, int percent) throws Exception {
        if (!Settings.System.canWrite(ctx)) {
            Intent i = new Intent(Settings.ACTION_MANAGE_WRITE_SETTINGS,
                    Uri.parse("package:" + ctx.getPackageName()))
                    .addFlags(Intent.FLAG_ACTIVITY_NEW_TASK);
            ctx.startActivity(i);
            throw new IllegalStateException("brightness_permission_needed_settings_opened");
        }
        int value = Math.round(255 * Math.max(0, Math.min(100, percent)) / 100f);
        Settings.System.putInt(ctx.getContentResolver(),
                Settings.System.SCREEN_BRIGHTNESS_MODE,
                Settings.System.SCREEN_BRIGHTNESS_MODE_MANUAL);
        Settings.System.putInt(ctx.getContentResolver(),
                Settings.System.SCREEN_BRIGHTNESS, Math.max(1, value));
        return ok("brightness_percent", percent);
    }

    private static JSONObject flashlight(Context ctx, boolean on) throws Exception {
        CameraManager cm = ctx.getSystemService(CameraManager.class);
        for (String id : cm.getCameraIdList()) {
            Boolean flash = cm.getCameraCharacteristics(id)
                    .get(CameraCharacteristics.FLASH_INFO_AVAILABLE);
            if (Boolean.TRUE.equals(flash)) {
                cm.setTorchMode(id, on);
                return ok("flashlight_on", on);
            }
        }
        throw new IllegalStateException("no_flashlight");
    }

    /**
     * youtube_play: url/video_id면 바로 재생, query면 검색 결과에서
     * 검색어가 든 첫 영상을 탭 시도. 실패하면 체크포인트가 판단한다.
     * 예: {"query":"오늘자 뉴스공장"} 아침 9시 뉴스공장 틀기.
     */
    private static JSONObject youtube(Context ctx, JSONObject step) throws Exception {
        String url = step.optString("url", "").trim();
        String videoId = step.optString("video_id", "").trim();
        String query = step.optString("query", "").trim();
        if (!videoId.isEmpty()) url = "https://www.youtube.com/watch?v=" + videoId;
        if (!url.isEmpty()) {
            open(ctx, url);
            return ok("youtube", "watch").put("url", url);
        }
        if (query.isEmpty()) throw new IllegalArgumentException("youtube_needs_query_or_url");
        long startedAt = System.currentTimeMillis();
        open(ctx, "https://www.youtube.com/results?search_query="
                + URLEncoder.encode(query, "UTF-8"));
        HandService hand = HandService.instance;
        if (hand == null) return ok("youtube", "search_opened_accessibility_off")
                .put("query", query)
                .put("elapsed_ms", System.currentTimeMillis() - startedAt);
        // 고정 3초 대기 금지: 결과 카드가 뜨는 즉시 탭한다(120ms 간격 폴링).
        // 느린 폰/네트워크에서도 최대 8초까지는 기다려 성공률을 지킨다.
        long deadline = startedAt + 8_000;
        int attempts = 0;
        Exception last = null;
        while (System.currentTimeMillis() < deadline) {
            attempts++;
            try {
                JSONObject tapped = hand.tapVideoResult(query);
                return ok("youtube", "search_tapped").put("query", query)
                        .put("tapped_text", tapped.optString("tapped_text", ""))
                        .put("attempts", attempts)
                        .put("elapsed_ms", System.currentTimeMillis() - startedAt);
            } catch (Exception e) {
                last = e;
                if (e instanceof SecurityException) throw e;
            }
            Thread.sleep(120);
        }
        throw new IllegalStateException("youtube_first_result_not_found: " + query
                + " (attempts=" + attempts
                + (last == null ? "" : ", last=" + last.getMessage()) + ")");
    }

    private static void open(Context ctx, String url) {
        Intent i = new Intent(Intent.ACTION_VIEW, Uri.parse(url))
                .addFlags(Intent.FLAG_ACTIVITY_NEW_TASK);
        i.setPackage("com.google.android.youtube");
        try {
            ctx.startActivity(i);
        } catch (Exception e) {
            i.setPackage(null);
            ctx.startActivity(i);
        }
    }

    private static JSONObject notify(Context ctx, String text) throws Exception {
        if (text == null || text.trim().isEmpty()) {
            throw new IllegalArgumentException("notify_needs_text");
        }
        NotificationManager nm = ctx.getSystemService(NotificationManager.class);
        String channel = "nyangson_routine";
        if (nm.getNotificationChannel(channel) == null) {
            nm.createNotificationChannel(new NotificationChannel(
                    channel, "냥손 루틴", NotificationManager.IMPORTANCE_DEFAULT));
        }
        Notification n = new Notification.Builder(ctx, channel)
                .setContentTitle("냥손 루틴")
                .setContentText(text)
                .setSmallIcon(android.R.drawable.ic_menu_compass)
                .setAutoCancel(true)
                .build();
        nm.notify((int) (System.currentTimeMillis() % 100000), n);
        return ok("notified", text);
    }
}
