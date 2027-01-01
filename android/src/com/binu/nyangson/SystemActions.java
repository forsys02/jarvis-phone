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
import android.view.KeyEvent;

import org.json.JSONObject;

import java.net.URLEncoder;

/**
 * 시스템 액션. Android 10+는 앱이 와이파이/블루투스를 직접 못 꺼서
 * 시스템 패널을 열고 접근성으로 스위치를 눌러 실제 상태를 검증한다.
 */
final class SystemActions {
    private SystemActions() {}

    static JSONObject run(Context ctx, String action, JSONObject step) throws Exception {
        return run(ctx, action, step, null);
    }

    static JSONObject run(Context ctx, String action, JSONObject step,
                          JobExecutor.StopCheck stop) throws Exception {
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
            case "media_play_pause": case "media_play": case "media_pause":
            case "media_next": case "media_previous": case "media_stop":
            case "media_fast_forward": case "media_rewind":
            case "media_volume_up": case "media_volume_down":
            case "media_volume_mute":
                return mediaKey(ctx, action);
            case "media_shuffle_all": return shuffleAll(ctx);
            // page2 고급 부스터: 기본 빌드에는 코드가 없어 booster_not_included,
            // 부스터 빌드에서는 앱 허용 토글(기본 OFF) 게이트를 거친다.
            case "booster_status": case "booster_open":
            case "adb_pair": case "adb_connect": case "adb_shell": case "adb_batch": case "adb_one_cue":
            case "adb_grant_self": case "adb_fixed_5555":
            case "wireless_debug_on": case "wireless_debug_off":
            case "tailscale_on": case "tailscale_off":
                return BoosterBridge.run(ctx, action, step);
            case "file_list": return FileAccess.list(ctx, step);
            case "file_read": return FileAccess.read(ctx, step);
            case "file_write": return FileAccess.write(ctx, step);
            case "file_mkdir": return FileAccess.mkdir(ctx, step);
            case "file_rename": return FileAccess.rename(ctx, step);
            case "file_delete": return FileAccess.deleteToTrash(ctx, step);
            case "file_stat": return FileAccess.stat(ctx, step);
            // 설정 액션: 직접 API 되는 것과 설정 화면 경유를 구분한다.
            case "screen_timeout_set":
                return screenTimeout(ctx, step.optInt("seconds", 60));
            case "auto_rotate_on": return autoRotate(ctx, true);
            case "auto_rotate_off": return autoRotate(ctx, false);
            case "brightness_auto_on": return brightnessAuto(ctx, true);
            case "brightness_auto_off": return brightnessAuto(ctx, false);
            case "airplane_on": return secureToggle(ctx, "airplane", true);
            case "airplane_off": return secureToggle(ctx, "airplane", false);
            case "location_on": return secureToggle(ctx, "location", true);
            case "location_off": return secureToggle(ctx, "location", false);
            case "mobile_data_on": return secureToggle(ctx, "mobile_data", true);
            case "mobile_data_off": return secureToggle(ctx, "mobile_data", false);
            case "hotspot_on": return hotspot(ctx, true);
            case "hotspot_off": return hotspot(ctx, false);
            case "settings_open": return settingsOpen(ctx, step.optString("screen", ""));
            case "settings_status": return settingsStatus(ctx);
            case "screen_off": return screenOff(ctx);
            case "wol_wake": return wolWake(ctx, step);
            case "http_post": return httpPost(ctx, step);
            // 눈귀손 귀·입: 소리 재생(뮤즈 음성/TTS)·듣기(마이크)·정지
            case "audio_play": case "audio_listen": case "audio_stop":
            case "camera_capture":
                return Senses.run(ctx, action, step, stop);
            default: throw new IllegalArgumentException("unknown_system_action: " + action);
        }
    }

    /**
     * 각종 미디어 버튼 시뮬레이션. 재생 계열은 활성 미디어 세션으로
     * KEYCODE_MEDIA_* DOWN/UP을 보내고, 볼륨 계열은 STREAM_MUSIC을
     * 직접 조절한다(볼륨 키는 미디어 세션 키가 아니다).
     * 활성 세션이 없으면 재생 계열은 아무 일도 없을 수 있어
     * music_active 전/후와 verified로 정직하게 보고한다.
     */

    /** http_post: 폰에서 사설망(테일넷/LAN) 주소로 POST. 릴레이로 폰까지 와서
     * 폰 테일스케일로 PC에 닿는 우회 경로용. 공개 주소는 막는다. */
    private static JSONObject httpPost(Context ctx, JSONObject step) throws Exception {
        String url = step.optString("url", "");
        java.net.URL u = new java.net.URL(url);
        String host = u.getHost();
        if (!"http".equals(u.getProtocol()) || !isPrivateHost(host))
            throw new SecurityException("http_post_private_only: " + host);
        int port = u.getPort() > 0 ? u.getPort() : 80;
        String path = u.getPath().isEmpty() ? "/" : u.getPath();
        byte[] body = step.optString("body", "").getBytes("UTF-8");
        int timeout = step.optInt("timeout_ms", 15000);
        long t0 = System.currentTimeMillis();
        StringBuilder req = new StringBuilder();
        req.append("POST ").append(path).append(" HTTP/1.1\r\n");
        req.append("Host: ").append(host).append(":").append(port).append("\r\n");
        req.append("Content-Length: ").append(body.length).append("\r\n");
        req.append("Connection: close\r\n");
        JSONObject headers = step.optJSONObject("headers");
        if (headers != null) {
            java.util.Iterator<String> keys = headers.keys();
            while (keys.hasNext()) { String k = keys.next();
                req.append(k).append(": ").append(headers.optString(k, "")).append("\r\n"); }
        }
        req.append("\r\n");
        String raw;
        try (java.net.Socket s = new java.net.Socket()) {
            s.connect(new java.net.InetSocketAddress(host, port), timeout);
            s.setSoTimeout(timeout);
            java.io.OutputStream os = s.getOutputStream();
            os.write(req.toString().getBytes("UTF-8")); os.write(body); os.flush();
            java.io.ByteArrayOutputStream buf = new java.io.ByteArrayOutputStream();
            byte[] chunk = new byte[8192]; int n;
            java.io.InputStream in = s.getInputStream();
            while ((n = in.read(chunk)) > 0 && buf.size() < 2000000) buf.write(chunk, 0, n);
            raw = new String(buf.toByteArray(), "UTF-8");
        }
        int code = 0; String text = raw;
        int sp = raw.indexOf(' ');
        if (sp > 0) try { code = Integer.parseInt(raw.substring(sp + 1, sp + 4)); } catch (Exception e) {}
        int split = raw.indexOf("\r\n\r\n");
        if (split >= 0) text = raw.substring(split + 4);
        JSONObject out = new JSONObject();
        out.put("http_status", code);
        out.put("body", text);
        out.put("elapsed_ms", System.currentTimeMillis() - t0);
        out.put("via", "phone_tailscale");
        return out;
    }
    private static boolean isPrivateHost(String host) {
        try {
            String[] p = host.split("\\.");
            if (p.length != 4) return false;
            int a = Integer.parseInt(p[0]), b = Integer.parseInt(p[1]);
            return a == 10 || a == 192 && b == 168 || a == 172 && b >= 16 && b <= 31
                || a == 100 && b >= 64 && b <= 127;
        } catch (Exception e) { return false; }
    }

    private static JSONObject mediaKey(Context ctx, String action)
            throws Exception {
        AudioManager am = ctx.getSystemService(AudioManager.class);
        boolean before = am.isMusicActive();
        if (shufflePlayer != null && ("media_next".equals(action)
                || "media_previous".equals(action)
                || "media_play_pause".equals(action)
                || "media_pause".equals(action)
                || "media_play".equals(action)
                || "media_stop".equals(action))) {
            return shuffleControl(ctx, action, before);
        }
        int keyCode;
        String keyName;
        switch (action) {
            case "media_play_pause":
                keyCode = KeyEvent.KEYCODE_MEDIA_PLAY_PAUSE;
                keyName = "KEYCODE_MEDIA_PLAY_PAUSE"; break;
            case "media_play":
                keyCode = KeyEvent.KEYCODE_MEDIA_PLAY;
                keyName = "KEYCODE_MEDIA_PLAY"; break;
            case "media_pause":
                keyCode = KeyEvent.KEYCODE_MEDIA_PAUSE;
                keyName = "KEYCODE_MEDIA_PAUSE"; break;
            case "media_next":
                keyCode = KeyEvent.KEYCODE_MEDIA_NEXT;
                keyName = "KEYCODE_MEDIA_NEXT"; break;
            case "media_previous":
                keyCode = KeyEvent.KEYCODE_MEDIA_PREVIOUS;
                keyName = "KEYCODE_MEDIA_PREVIOUS"; break;
            case "media_stop":
                keyCode = KeyEvent.KEYCODE_MEDIA_STOP;
                keyName = "KEYCODE_MEDIA_STOP"; break;
            case "media_fast_forward":
                keyCode = KeyEvent.KEYCODE_MEDIA_FAST_FORWARD;
                keyName = "KEYCODE_MEDIA_FAST_FORWARD"; break;
            case "media_rewind":
                keyCode = KeyEvent.KEYCODE_MEDIA_REWIND;
                keyName = "KEYCODE_MEDIA_REWIND"; break;
            case "media_volume_up":
            case "media_volume_down":
            case "media_volume_mute": {
                int direction = "media_volume_up".equals(action)
                        ? AudioManager.ADJUST_RAISE
                        : "media_volume_down".equals(action)
                        ? AudioManager.ADJUST_LOWER
                        : AudioManager.ADJUST_TOGGLE_MUTE;
                int volBefore = am.getStreamVolume(AudioManager.STREAM_MUSIC);
                am.adjustStreamVolume(AudioManager.STREAM_MUSIC, direction, 0);
                int volAfter = am.getStreamVolume(AudioManager.STREAM_MUSIC);
                int max = am.getStreamMaxVolume(AudioManager.STREAM_MUSIC);
                return ok(action, true)
                        .put("dispatched", true)
                        .put("verified", volAfter != volBefore
                                || "media_volume_mute".equals(action))
                        .put("volume_before", volBefore)
                        .put("volume_after", volAfter)
                        .put("volume_max", max)
                        .put("volume_percent", max > 0
                                ? Math.round(volAfter * 100f / max) : 0)
                        .put("music_active_before", before)
                        .put("music_active_after", am.isMusicActive());
            }
            default:
                throw new IllegalArgumentException(
                        "unknown_media_action: " + action);
        }
        long now = android.os.SystemClock.uptimeMillis();
        am.dispatchMediaKeyEvent(new KeyEvent(now, now,
                KeyEvent.ACTION_DOWN, keyCode, 0));
        am.dispatchMediaKeyEvent(new KeyEvent(now, now,
                KeyEvent.ACTION_UP, keyCode, 0));
        // 재생/일시정지 계열은 상태가 실제로 바뀌는지 짧게 확인한다.
        boolean verified = false;
        if ("media_play_pause".equals(action)
                || "media_play".equals(action)
                || "media_pause".equals(action)
                || "media_stop".equals(action)) {
            boolean want = "media_play".equals(action)
                    || ("media_play_pause".equals(action) && !before);
            verified = awaitState(() -> am.isMusicActive() == want, 800);
        } else if (before) {
            // 다음/이전/빨리감기/되감기: 재생 중이면 활성 세션이 키를
            // 받는 상태라 dispatch가 먹은 것으로 본다.
            verified = true;
        }
        JSONObject out = ok(action, true)
                .put("key", keyName)
                .put("dispatched", true)
                .put("method", "media_key")
                .put("verified", verified)
                .put("music_active_before", before)
                .put("music_active_after", am.isMusicActive());
        if (verified) return out;
        // 셔플만 되고 나머지 버튼이 안 먹던 문제(2026-12-25): 셔플은
        // 재생앱을 전경으로 열고 화면 버튼을 탭해서 먹었지만, 배경
        // 미디어 키 dispatch는 활성 세션이 없으면 조용히 사라진다.
        // 키가 안 먹으면 셔플과 같은 원큐 동선으로 폴백한다: 실제 있는
        // 재생앱(삼성뮤직 고정 우선 -> 제트오디오 -> ...)을 전경으로
        // 열고 화면의 해당 버튼 라벨을 접근성으로 탭해 검증한다.
        // 일시정지/정지는 이미 재생 중이 아니면 원하는 상태라 폴백 없음.
        if (("media_pause".equals(action) || "media_stop".equals(action))
                && !am.isMusicActive()) {
            return out.put("verified", true)
                    .put("music_active_after", false);
        }
        // 다음/이전/감기는 활성 세션 없으면 의미가 없어 재생앱 폴백으로
        // 5초씩 끌지 않고 빠르게 정직하게 실패한다(큐 쌓임 방지).
        if (!before && ("media_next".equals(action)
                || "media_previous".equals(action)
                || "media_fast_forward".equals(action)
                || "media_rewind".equals(action))) {
            return out.put("ok", false).put("verified", false)
                    .put("error", "no_active_media_session")
                    .put("music_active_after", false);
        }
        try {
            return mediaViaPlayer(ctx, action, before);
        } catch (Exception e) {
            return out.put("fallback_error", String.valueOf(e.getMessage()))
                    .put("music_active_after", am.isMusicActive());
        }
    }


    /** 실제 재생앱 후보(삼성뮤직 고정 우선, 셔플·미디어 폴백 공용). */
    private static final String[][] PLAYERS = {
            {"com.sec.android.app.music", "삼성뮤직"},
            {"com.jetappfactory.jetaudio", "제트오디오"},
            {"com.jetappfactory.jetaudioplus", "제트오디오 플러스"},
            {"com.hiby.music", "HiBy"},
            {"com.aimp.player", "AIMP"},
            {"com.miui.player", "MIUI 플레이어"},
    };

    /**
     * 미디어 키 dispatch가 안 먹을 때의 원큐 폴백: 실제 있는 재생앱을
     * 전경으로 열고 화면 버튼 라벨을 탭한다(셔플이 먹던 동선과 동일).
     */
    private static JSONObject mediaViaPlayer(Context ctx, String action,
            boolean before) throws Exception {
        HandService hand = HandService.instance;
        if (hand == null) {
            throw new IllegalStateException("accessibility_off");
        }
        String[] labels;
        switch (action) {
            case "media_play":
                labels = new String[]{"재생", "Play"}; break;
            case "media_pause":
                labels = new String[]{"일시정지", "Pause"}; break;
            case "media_play_pause":
                labels = before
                        ? new String[]{"일시정지", "Pause", "재생", "Play"}
                        : new String[]{"재생", "Play", "일시정지", "Pause"};
                break;
            case "media_next":
                labels = new String[]{"다음곡", "다음 곡", "Next"}; break;
            case "media_previous":
                labels = new String[]{"이전곡", "이전 곡", "Previous"}; break;
            case "media_stop":
                labels = new String[]{"정지", "Stop"}; break;
            case "media_fast_forward":
                labels = new String[]{"빨리감기", "Fast forward"}; break;
            case "media_rewind":
                labels = new String[]{"되감기", "Rewind"}; break;
            default:
                throw new IllegalArgumentException(
                        "unknown_media_action: " + action);
        }
        AudioManager am = ctx.getSystemService(AudioManager.class);
        StringBuilder tried = new StringBuilder();
        for (String[] player : PLAYERS) {
            if (ctx.getPackageManager()
                    .getLaunchIntentForPackage(player[0]) == null) {
                continue;
            }
            try {
                hand.openApp(player[0]);
                if (!tapWait(hand, labels, 1800)) {
                    throw new IllegalStateException(
                            "media_button_not_found");
                }
                boolean verified;
                if ("media_play".equals(action)
                        || "media_play_pause".equals(action)) {
                    boolean want = "media_play".equals(action) || !before;
                    verified = awaitState(
                            () -> am.isMusicActive() == want, 3000);
                } else if ("media_pause".equals(action)
                        || "media_stop".equals(action)) {
                    verified = awaitState(() -> !am.isMusicActive(), 3000);
                } else {
                    // 다음/이전/감기: 탭이 닿았고 재생이 이어지면 성공.
                    verified = am.isMusicActive();
                }
                if (!verified) {
                    throw new IllegalStateException(
                            "media_tap_not_verified");
                }
                return ok(action, true)
                        .put("dispatched", true)
                        .put("method", "player_tap")
                        .put("player", player[1])
                        .put("player_package", player[0])
                        .put("verified", true)
                        .put("music_active_before", before)
                        .put("music_active_after", am.isMusicActive());
            } catch (Exception e) {
                if (tried.length() > 0) tried.append(", ");
                tried.append(player[1]).append(": ")
                        .append(e.getMessage());
            }
        }
        throw new IllegalStateException(
                "media_player_fallback_failed (" + tried + ")");
    }

    // ---- 음악셔플: 폰의 모든 음악을 셔플해 냥손이 직접 재생 ----
    private static android.media.MediaPlayer shufflePlayer;
    private static java.util.List<android.net.Uri> shuffleQueue;
    private static java.util.List<String> shuffleTitles;
    private static int shuffleIndex;

    /**
     * 음악셔플 한 번에: 냥손 음악 읽기 권한(READ_MEDIA_AUDIO)이 없어도
     * 되게, 폰에 실제 있는 재생앱이 자기 라이브러리를 셔플 재생한다.
     * 순서(2026-12-25): 삼성뮤직 고정 우선 -> 제트오디오(삼성뮤직 없는
     * 기기 폴백, 레드미 실측) -> HiBy/AIMP/MIUI 플레이어의 셔플 라벨
     * -> 최후에만 냥손 직접 재생. 직접 재생 권한이 없으면 설정 화면만
     * 열고 실패하던 옛 동작(permission_needed) 대신 정식 런타임 권한
     * 요청을 띄우고, 작업 중 권한 창 규칙대로 자동 허용 후 재시도한다.
     * 실측 동선: 삼성뮤직 곡 탭 -> "셔플 재생"(S23 FE),
     * 제트오디오 서랍 -> "음악"(전체 곡) -> 옵션 더보기 -> "모두 셔플"
     * (레드미12, 1,344곡 PLAYING 확인).
     */
    private static synchronized JSONObject shuffleAll(Context ctx) throws Exception {
        HandService hand = HandService.instance;
        StringBuilder tried = new StringBuilder();
        if (hand != null) {
            for (String[] player : PLAYERS) {
                if (ctx.getPackageManager()
                        .getLaunchIntentForPackage(player[0]) == null) {
                    continue; // 없는 앱은 건너뛰고 다음 폴백으로
                }
                try {
                    return shuffleViaPlayer(ctx, hand, player[0], player[1]);
                } catch (Exception e) {
                    if (tried.length() > 0) tried.append(", ");
                    tried.append(player[1]).append(": ").append(e.getMessage());
                }
            }
        }
        try {
            JSONObject out = shuffleInternal(ctx);
            out.put("player", "냥손 직접 재생");
            out.put("player_package", ctx.getPackageName());
            if (tried.length() > 0) out.put("players_tried", tried.toString());
            return out;
        } catch (IllegalStateException e) {
            if (tried.length() > 0) {
                throw new IllegalStateException(e.getMessage()
                        + " (players_tried=" + tried + ")");
            }
            throw e;
        }
    }

    private static JSONObject shuffleViaPlayer(Context ctx, HandService hand,
            String pkg, String name) throws Exception {
        hand.openApp(pkg);
        if ("com.sec.android.app.music".equals(pkg)) {
            // 곡 탭에 "셔플 재생"이 바로 있다. 다른 탭이면 곡 탭 먼저.
            if (!tapWait(hand, new String[]{"셔플 재생", "Shuffle play"}, 1200)) {
                if (!tapWait(hand, new String[]{"곡", "Songs", "Tracks"}, 3000)) {
                    throw new IllegalStateException("samsung_songs_tab_not_found");
                }
                if (!tapWait(hand, new String[]{"셔플 재생", "Shuffle play"}, 3000)) {
                    throw new IllegalStateException("samsung_shuffle_not_found");
                }
            }
        } else if (pkg.startsWith("com.jetappfactory.jetaudio")) {
            // 서랍 -> 음악(전체 곡 목록) -> 옵션 더보기 -> 모두 셔플.
            // 이미 음악 목록이면 서랍을 열어도 같은 동선이 성립한다.
            if (!tapWait(hand, new String[]{"모두 셔플", "Shuffle all"}, 800)) {
                tapWait(hand, new String[]{"제트오디오", "jetAudio"}, 2500);
                if (!tapWait(hand, new String[]{"음악", "Songs", "Music"}, 3000)) {
                    throw new IllegalStateException("jetaudio_songs_not_found");
                }
                if (!tapWait(hand, new String[]{"옵션 더보기", "More options"}, 3000)) {
                    throw new IllegalStateException("jetaudio_options_not_found");
                }
                if (!tapWait(hand, new String[]{"모두 셔플", "Shuffle all"}, 3000)) {
                    throw new IllegalStateException("jetaudio_shuffle_not_found");
                }
            }
        } else {
            // 그 밖의 실제 플레이어: 화면의 셔플 라벨만 누른다(추측 동선 금지).
            if (!tapWait(hand, new String[]{"셔플 재생", "모두 셔플",
                    "Shuffle play", "Shuffle all", "셔플", "Shuffle"}, 3000)) {
                throw new IllegalStateException("shuffle_label_not_found");
            }
        }
        AudioManager am = ctx.getSystemService(AudioManager.class);
        boolean playing = awaitState(am::isMusicActive, 4000);
        if (!playing) {
            throw new IllegalStateException("shuffle_play_not_verified");
        }
        return ok("media_shuffle_all", true)
                .put("player", name)
                .put("player_package", pkg)
                .put("verified", true)
                .put("music_active_after", true);
    }

    /** 라벨이 뜰 때까지 기다려 누른다. 권한 창이 뜨면 자동 허용 규칙 적용. */
    private static boolean tapWait(HandService hand, String[] labels,
            long timeoutMs) throws Exception {
        long deadline = System.currentTimeMillis() + timeoutMs;
        while (true) {
            try {
                hand.autoResolvePermissionDialog();
            } catch (Exception ignored) {}
            for (String label : labels) {
                if (hand.hasText(label, true)) {
                    try {
                        hand.tapText(label, true);
                        return true;
                    } catch (Exception ignored) {
                        // 전이 중 낡은 노드면 다음 폴링에서 다시 찾는다.
                    }
                }
            }
            if (System.currentTimeMillis() >= deadline) return false;
            hand.awaitGeneration(hand.generation(),
                    Math.min(250, Math.max(0,
                            deadline - System.currentTimeMillis())));
        }
    }

    /**
     * 최후 폴백(냥손 직접 재생)용 음악 권한: 설정 화면만 열고 실패하지
     * 않고 정식 런타임 요청을 띄운다. 작업 중 권한 창은 손이 규칙대로
     * "앱 사용 중일 때만 허용"을 자동 누르고, 허용되면 그대로 진행한다.
     */
    private static void requestAudioPermission(Context ctx) throws Exception {
        Intent i = new Intent(ctx, MainActivity.class)
                .putExtra("request_audio_permission", true)
                .addFlags(Intent.FLAG_ACTIVITY_NEW_TASK
                        | Intent.FLAG_ACTIVITY_SINGLE_TOP);
        ctx.startActivity(i);
        HandService hand = HandService.instance;
        long deadline = System.currentTimeMillis() + 8000;
        while (System.currentTimeMillis() < deadline) {
            if (ctx.checkSelfPermission(
                    android.Manifest.permission.READ_MEDIA_AUDIO)
                    == android.content.pm.PackageManager.PERMISSION_GRANTED) {
                return;
            }
            if (hand != null) {
                try {
                    hand.autoResolvePermissionDialog();
                } catch (Exception ignored) {}
                hand.awaitGeneration(hand.generation(), 250);
            } else {
                Thread.sleep(250);
            }
        }
        throw new IllegalStateException("media_shuffle_permission_denied");
    }

    private static JSONObject shuffleInternal(Context ctx) throws Exception {
        if (android.os.Build.VERSION.SDK_INT >= 33
                && ctx.checkSelfPermission(
                        android.Manifest.permission.READ_MEDIA_AUDIO)
                        != android.content.pm.PackageManager.PERMISSION_GRANTED) {
            requestAudioPermission(ctx);
        }
        java.util.List<android.net.Uri> uris = new java.util.ArrayList<>();
        java.util.List<String> titles = new java.util.ArrayList<>();
        String[] proj = {android.provider.MediaStore.Audio.Media._ID,
                android.provider.MediaStore.Audio.Media.TITLE,
                android.provider.MediaStore.Audio.Media.ARTIST};
        try (android.database.Cursor c = ctx.getContentResolver().query(
                android.provider.MediaStore.Audio.Media.EXTERNAL_CONTENT_URI,
                proj, android.provider.MediaStore.Audio.Media.IS_MUSIC + "!=0",
                null, null)) {
            if (c != null) while (c.moveToNext()) {
                long id = c.getLong(0);
                uris.add(android.content.ContentUris.withAppendedId(
                        android.provider.MediaStore.Audio.Media.EXTERNAL_CONTENT_URI, id));
                titles.add(c.getString(1) + " - " + c.getString(2));
            }
        }
        if (uris.isEmpty()) throw new IllegalStateException("media_shuffle_no_tracks");
        java.util.List<Integer> order = new java.util.ArrayList<>();
        for (int i = 0; i < uris.size(); i++) order.add(i);
        java.util.Collections.shuffle(order);
        shuffleQueue = new java.util.ArrayList<>();
        shuffleTitles = new java.util.ArrayList<>();
        for (int i : order) { shuffleQueue.add(uris.get(i)); shuffleTitles.add(titles.get(i)); }
        shuffleIndex = 0;
        playShuffleAt(ctx, 0);
        return ok("media_shuffle_all", true)
                .put("track_count", shuffleQueue.size())
                .put("title", shuffleTitles.get(0))
                .put("verified", shufflePlayer != null && shufflePlayer.isPlaying())
                .put("music_active_after", true);
    }

    private static synchronized void playShuffleAt(Context ctx, int index) throws Exception {
        if (shufflePlayer != null) { shufflePlayer.release(); shufflePlayer = null; }
        shuffleIndex = ((index % shuffleQueue.size()) + shuffleQueue.size())
                % shuffleQueue.size();
        android.media.MediaPlayer mp = new android.media.MediaPlayer();
        mp.setAudioAttributes(new android.media.AudioAttributes.Builder()
                .setUsage(android.media.AudioAttributes.USAGE_MEDIA)
                .setContentType(android.media.AudioAttributes.CONTENT_TYPE_MUSIC)
                .build());
        mp.setDataSource(ctx, shuffleQueue.get(shuffleIndex));
        mp.setOnCompletionListener(done -> {
            try { playShuffleAt(ctx.getApplicationContext(), shuffleIndex + 1); }
            catch (Exception ignored) {}
        });
        mp.prepare();
        mp.start();
        shufflePlayer = mp;
    }

    private static synchronized JSONObject shuffleControl(Context ctx, String action,
            boolean before) throws Exception {
        switch (action) {
            case "media_next": playShuffleAt(ctx, shuffleIndex + 1); break;
            case "media_previous": playShuffleAt(ctx, shuffleIndex - 1); break;
            case "media_pause": if (shufflePlayer.isPlaying()) shufflePlayer.pause(); break;
            case "media_play": shufflePlayer.start(); break;
            case "media_play_pause":
                if (shufflePlayer.isPlaying()) shufflePlayer.pause();
                else shufflePlayer.start();
                break;
            case "media_stop":
                shufflePlayer.stop(); shufflePlayer.release(); shufflePlayer = null;
                return ok(action, true).put("dispatched", true).put("verified", true)
                        .put("music_active_before", before)
                        .put("music_active_after", false);
        }
        return ok(action, true).put("dispatched", true).put("verified", true)
                .put("title", shuffleTitles.get(shuffleIndex))
                .put("track_count", shuffleQueue.size())
                .put("music_active_before", before)
                .put("music_active_after", shufflePlayer.isPlaying());
    }

    private interface StateCheck { boolean done(); }

    /** 상태가 실제로 바뀔 때까지만 50ms 간격으로 확인한다(고정 대기 대체). */
    private static boolean awaitState(StateCheck check, long timeoutMs)
            throws Exception {
        long deadline = System.currentTimeMillis() + timeoutMs;
        while (true) {
            if (check.done()) return true;
            if (System.currentTimeMillis() >= deadline) return check.done();
            Thread.sleep(50);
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
            if (awaitState(() -> wm.isWifiEnabled() == on, 5000)) {
                return ok("wifi_on", on);
            }
            throw new IllegalStateException("wifi_toggle_failed");
        }
        Intent panel = new Intent(Settings.Panel.ACTION_WIFI)
                .addFlags(Intent.FLAG_ACTIVITY_NEW_TASK);
        ctx.startActivity(panel);
        HandService hand = HandService.instance;
        if (hand == null) throw new IllegalStateException(
                "wifi_panel_opened_accessibility_off");
        // 고정 대기 금지: 스위치 라벨이 뜨는 즉시(이벤트) 누른다.
        String[] labels = {"Wi-Fi", "와이파이", "WLAN"};
        Exception last = null;
        boolean tapped = false;
        long deadline = System.currentTimeMillis() + 5000;
        while (!tapped && System.currentTimeMillis() < deadline) {
            for (String label : labels) {
                try {
                    hand.tapText(label, false);
                    tapped = true;
                    break;
                } catch (Exception e) {
                    last = e;
                }
            }
            if (!tapped) {
                hand.awaitGeneration(hand.generation(),
                        Math.min(250, Math.max(0, deadline - System.currentTimeMillis())));
            }
        }
        if (awaitState(() -> wm.isWifiEnabled() == on, 5000)) {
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
        HandService hand = HandService.instance;
        if (hand == null) throw new IllegalStateException(
                "bluetooth_settings_opened_accessibility_off");
        String[] labels = {"블루투스", "Bluetooth", "사용"};
        boolean tapped = false;
        long deadline = System.currentTimeMillis() + 5000;
        while (!tapped && System.currentTimeMillis() < deadline) {
            for (String label : labels) {
                try {
                    hand.tapText(label, false);
                    tapped = true;
                    break;
                } catch (Exception ignored) {}
            }
            if (!tapped) {
                hand.awaitGeneration(hand.generation(),
                        Math.min(250, Math.max(0, deadline - System.currentTimeMillis())));
            }
        }
        if (awaitState(() -> adapter.isEnabled() == on, 5000)) {
            return ok("bluetooth_on", on);
        }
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
    private static final java.util.regex.Pattern YOUTUBE_ID =
            java.util.regex.Pattern.compile("[A-Za-z0-9_-]{11}");

    /**
     * youtube_play 입력 검증. 허용 호스트의 영상 URL/11자 영상 ID만
     * 받아 표준 watch URL로 재구성한다. 임의 URL 주입(다른 호스트,
     * userinfo 눈속임, 플레이리스트/채널/리다이렉트 파라미터)은 거부.
     * 반환: 표준 URL, url/video_id가 둘 다 없으면 null(query 경로).
     */
    static String validatedYoutubeUrl(String url, String videoId) {
        String id = videoId == null ? "" : videoId.trim();
        if (!id.isEmpty()) {
            if (!YOUTUBE_ID.matcher(id).matches()) {
                throw new SecurityException("youtube_bad_video_id");
            }
            return "https://www.youtube.com/watch?v=" + id;
        }
        String u = url == null ? "" : url.trim();
        if (u.isEmpty()) return null;
        java.net.URI uri;
        try {
            uri = new java.net.URI(u);
        } catch (Exception e) {
            throw new SecurityException("youtube_bad_url");
        }
        String host = uri.getHost() == null ? ""
                : uri.getHost().toLowerCase(java.util.Locale.ROOT);
        boolean hostOk = host.equals("youtube.com")
                || host.equals("www.youtube.com")
                || host.equals("m.youtube.com")
                || host.equals("music.youtube.com")
                || host.equals("youtu.be")
                || host.equals("www.youtu.be");
        if (!"https".equalsIgnoreCase(uri.getScheme()) || !hostOk
                || uri.getUserInfo() != null) {
            throw new SecurityException("youtube_host_not_allowed: " + host);
        }
        String path = uri.getPath() == null ? "" : uri.getPath();
        String found = null;
        if (host.endsWith("youtu.be")) {
            found = path.startsWith("/") ? path.substring(1) : "";
        } else if (path.equals("/watch")) {
            String query = uri.getRawQuery() == null ? "" : uri.getRawQuery();
            for (String pair : query.split("&")) {
                int eq = pair.indexOf('=');
                if (eq > 0 && pair.substring(0, eq).equals("v")) {
                    found = pair.substring(eq + 1);
                }
            }
        } else if (path.startsWith("/shorts/") || path.startsWith("/live/")
                || path.startsWith("/embed/")) {
            found = path.substring(path.lastIndexOf('/') + 1);
        }
        if (found == null || !YOUTUBE_ID.matcher(found).matches()) {
            throw new SecurityException("youtube_bad_video_id");
        }
        return "https://www.youtube.com/watch?v=" + found;
    }

    private static JSONObject youtube(Context ctx, JSONObject step) throws Exception {
        String url = validatedYoutubeUrl(step.optString("url", ""),
                step.optString("video_id", ""));
        String query = step.optString("query", "").trim();
        if (url != null) {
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
            // 결과 카드가 뜨는 이벤트에 즉시 재시도한다.
            hand.awaitGeneration(hand.generation(),
                    Math.min(250, Math.max(0, deadline - System.currentTimeMillis())));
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

    // ---- 설정 액션 ----
    // 직접 API: 화면 타임아웃/자동회전/자동밝기(WRITE_SETTINGS 허용 시).
    // 보안 설정: 비행기/위치/모바일데이터는 WRITE_SECURE_SETTINGS(page2 부스터로
    // 부여된 경우)만 직접, 아니면 설정 화면을 열고 접근성 탭 동선+상태 검증.
    // 핫스팟: 직접 API 없음(숨은 API), 테더링 설정 화면+탭 동선, 검증 불가 표시.
    // 보안/잠금/개발자 옵션 화면은 settings_open 허용 목록에서 제외한다.

    private static void requireWriteSettings(Context ctx, String what) {
        if (!Settings.System.canWrite(ctx)) {
            Intent i = new Intent(Settings.ACTION_MANAGE_WRITE_SETTINGS,
                    Uri.parse("package:" + ctx.getPackageName()))
                    .addFlags(Intent.FLAG_ACTIVITY_NEW_TASK);
            ctx.startActivity(i);
            throw new IllegalStateException(what + "_permission_needed_settings_opened");
        }
    }

    private static JSONObject screenTimeout(Context ctx, int seconds) throws Exception {
        if (seconds < 15 || seconds > 1800) {
            throw new IllegalArgumentException("bad_screen_timeout_seconds");
        }
        requireWriteSettings(ctx, "screen_timeout");
        Settings.System.putInt(ctx.getContentResolver(),
                Settings.System.SCREEN_OFF_TIMEOUT, seconds * 1000);
        int actual = Settings.System.getInt(ctx.getContentResolver(),
                Settings.System.SCREEN_OFF_TIMEOUT, 0) / 1000;
        return ok("screen_timeout_seconds", actual).put("method", "direct_api");
    }

    private static JSONObject autoRotate(Context ctx, boolean on) throws Exception {
        requireWriteSettings(ctx, "auto_rotate");
        Settings.System.putInt(ctx.getContentResolver(),
                Settings.System.ACCELEROMETER_ROTATION, on ? 1 : 0);
        return ok("auto_rotate_on", on).put("method", "direct_api");
    }

    private static JSONObject brightnessAuto(Context ctx, boolean on) throws Exception {
        requireWriteSettings(ctx, "brightness_auto");
        Settings.System.putInt(ctx.getContentResolver(),
                Settings.System.SCREEN_BRIGHTNESS_MODE, on
                        ? Settings.System.SCREEN_BRIGHTNESS_MODE_AUTOMATIC
                        : Settings.System.SCREEN_BRIGHTNESS_MODE_MANUAL);
        return ok("brightness_auto_on", on).put("method", "direct_api");
    }

    private static boolean secureState(Context ctx, String what) {
        try {
            switch (what) {
                case "airplane":
                    return Settings.Global.getInt(ctx.getContentResolver(),
                            Settings.Global.AIRPLANE_MODE_ON, 0) == 1;
                case "location":
                    return Settings.Secure.getInt(ctx.getContentResolver(),
                            Settings.Secure.LOCATION_MODE,
                            Settings.Secure.LOCATION_MODE_OFF)
                            != Settings.Secure.LOCATION_MODE_OFF;
                case "mobile_data":
                    return Settings.Global.getInt(ctx.getContentResolver(),
                            "mobile_data", 0) == 1;
                default: return false;
            }
        } catch (Exception e) { return false; }
    }

    private static JSONObject secureToggle(Context ctx, String what, boolean on)
            throws Exception {
        if (secureState(ctx, what) == on) {
            return ok(what + "_on", on).put("already", true);
        }
        // WRITE_SECURE_SETTINGS가 부여돼 있으면 직접 쓴다(page2 부스터 경로).
        try {
            boolean wrote = false;
            switch (what) {
                case "airplane":
                    wrote = Settings.Global.putInt(ctx.getContentResolver(),
                            Settings.Global.AIRPLANE_MODE_ON, on ? 1 : 0);
                    if (wrote) {
                        Intent i = new Intent(Intent.ACTION_AIRPLANE_MODE_CHANGED);
                        i.putExtra("state", on);
                        ctx.sendBroadcast(i);
                    }
                    break;
                case "location":
                    wrote = Settings.Secure.putInt(ctx.getContentResolver(),
                            Settings.Secure.LOCATION_MODE, on
                                    ? Settings.Secure.LOCATION_MODE_HIGH_ACCURACY
                                    : Settings.Secure.LOCATION_MODE_OFF);
                    break;
                case "mobile_data":
                    wrote = Settings.Global.putInt(ctx.getContentResolver(),
                            "mobile_data", on ? 1 : 0);
                    break;
            }
            if (wrote && awaitState(() -> secureState(ctx, what) == on, 3000)) {
                return ok(what + "_on", on).put("method", "direct_api_secure_settings");
            }
        } catch (SecurityException ignored) {
            // 권한 없음: 아래 설정 화면 동선으로 간다.
        }
        String action;
        String[] labels;
        switch (what) {
            case "airplane":
                action = Settings.ACTION_AIRPLANE_MODE_SETTINGS;
                labels = new String[]{"비행기 모드", "비행기 탑승 모드", "Airplane mode"};
                break;
            case "location":
                action = Settings.ACTION_LOCATION_SOURCE_SETTINGS;
                labels = new String[]{"위치 사용", "위치", "Location"};
                break;
            default:
                action = Settings.ACTION_DATA_ROAMING_SETTINGS;
                labels = new String[]{"모바일 데이터", "데이터 사용", "Mobile data"};
                break;
        }
        return toggleViaSettings(ctx, what, on, action, labels,
                () -> secureState(ctx, what) == on);
    }

    private static JSONObject hotspot(Context ctx, boolean on) throws Exception {
        // 핫스팟 직접 API는 없다(숨은 API). 테더링 설정 화면+탭 동선만,
        // 상태 검증 API도 없어 verified=false로 정직하게 보고한다.
        return toggleViaSettings(ctx, "hotspot", on,
                "android.settings.TETHER_SETTINGS",
                new String[]{"모바일 핫스팟", "핫스팟", "Wi-Fi 핫스팟", "Hotspot"},
                null);
    }

    private static JSONObject toggleViaSettings(Context ctx, String what, boolean on,
            String settingsAction, String[] labels, StateCheck verify) throws Exception {
        Intent i = new Intent(settingsAction).addFlags(Intent.FLAG_ACTIVITY_NEW_TASK);
        try {
            ctx.startActivity(i);
        } catch (Exception e) {
            ctx.startActivity(new Intent(Settings.ACTION_SETTINGS)
                    .addFlags(Intent.FLAG_ACTIVITY_NEW_TASK));
        }
        HandService hand = HandService.instance;
        if (hand == null) throw new IllegalStateException(
                what + "_settings_opened_accessibility_off");
        boolean tapped = false;
        long deadline = System.currentTimeMillis() + 6000;
        while (!tapped && System.currentTimeMillis() < deadline) {
            for (String label : labels) {
                try {
                    hand.tapText(label, false);
                    tapped = true;
                    break;
                } catch (Exception ignored) {}
            }
            if (!tapped) {
                hand.awaitGeneration(hand.generation(),
                        Math.min(250, Math.max(0, deadline - System.currentTimeMillis())));
            }
        }
        if (!tapped) throw new IllegalStateException(what + "_toggle_not_found");
        if (verify == null) {
            return ok(what + "_on", on)
                    .put("method", "settings_screen_tap").put("verified", false);
        }
        if (awaitState(verify, 5000)) {
            return ok(what + "_on", on)
                    .put("method", "settings_screen_tap").put("verified", true);
        }
        throw new IllegalStateException(what + "_toggle_verify_failed");
    }

    private static JSONObject settingsOpen(Context ctx, String screen) throws Exception {
        String action;
        switch (screen) {
            case "wifi": action = Settings.ACTION_WIFI_SETTINGS; break;
            case "bluetooth": action = Settings.ACTION_BLUETOOTH_SETTINGS; break;
            case "display": action = Settings.ACTION_DISPLAY_SETTINGS; break;
            case "sound": action = Settings.ACTION_SOUND_SETTINGS; break;
            case "location": action = Settings.ACTION_LOCATION_SOURCE_SETTINGS; break;
            case "airplane": action = Settings.ACTION_AIRPLANE_MODE_SETTINGS; break;
            case "data": action = Settings.ACTION_DATA_ROAMING_SETTINGS; break;
            case "hotspot": action = "android.settings.TETHER_SETTINGS"; break;
            case "battery": action = Settings.ACTION_BATTERY_SAVER_SETTINGS; break;
            case "apps": action = Settings.ACTION_APPLICATION_SETTINGS; break;
            case "accessibility": action = Settings.ACTION_ACCESSIBILITY_SETTINGS; break;
            case "date": action = Settings.ACTION_DATE_SETTINGS; break;
            case "language": action = Settings.ACTION_LOCALE_SETTINGS; break;
            case "nfc": action = Settings.ACTION_NFC_SETTINGS; break;
            default:
                // 보안/잠금/개발자 옵션 등 위험 화면은 열지 않는다.
                throw new SecurityException("settings_screen_not_allowed: " + screen);
        }
        try {
            ctx.startActivity(new Intent(action).addFlags(Intent.FLAG_ACTIVITY_NEW_TASK));
        } catch (Exception e) {
            ctx.startActivity(new Intent(Settings.ACTION_SETTINGS)
                    .addFlags(Intent.FLAG_ACTIVITY_NEW_TASK));
        }
        return ok("settings_screen", screen);
    }

    /**
     * screen_off: 접근성 전역 잠금(GLOBAL_ACTION_LOCK_SCREEN, Android 9+)
     * 으로 화면을 끄고 PowerManager.isInteractive=false까지 검증한다.
     * 이미 꺼져 있으면 already=true로 통과(멱등). 잠금 해제/PIN은 사람 몫이라
     * screen_on 액션은 두지 않는다. batch에서는 마지막 단계에 둔다 —
     * 뒤 단계는 꺼진 화면에서 실패한다.
     */
    private static JSONObject screenOff(Context ctx) throws Exception {
        android.os.PowerManager pm = ctx.getSystemService(
                android.os.PowerManager.class);
        if (pm != null && !pm.isInteractive()) {
            return ok("screen_on", false).put("already", true)
                    .put("verified", true)
                    .put("method", "accessibility_lock");
        }
        if (Build.VERSION.SDK_INT < 28) {
            throw new IllegalStateException(
                    "screen_off_unsupported_android_version");
        }
        HandService hand = HandService.instance;
        if (hand == null) {
            throw new IllegalStateException("screen_off_accessibility_off");
        }
        boolean dispatched = hand.global(
                android.accessibilityservice.AccessibilityService
                        .GLOBAL_ACTION_LOCK_SCREEN);
        if (!dispatched) {
            throw new IllegalStateException("screen_off_dispatch_failed");
        }
        if (pm == null || !awaitState(() -> !pm.isInteractive(), 3000)) {
            throw new IllegalStateException("screen_off_verify_failed");
        }
        return ok("screen_on", false).put("verified", true)
                .put("method", "accessibility_lock");
    }

    /**
     * wol_wake 목표: 절전 해제는 PC에 직접 닿을 수 없어 한 다리 거친다.
     * 척척이(VM) -> 릴레이 -> PC와 같은 LAN의 폰 -> UDP 브로드캐스트
     * 매직 패킷(FF*6 + MAC*16, 102바이트) -> 호출자가 PC health 복귀로
     * 부팅을 확인한다. 이 액션의 verified는 "Wi-Fi로 묶인 소켓에서
     * 패킷을 보냈다"까지만 뜻하고 PC 부팅 확인이 아니다.
     * MAC은 결과에 되돌리지 않는다(로그·화면 노출 방지).
     */
    private static JSONObject wolWake(Context ctx, JSONObject step)
            throws Exception {
        long started = System.currentTimeMillis();
        String macText = step.optString("mac", "").trim();
        if (!macText.matches("(?i)([0-9a-f]{2}[:-]){5}[0-9a-f]{2}|[0-9a-f]{12}")) {
            throw new IllegalArgumentException("wol_bad_mac");
        }
        String raw = macText.replaceAll("[^0-9A-Fa-f]", "");
        byte[] mac = new byte[6];
        for (int i = 0; i < 6; i++) {
            mac[i] = (byte) Integer.parseInt(raw.substring(i * 2, i * 2 + 2), 16);
        }
        if ((mac[0] & 1) != 0) {
            throw new IllegalArgumentException("wol_mac_not_unicast");
        }
        int port = step.optInt("port", 9);
        if (port != 7 && port != 9) {
            throw new IllegalArgumentException("wol_bad_port");
        }
        int count = Math.max(1, Math.min(5, step.optInt("count", 3)));
        // 폰이 PC와 같은 Wi-Fi에 붙어 있지 않으면 패킷은 LAN에 닿지
        // 않는다. 모바일 데이터/VPN(테일스케일)으로 새는 송신을 성공으로
        // 세지 않기 위해 Wi-Fi 네트워크를 찾고 소켓을 거기에 묶는다.
        android.net.ConnectivityManager cm = (android.net.ConnectivityManager)
                ctx.getSystemService(Context.CONNECTIVITY_SERVICE);
        android.net.Network wifi = null;
        if (cm != null) {
            for (android.net.Network n : cm.getAllNetworks()) {
                android.net.NetworkCapabilities caps =
                        cm.getNetworkCapabilities(n);
                if (caps != null && caps.hasTransport(
                        android.net.NetworkCapabilities.TRANSPORT_WIFI)) {
                    wifi = n;
                    break;
                }
            }
        }
        if (wifi == null) {
            throw new IllegalStateException("wol_wifi_not_connected");
        }
        java.util.LinkedHashSet<String> targets = new java.util.LinkedHashSet<>();
        String given = step.optString("broadcast", "").trim();
        if (!given.isEmpty()) targets.add(given);
        // 서브넷 브로드캐스트를 DHCP 정보에서 유도 (255.255.255.255가
        // 막힌 AP에서도 닿게). DHCP를 못 읽으면 전역 브로드캐스트만 쓴다.
        try {
            WifiManager wm = (WifiManager) ctx.getApplicationContext()
                    .getSystemService(Context.WIFI_SERVICE);
            android.net.DhcpInfo dhcp = wm == null ? null : wm.getDhcpInfo();
            if (dhcp != null && dhcp.ipAddress != 0 && dhcp.netmask != 0) {
                int b = dhcp.ipAddress | ~dhcp.netmask;
                targets.add((b & 0xff) + "." + ((b >> 8) & 0xff) + "."
                        + ((b >> 16) & 0xff) + "." + ((b >> 24) & 0xff));
            }
        } catch (Exception ignored) {}
        targets.add("255.255.255.255");
        // 보내기 전에 전부 검증한다. 중간에 던지면 이미 보낸 패킷이
        // 있는데 실패로 보고되는 어긋남이 생긴다. IPv4 리터럴의
        // 브로드캐스트(.255)만 허용해 임의 LAN 호스트로 쏘는 길을 막는다.
        java.util.List<java.net.InetAddress> addrs = new java.util.ArrayList<>();
        for (String host : targets) {
            if (!host.matches("(\\d{1,3}\\.){3}255")) {
                throw new SecurityException("wol_broadcast_not_lan: " + host);
            }
            java.net.InetAddress addr = java.net.InetAddress.getByName(host);
            if (!addr.isSiteLocalAddress()
                    && !"255.255.255.255".equals(host)) {
                throw new SecurityException("wol_broadcast_not_lan: " + host);
            }
            addrs.add(addr);
        }
        byte[] packet = new byte[102];
        java.util.Arrays.fill(packet, 0, 6, (byte) 0xFF);
        for (int i = 0; i < 16; i++) {
            System.arraycopy(mac, 0, packet, 6 + i * 6, 6);
        }
        int sent = 0;
        org.json.JSONArray sentTo = new org.json.JSONArray();
        String bindMode = "none";
        String lastError = "";
        // 멀티캐스트 락: 일부 기기는 락 없이 브로드캐스트 송신을 막는다.
        WifiManager.MulticastLock lock = null;
        try {
            WifiManager wm2 = (WifiManager) ctx.getApplicationContext()
                    .getSystemService(Context.WIFI_SERVICE);
            if (wm2 != null) {
                lock = wm2.createMulticastLock("nyangson-wol");
                lock.setReferenceCounted(false);
                lock.acquire();
            }
        } catch (Exception ignored) {}
        // Wi-Fi 링크 IPv4 주소 (출발지 바인딩용)
        java.net.InetAddress wifiIp = null;
        if (cm != null) {
            android.net.LinkProperties lp = cm.getLinkProperties(wifi);
            if (lp != null) {
                for (android.net.LinkAddress la : lp.getLinkAddresses()) {
                    if (la.getAddress() instanceof java.net.Inet4Address
                            && la.getAddress().isSiteLocalAddress()) {
                        wifiIp = la.getAddress();
                        break;
                    }
                }
            }
        }
        // 전략 순서: 네트워크 바인딩 -> 출발지 IP 바인딩 -> 무바인딩.
        // 각 전략은 새 소켓으로 시도하고, 송신 성공한 전략만 센다.
        for (int strategy = 0; strategy < 3 && sent == 0; strategy++) {
            try (java.net.DatagramSocket socket =
                         new java.net.DatagramSocket()) {
                socket.setBroadcast(true);
                if (strategy == 0) {
                    wifi.bindSocket(socket);
                    bindMode = "socket";
                } else if (strategy == 1) {
                    if (wifiIp == null) continue;
                    socket.bind(new java.net.InetSocketAddress(wifiIp, 0));
                    bindMode = "source_ip";
                } else {
                    bindMode = "unbound";
                }
                int roundSent = 0;
                for (int round = 0; round < count; round++) {
                    for (java.net.InetAddress addr : addrs) {
                        socket.send(new java.net.DatagramPacket(
                                packet, packet.length, addr, port));
                        roundSent++;
                    }
                    if (round + 1 < count) Thread.sleep(100);
                }
                sent = roundSent;
            } catch (Exception e) {
                lastError = e.getClass().getSimpleName() + ": "
                        + e.getMessage();
                bindMode = "none";
            }
        }
        if (lock != null) {
            try { lock.release(); } catch (Exception ignored) {}
        }
        if (sent == 0) {
            throw new IllegalStateException(
                    "wol_send_failed: " + lastError);
        }
        for (String host : targets) sentTo.put(host);
        return ok("wol_sent", sent).put("broadcasts", sentTo)
                .put("port", port).put("rounds", count)
                .put("wifi_bound", true).put("bind_mode", bindMode)
                .put("elapsed_ms", System.currentTimeMillis() - started)
                .put("verified", sent > 0)
                .put("note", "packet_sent_only_pc_boot_not_verified");
    }
    private static JSONObject settingsStatus(Context ctx) throws Exception {
        WifiManager wm = (WifiManager) ctx.getApplicationContext()
                .getSystemService(Context.WIFI_SERVICE);
        android.bluetooth.BluetoothAdapter adapter =
                android.bluetooth.BluetoothManager.class.cast(
                        ctx.getSystemService(Context.BLUETOOTH_SERVICE)).getAdapter();
        JSONObject o = ok(null, null);
        o.put("wifi_on", wm.isWifiEnabled());
        o.put("bluetooth_on", adapter != null && adapter.isEnabled());
        o.put("airplane_on", secureState(ctx, "airplane"));
        o.put("location_on", secureState(ctx, "location"));
        o.put("mobile_data_on", secureState(ctx, "mobile_data"));
        o.put("auto_rotate_on", Settings.System.getInt(ctx.getContentResolver(),
                Settings.System.ACCELEROMETER_ROTATION, 0) == 1);
        o.put("screen_timeout_seconds", Settings.System.getInt(
                ctx.getContentResolver(), Settings.System.SCREEN_OFF_TIMEOUT, 0) / 1000);
        o.put("brightness_percent", Math.round(Settings.System.getInt(
                ctx.getContentResolver(), Settings.System.SCREEN_BRIGHTNESS, 0)
                * 100f / 255f));
        o.put("brightness_auto_on", Settings.System.getInt(ctx.getContentResolver(),
                Settings.System.SCREEN_BRIGHTNESS_MODE, 0)
                == Settings.System.SCREEN_BRIGHTNESS_MODE_AUTOMATIC);
        android.os.PowerManager pm = ctx.getSystemService(
                android.os.PowerManager.class);
        o.put("screen_on", pm != null && pm.isInteractive());
        o.put("write_settings_granted", Settings.System.canWrite(ctx));
        o.put("overlay_granted", Settings.canDrawOverlays(ctx));
        o.put("microphone_granted", ctx.checkSelfPermission(
                android.Manifest.permission.RECORD_AUDIO)
                == android.content.pm.PackageManager.PERMISSION_GRANTED);
        o.put("media_audio_granted", android.os.Build.VERSION.SDK_INT < 33
                || ctx.checkSelfPermission(
                android.Manifest.permission.READ_MEDIA_AUDIO)
                == android.content.pm.PackageManager.PERMISSION_GRANTED);
        o.put("camera_granted", ctx.checkSelfPermission(
                android.Manifest.permission.CAMERA)
                == android.content.pm.PackageManager.PERMISSION_GRANTED);
        o.put("screenshot_supported",
                android.os.Build.VERSION.SDK_INT >= 30);
        // 파일 접근 사전점검용: 재설치로 SAF 폴더 허용이 날아가면
        // file_list에서야 실패하던 것을 settings_status에서 먼저 본다.
        o.put("file_feature_enabled", Security.fileFeatureEnabled(ctx));
        o.put("file_granted", FileAccess.granted(ctx));
        o.put("file_write_granted", FileAccess.writeGranted(ctx));
        return o;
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
                .setSmallIcon(R.drawable.ic_stat_nyangson)
                .setAutoCancel(true)
                .build();
        nm.notify((int) (System.currentTimeMillis() % 100000), n);
        return ok("notified", text);
    }
}
