package com.binu.nyangson;

import android.content.Context;

import org.json.JSONArray;
import org.json.JSONObject;

import java.util.HashMap;
import java.util.Locale;
import java.util.Map;
import java.util.regex.Pattern;

/**
 * 옵트인 로컬 반사(LocalReflex):
 * 단순 닫기형 오버레이(광고/팁/평가 유도)만 엄격한 조건 하에 최대 2회 제한으로 닫는다.
 * 권한 팝업·결제·송금·삭제·약관 동의·로그인·비밀번호·OTP·보안 경고는 절대 자동 처리하지 않는다.
 */
final class LocalReflex {

    private static final int MAX_ATTEMPTS_PER_SCREEN = 2;
    private static final int MAX_CACHE_KEYS = 128;
    private static final Map<String, Integer> ATTEMPTS = new HashMap<>();

    private static final String[] ALLOW_KO = {
            "오늘 하루 보지 않기", "다시 보지 않기", "나중에 하기",
            "나중에", "건너뛰기", "닫기"
    };
    private static final Pattern ALLOW_EN = Pattern.compile(
            "\\b(skip|not now|maybe later|dismiss|no thanks)\\b",
            Pattern.CASE_INSENSITIVE);

    private static final String[] DENY_KO = {
            "권한", "허용", "거부", "결제", "송금", "이체", "구매",
            "삭제", "동의", "약관", "로그인", "비밀번호", "패스워드",
            "인증", "보안", "경고", "확인"
    };
    private static final Pattern DENY_EN = Pattern.compile(
            "\\b(permission|allow|deny|pay|payment|purchase|transfer|delete"
                    + "|agree|terms|login|sign in|password|passwd|otp|code"
                    + "|verify|verification|security|warning|alert|confirm)\\b",
            Pattern.CASE_INSENSITIVE);

    private LocalReflex() {}

    private static boolean matchesAllow(String label) {
        if (label == null || label.isEmpty()) return false;
        String lower = label.toLowerCase(Locale.ROOT);
        for (String kw : ALLOW_KO) {
            if (lower.contains(kw)) return true;
        }
        return ALLOW_EN.matcher(lower).find();
    }

    private static boolean matchesDeny(String label) {
        if (label == null || label.isEmpty()) return false;
        if (HandService.isDangerous(label)) return true;
        String lower = label.toLowerCase(Locale.ROOT);
        for (String kw : DENY_KO) {
            if (lower.contains(kw)) return true;
        }
        return DENY_EN.matcher(lower).find();
    }

    /**
     * snapshot 결과에 대해 안전한 단순 닫기형 오버레이가 있으면 최대 1회 처리한다.
     * 기본은 호출부에서 reflex=true 옵트인일 때만 실행된다.
     */
    static JSONArray maybeApply(Context ctx, HandService hand, JSONObject snap) {
        JSONArray applied = new JSONArray();
        if (ctx == null || hand == null || snap == null) return applied;
        if (snap.has("error")) return applied;

        String pkg = snap.optString("pkg", "");
        String hash = snap.optString("screen_hash", "");
        if (pkg.isEmpty() || hash.isEmpty()) return applied;
        if (HandService.isPermissionPackage(pkg)) return applied;
        if (Security.isSensitivePackage(ctx, pkg)) return applied;

        String screenKey = pkg + "|" + hash;
        int used;
        synchronized (ATTEMPTS) {
            used = ATTEMPTS.containsKey(screenKey) ? ATTEMPTS.get(screenKey) : 0;
            if (used >= MAX_ATTEMPTS_PER_SCREEN) return applied;
        }

        // 입력칸·비밀번호가 있거나 화면 전체에 위험/권한 키워드가 있으면 자동 처리 중단.
        JSONObject brief = snap.optJSONObject("page_brief");
        if (brief != null) {
            JSONArray inputs = brief.optJSONArray("inputs");
            if (inputs != null && inputs.length() > 0) return applied;
        }
        JSONArray nodes = snap.optJSONArray("nodes");
        if (nodes != null) {
            for (int i = 0; i < nodes.length(); i++) {
                JSONObject n = nodes.optJSONObject(i);
                if (n == null) continue;
                if (n.optBoolean("editable") || n.optBoolean("password")) return applied;
                String nt = n.optString("text", "");
                String nd = n.optString("desc", "");
                if (matchesDeny(nt) || matchesDeny(nd)) return applied;
            }
        }

        JSONArray touchable = snap.optJSONArray("touchable");
        if (touchable == null) return applied;
        for (int i = 0; i < touchable.length(); i++) {
            JSONObject t = touchable.optJSONObject(i);
            if (t == null || !t.optBoolean("enabled", true)) continue;
            if ("editable".equals(t.optString("role"))) continue;
            String label = t.optString("label", "").trim();
            if (label.isEmpty() || "***".equals(label)) continue;
            if (matchesDeny(label) || !matchesAllow(label)) continue;

            JSONArray center = t.optJSONArray("center");
            if (center == null || center.length() < 2) continue;
            int cx = center.optInt(0, -1);
            int cy = center.optInt(1, -1);
            if (cx < 0 || cy < 0) continue;

            try {
                String verdict = hand.coordinateVerdict(cx, cy);
                if (verdict == null || verdict.startsWith("danger:")
                        || "unknown".equals(verdict)) {
                    continue;
                }
                synchronized (ATTEMPTS) {
                    if (ATTEMPTS.size() >= MAX_CACHE_KEYS) ATTEMPTS.clear();
                    ATTEMPTS.put(screenKey, used + 1);
                }
                long genBefore = hand.generation();
                hand.tapXy(cx, cy, false);
                hand.awaitQuiet(genBefore, 500, 40);
                JSONObject rec = new JSONObject();
                rec.put("label", label);
                rec.put("pkg", pkg);
                rec.put("screen_hash", hash);
                rec.put("method", "local_reflex_dismiss");
                applied.put(rec);
                Security.audit(ctx, "local_reflex_dismiss", "ok", null,
                        pkg + ":" + label);
                break;
            } catch (Exception ignored) {
                Security.audit(ctx, "local_reflex_dismiss", "failed", null,
                        pkg + ":" + label);
            }
        }
        return applied;
    }
}
