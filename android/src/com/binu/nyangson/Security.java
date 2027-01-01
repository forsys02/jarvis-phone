package com.binu.nyangson;

import android.content.Context;
import android.content.Intent;
import android.content.SharedPreferences;
import android.content.pm.ApplicationInfo;
import android.content.pm.PackageManager;

import org.json.JSONArray;
import org.json.JSONObject;

import java.util.ArrayList;
import java.util.Arrays;
import java.util.HashSet;
import java.util.List;
import java.util.Locale;
import java.util.Map;
import java.util.Set;
import java.util.concurrent.ConcurrentHashMap;
import java.util.concurrent.CountDownLatch;
import java.util.concurrent.TimeUnit;
import java.util.concurrent.atomic.AtomicBoolean;

/**
 * P0 보안 정책 한곳: 민감 액션 폰 확인, 기능별 토글, 민감 앱 하드 차단,
 * 감사 로그(최근 100건), snapshot 마스킹.
 * 감사 로그에는 시각·액션 종류·결과·평문/E2E 여부만 남긴다.
 * 화면 내용·입력값·파일 내용은 절대 저장하지 않는다.
 */
final class Security {
    private Security() {}

    // ---- 민감 액션 (실행 전 폰 확인) -----------------------------------
    // 일상 액션(snapshot/tap/type/search/scroll/wait/open_app 등)은 여기
    // 없어서 기존 속도를 유지한다. 좌표 탭은 위치 노드 라벨을 조회할 수
    // 없을 때만 JobExecutor가 tap_xy_unverifiable로 따로 확인을 거친다.
    private static final Set<String> SENSITIVE_ACTIONS = new HashSet<>(Arrays.asList(
            "file_write", "file_delete", "file_rename", "file_mkdir",
            "airplane_on", "airplane_off",
            "location_on", "location_off",
            "mobile_data_on", "mobile_data_off",
            "hotspot_on", "hotspot_off",
            "deep_link", "settings_open",
            "adb_pair", "adb_connect", "adb_shell", "adb_grant_self", "adb_fixed_5555",
            "tailscale_on", "tailscale_off",
            "wireless_debug_on", "wireless_debug_off",
            "routine_create", "routine_delete",
            // 눈귀손: 마이크 듣기·카메라 촬영은 민감 액션이다.
            // 스크린샷은 2026-12-31 사용자 지시로 민감작업에서 뺐다.
            "audio_listen", "camera_capture"));

    static boolean isSensitiveAction(String action) {
        return action != null && SENSITIVE_ACTIONS.contains(action);
    }

    static boolean isBoosterAction(String action) {
        return action != null && (action.startsWith("adb_")
                || action.startsWith("tailscale_")
                || action.startsWith("wireless_debug_")
                || action.equals("booster_status")
                || action.equals("booster_open"));
    }

    /** 설정 변경 기능 토글이 막는 액션들 (읽기 전용 settings_status 제외). */
    private static final Set<String> SETTINGS_ACTIONS = new HashSet<>(Arrays.asList(
            "wifi_on", "wifi_off", "bluetooth_on", "bluetooth_off",
            "dnd_on", "dnd_off", "volume_set", "brightness_set",
            "flashlight_on", "flashlight_off",
            "screen_timeout_set", "auto_rotate_on", "auto_rotate_off",
            "brightness_auto_on", "brightness_auto_off",
            "airplane_on", "airplane_off", "location_on", "location_off",
            "mobile_data_on", "mobile_data_off",
            "hotspot_on", "hotspot_off", "settings_open", "screen_off"));

    static boolean isSettingsAction(String action) {
        return action != null && SETTINGS_ACTIONS.contains(action);
    }

    // ---- 토글 (SharedPreferences) --------------------------------------
    static final String KEY_CONFIRM_SENSITIVE = "sec_confirm_sensitive";
    static final String KEY_FEAT_FILE = "sec_feat_file";
    static final String KEY_FEAT_SETTINGS = "sec_feat_settings";
    static final String KEY_FEAT_ROUTINE = "sec_feat_routine";
    static final String KEY_BLOCKED_PACKAGES = "sec_blocked_packages";
    private static final String KEY_AUDIT = "sec_audit_json";
    static final int AUDIT_MAX = 100;

    /** 민감 작업 확인 기본 ON. 끄면 감사 로그에 남긴다. */
    static boolean confirmSensitiveEnabled(Context c) {
        return c == null || Config.prefs(c).getBoolean(KEY_CONFIRM_SENSITIVE, true);
    }

    static void setConfirmSensitive(Context c, boolean on) {
        // 킬 스위치: 다시 켜면 카테고리 동의 기억을 지워 새로 받는다.
        Config.prefs(c).edit().putBoolean(KEY_CONFIRM_SENSITIVE, on)
                .remove("sec_confirm_remembered").apply();
        audit(c, "confirm_sensitive_toggle", on ? "ok" : "rejected", null,
                on ? "sensitive_confirm_on" : "sensitive_confirm_off");
    }

    /**
     * 파일 접근 기본 OFF, 폴더 허용과 연동한다. 토글을 명시한 적이
     * 없으면 폴더 허용 여부를 따른다(기존 허용 사용자 마이그레이션 +
     * 폴더를 고르는 행위 자체가 켜는 행위). 폴더 허용/거두기 UI가
     * 토글을 함께 맞춘다.
     */
    static boolean fileFeatureEnabled(Context c) {
        if (c == null) return false;
        SharedPreferences p = Config.prefs(c);
        if (p.contains(KEY_FEAT_FILE)) return p.getBoolean(KEY_FEAT_FILE, false);
        return FileAccess.granted(c);
    }

    static void setFileFeature(Context c, boolean on) {
        Config.prefs(c).edit().putBoolean(KEY_FEAT_FILE, on).apply();
    }

    static boolean settingsFeatureEnabled(Context c) {
        return c != null && Config.prefs(c).getBoolean(KEY_FEAT_SETTINGS, true);
    }

    static void setSettingsFeature(Context c, boolean on) {
        Config.prefs(c).edit().putBoolean(KEY_FEAT_SETTINGS, on).apply();
    }

    static boolean routineFeatureEnabled(Context c) {
        return c != null && Config.prefs(c).getBoolean(KEY_FEAT_ROUTINE, true);
    }

    static void setRoutineFeature(Context c, boolean on) {
        Config.prefs(c).edit().putBoolean(KEY_FEAT_ROUTINE, on).apply();
    }

    // ---- 민감 앱 하드 차단 ---------------------------------------------
    /**
     * 앱 라벨 키워드 기본 차단. 오탐을 줄이려고 부분 문자열은 금융
     * 고유어만 쓰고, 카드/페이는 접미·복합어로만 잡는다
     * (카드게임/페이지 같은 오탐 방지).
     */
    private static final String[] LABEL_KEYWORDS = {
            "은행", "뱅킹", "증권", "보험", "캐피탈", "저축은행",
            "인증서", "본인인증", "공동인증", "금융인증",
            "신용카드", "체크카드", "카드사", "간편결제", "모바일결제",
            "자산운용", "투자증권"
    };
    private static final String[] LABEL_SUFFIXES = {"카드", "페이"};
    private static final java.util.regex.Pattern LABEL_EN =
            java.util.regex.Pattern.compile(
                    "(?i)\\b(bank|banking|securities|brokerage)\\b");

    private static final Map<String, String> LABEL_CACHE = new ConcurrentHashMap<>();

    static String appLabel(Context c, String pkg) {
        if (c == null || pkg == null) return "";
        String cached = LABEL_CACHE.get(pkg);
        if (cached != null) return cached;
        String label = "";
        try {
            PackageManager pm = c.getPackageManager();
            ApplicationInfo info = pm.getApplicationInfo(pkg, 0);
            CharSequence cs = pm.getApplicationLabel(info);
            label = cs == null ? "" : cs.toString().trim();
        } catch (Exception ignored) {}
        LABEL_CACHE.put(pkg, label);
        return label;
    }

    static boolean labelLooksSensitive(String label) {
        if (label == null || label.isEmpty()) return false;
        String t = label.trim();
        for (String k : LABEL_KEYWORDS) {
            if (t.contains(k)) return true;
        }
        for (String s : LABEL_SUFFIXES) {
            if (t.endsWith(s)) return true;
        }
        return LABEL_EN.matcher(t).find();
    }

    static Set<String> blockedPackages(Context c) {
        Set<String> out = new HashSet<>();
        if (c == null) return out;
        String raw = Config.prefs(c).getString(KEY_BLOCKED_PACKAGES, "");
        for (String part : raw.split("[,\\s]+")) {
            String p = part.trim();
            if (!p.isEmpty()) out.add(p);
        }
        return out;
    }

    static void setBlockedPackages(Context c, Set<String> pkgs) {
        StringBuilder sb = new StringBuilder();
        for (String p : pkgs) {
            if (sb.length() > 0) sb.append(",");
            sb.append(p);
        }
        Config.prefs(c).edit().putString(KEY_BLOCKED_PACKAGES, sb.toString()).apply();
    }

    /**
     * 은행·인증·결제 앱인가. 사용자 차단 목록 + 라벨 키워드.
     * 설치 모드 허용 목록 안의 앱은 설치 흐름이 우선이라 차단하지
     * 않는다(요약 snapshot만 나간다).
     */
    static boolean isSensitivePackage(Context c, String pkg) {
        if (c == null || pkg == null || pkg.isEmpty()) return false;
        if (pkg.equals(c.getPackageName())) return false;
        if (InstallMode.active(c) && InstallMode.packageAllowed(pkg)) return false;
        if (blockedPackages(c).contains(pkg)) return true;
        return labelLooksSensitive(appLabel(c, pkg));
    }

    // ---- 민감 액션 폰 확인 ---------------------------------------------
    static final long CONFIRM_TIMEOUT_MS = 30_000L;

    private static final class PendingConfirm {
        final CountDownLatch latch = new CountDownLatch(1);
        final AtomicBoolean approved = new AtomicBoolean(false);
    }

    private static final Map<String, PendingConfirm> PENDING =
            new ConcurrentHashMap<>();

    /**
     * 민감 액션 실행 전 폰 확인. 액션 종류만 보여준다(입력값·파일
     * 내용 표시 금지). 30초 무응답/거부/화면 못 띄움 = 거부.
     * 확인 토글이 꺼져 있으면 감사 로그에 남기고 통과한다.
     */
    // 민감작업 허가 팝업은 카테고리별 처음 한 번만(2026-12-25 지시):
    // 처음 승인하면 카테고리를 기억해 같은 종류 작업에서는 다시
    // 묻지 않는다. 구매·결제·삭제·송금 실행 자체는 위험 라벨 가드가
    // 따로 막으므로 이 허가 기억과 무관하게 유지된다.
    // 관제/앱에서 민감 확인을 껐다 켜면 기억을 지워 다시 동의받는다.
    private static final String KEY_CONFIRM_REMEMBERED =
            "sec_confirm_remembered";

    static String confirmCategory(String action) {
        if (action == null) return "other";
        if (action.equals("tap_xy_unverifiable")) return "tap_xy";
        if (action.startsWith("file_")) return "file";
        if (action.startsWith("adb_") || action.startsWith("tailscale_")
                || action.startsWith("wireless_debug_")) return "booster";
        if (action.startsWith("routine_")) return "routine";
        if (action.equals("screenshot") || action.equals("audio_listen")
                || action.equals("camera_capture")) return "senses";
        if (action.equals("deep_link") || action.equals("settings_open"))
            return "open_surface";
        return "settings_toggle";
    }

    private static Set<String> rememberedConfirms(Context c) {
        Set<String> out = new HashSet<>();
        if (c == null) return out;
        String raw = Config.prefs(c).getString(KEY_CONFIRM_REMEMBERED, "");
        for (String part : raw.split("[,\\s]+")) {
            if (!part.trim().isEmpty()) out.add(part.trim());
        }
        return out;
    }

    static boolean confirmSensitive(Context ctx, List<String> actions,
                                    String source) {
        if (actions == null || actions.isEmpty()) return true;
        String joined = joinActions(actions);
        if (!confirmSensitiveEnabled(ctx)) {
            audit(ctx, joined, "ok", null, "sensitive_confirm_disabled_bypass");
            return true;
        }
        Set<String> remembered = rememberedConfirms(ctx);
        boolean allRemembered = true;
        for (String a : actions) {
            if (!remembered.contains(confirmCategory(a))) {
                allRemembered = false;
                break;
            }
        }
        if (allRemembered) {
            audit(ctx, joined, "ok", null, "sensitive_confirm_remembered");
            return true;
        }
        String id = java.util.UUID.randomUUID().toString();
        PendingConfirm pending = new PendingConfirm();
        PENDING.put(id, pending);
        Intent intent = new Intent(ctx, ConfirmActivity.class);
        intent.addFlags(Intent.FLAG_ACTIVITY_NEW_TASK
                | Intent.FLAG_ACTIVITY_CLEAR_TOP);
        intent.putExtra(ConfirmActivity.EXTRA_ID, id);
        intent.putExtra(ConfirmActivity.EXTRA_ACTIONS, joined);
        intent.putExtra(ConfirmActivity.EXTRA_SOURCE,
                source == null ? "" : source);
        // 백그라운드 액티비티 실행이 막히는 기기 대비 알림 폴백도 함께 띄운다.
        int notifId = 7000 + Math.abs(id.hashCode() % 1000);
        try {
            android.app.NotificationManager nm = ctx.getSystemService(
                    android.app.NotificationManager.class);
            if (nm != null) {
                if (nm.getNotificationChannel("nyangson_confirm") == null) {
                    nm.createNotificationChannel(new android.app.NotificationChannel(
                            "nyangson_confirm", "민감 작업 확인",
                            android.app.NotificationManager.IMPORTANCE_HIGH));
                }
                android.app.PendingIntent pi = android.app.PendingIntent
                        .getActivity(ctx, notifId, intent,
                                android.app.PendingIntent.FLAG_UPDATE_CURRENT
                                        | android.app.PendingIntent.FLAG_IMMUTABLE);
                nm.notify(notifId, new android.app.Notification.Builder(
                        ctx, "nyangson_confirm")
                        .setContentTitle("민감 작업 확인")
                        .setContentText(joined)
                        .setSmallIcon(R.drawable.ic_stat_nyangson)
                        .setContentIntent(pi)
                        .setAutoCancel(true)
                        .build());
            }
        } catch (Exception ignored) {}
        try {
            ctx.startActivity(intent);
        } catch (Exception e) {
            // 알림 탭 경로가 남아 있으니 바로 거부하지 않고 기다린다.
        }
        boolean answered;
        try {
            answered = pending.latch.await(CONFIRM_TIMEOUT_MS,
                    TimeUnit.MILLISECONDS);
        } catch (InterruptedException e) {
            Thread.currentThread().interrupt();
            answered = false;
        }
        PENDING.remove(id);
        try {
            android.app.NotificationManager nm = ctx.getSystemService(
                    android.app.NotificationManager.class);
            if (nm != null) nm.cancel(notifId);
        } catch (Exception ignored) {}
        boolean ok = answered && pending.approved.get();
        if (ok) {
            // 처음 승인한 일상 액션은 기억해 팝업을 다시 띄우지 않는다.
            Set<String> keep = rememberedConfirms(ctx);
            boolean changed = false;
            for (String a : actions) {
                if (keep.add(confirmCategory(a))) {
                    changed = true;
                }
            }
            if (changed) {
                StringBuilder sb = new StringBuilder();
                for (String a : keep) {
                    if (sb.length() > 0) sb.append(",");
                    sb.append(a);
                }
                Config.prefs(ctx).edit()
                        .putString(KEY_CONFIRM_REMEMBERED, sb.toString())
                        .apply();
            }
        }
        audit(ctx, joined, ok ? "ok" : "rejected", null,
                ok ? "sensitive_confirm_approved"
                        : answered ? "sensitive_confirm_rejected"
                        : "sensitive_confirm_timeout");
        return ok;
    }

    /** ConfirmActivity가 결과를 돌려주는 입구. */
    static void resolveConfirm(String id, boolean approved) {
        PendingConfirm pending = id == null ? null : PENDING.get(id);
        if (pending == null) return;
        pending.approved.set(approved);
        pending.latch.countDown();
    }

    static String joinActions(List<String> actions) {
        // 중복은 횟수로 접는다. 액션 이름만 — 값은 절대 넣지 않는다.
        Map<String, Integer> counts = new java.util.LinkedHashMap<>();
        for (String a : actions) {
            if (a == null || a.isEmpty()) continue;
            Integer n = counts.get(a);
            counts.put(a, n == null ? 1 : n + 1);
        }
        StringBuilder sb = new StringBuilder();
        for (Map.Entry<String, Integer> e : counts.entrySet()) {
            if (sb.length() > 0) sb.append(", ");
            sb.append(e.getKey());
            if (e.getValue() > 1) sb.append(" x").append(e.getValue());
        }
        return sb.toString();
    }

    /** steps 배열에서 민감 액션 이름만 뽑는다. */
    static List<String> sensitiveActionsIn(JSONArray steps) {
        List<String> out = new ArrayList<>();
        if (steps == null) return out;
        for (int i = 0; i < steps.length(); i++) {
            JSONObject step = steps.optJSONObject(i);
            if (step == null) continue;
            String action = step.optString("action", "");
            if (isSensitiveAction(action)) out.add(action);
        }
        return out;
    }

    // ---- 감사 로그 ------------------------------------------------------
    /**
     * 최근 100건. result: ok/rejected/failed. e2e: true=E2E 봉투,
     * false=평문 수신(마이그레이션), null=해당 없음.
     */
    static synchronized void audit(Context c, String actions, String result,
                                   Boolean e2e, String note) {
        if (c == null) return;
        try {
            JSONArray arr = auditLog(c);
            JSONObject entry = new JSONObject();
            entry.put("at", System.currentTimeMillis() / 1000L);
            entry.put("actions", actions == null ? "" : actions);
            entry.put("result", result == null ? "" : result);
            entry.put("e2e", e2e == null ? JSONObject.NULL : e2e);
            if (note != null && !note.isEmpty()) entry.put("note", note);
            arr.put(entry);
            while (arr.length() > AUDIT_MAX) arr.remove(0);
            Config.prefs(c).edit().putString(KEY_AUDIT, arr.toString()).apply();
        } catch (Exception ignored) {}
    }

    static JSONArray auditLog(Context c) {
        if (c == null) return new JSONArray();
        try {
            return new JSONArray(Config.prefs(c).getString(KEY_AUDIT, "[]"));
        } catch (Exception e) {
            return new JSONArray();
        }
    }

    // ---- snapshot 마스킹 ------------------------------------------------
    /**
     * 카드번호(13~19자리 연속 + 4-4-4-4/4-6-5 그룹)·주민번호·이메일·
     * 휴대전화 마스킹. 비밀번호 필드는 호출자가 ***로 이미 가린다.
     */
    static String maskSensitive(String s) {
        if (s == null || s.isEmpty()) return s == null ? "" : s;
        String out = s;
        // 주민등록번호: 6자리-7자리 (뒷자리 첫 숫자 1~4)
        out = out.replaceAll("(?<!\\d)\\d{6}[- ]?[1-4]\\d{6}(?!\\d)",
                "******-*******");
        // 카드 그룹 표기 4-4-4-4 / 4-4-4-3 등
        out = out.replaceAll("(?<!\\d)\\d{4}[- ]\\d{4}[- ]\\d{4}[- ]\\d{1,4}(?!\\d)",
                "****-****-****-****");
        // Amex 4-6-5
        out = out.replaceAll("(?<!\\d)\\d{4}[- ]\\d{6}[- ]\\d{5}(?!\\d)",
                "****-******-*****");
        // 연속 13~19자리 (카드/계좌처럼 보이는 긴 숫자열)
        out = out.replaceAll("(?<!\\d)\\d{13,19}(?!\\d)", "****");
        out = out.replaceAll("[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\\.[A-Za-z]{2,}",
                "***@***");
        out = out.replaceAll("01[016789][- ]?\\d{3,4}[- ]?\\d{4}",
                "***-****-****");
        return out;
    }

    static String labelOf(String action) {
        return action == null ? "" : action.toLowerCase(Locale.ROOT);
    }
}
