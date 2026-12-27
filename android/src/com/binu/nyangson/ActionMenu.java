package com.binu.nyangson;

import android.content.Context;

import org.json.JSONArray;
import org.json.JSONObject;

import java.util.Collections;
import java.util.HashMap;
import java.util.Map;

/**
 * 번호 기반 압축 액션 메뉴(ActionMenu):
 * AI에게 전체 노드 대신 최대 15개 번호 메뉴(n, k, label, pw)만 제공하고,
 * 실행 시 generation + screen_hash STALE 검증과 기존 Security/danger 가드를 거친다.
 */
final class ActionMenu {

    static final int MAX_ITEMS = 15;

    private static final class Target {
        final int n;
        final String kind;
        final String label;
        final boolean pw;
        final int cx;
        final int cy;

        Target(int n, String kind, String label, boolean pw, int cx, int cy) {
            this.n = n;
            this.kind = kind;
            this.label = label;
            this.pw = pw;
            this.cx = cx;
            this.cy = cy;
        }
    }

    private static final Object LOCK = new Object();
    private static long lastGen = -1;
    private static String lastHash = "";
    private static String lastPkg = "";
    private static Map<Integer, Target> cache = new HashMap<>();

    private ActionMenu() {}

    static JSONObject build(HandService hand) throws Exception {
        JSONObject snap = hand.snapshot("compact", 0);
        long gen = snap.optLong("generation", -1);
        String hash = snap.optString("screen_hash", "");
        String pkg = snap.optString("pkg", "");
        JSONArray menu = new JSONArray();
        Map<Integer, Target> nextCache = new HashMap<>();
        JSONArray touchable = snap.optJSONArray("touchable");
        JSONArray nodes = snap.optJSONArray("nodes");

        Map<Integer, Boolean> pwByIdx = new HashMap<>();
        if (nodes != null) {
            for (int i = 0; i < nodes.length(); i++) {
                JSONObject o = nodes.optJSONObject(i);
                if (o == null) continue;
                pwByIdx.put(o.optInt("i", -1), o.optBoolean("password", false));
            }
        }

        int n = 1;
        if (touchable != null) {
            for (int i = 0; i < touchable.length() && n <= MAX_ITEMS; i++) {
                JSONObject t = touchable.optJSONObject(i);
                if (t == null || !t.optBoolean("enabled", true)) continue;
                JSONArray center = t.optJSONArray("center");
                if (center == null || center.length() < 2) continue;
                int nodeIdx = t.optInt("i", -1);
                boolean pw = Boolean.TRUE.equals(pwByIdx.get(nodeIdx));
                String role = t.optString("role", "clickable");
                String kind = "editable".equals(role) ? "input"
                        : "scrollable".equals(role) ? "scroll" : "tap";
                String label = pw ? "***" : t.optString("label", "").trim();
                String labelSrc = label.isEmpty() ? "" : "screen";
                if (label.isEmpty() && !pw) {
                    JSONArray bb = t.optJSONArray("bounds");
                    android.graphics.Rect rect = (bb != null && bb.length() == 4)
                            ? new android.graphics.Rect(bb.optInt(0), bb.optInt(1),
                                    bb.optInt(2), bb.optInt(3)) : null;
                    android.util.DisplayMetrics dm =
                            hand.getResources().getDisplayMetrics();
                    LabelHeuristic.Result inf = LabelHeuristic.infer(
                            hand, pkg, t.optString("vid", ""), rect,
                            dm.widthPixels, dm.heightPixels, false);
                    if (!inf.label.isEmpty()) {
                        label = inf.label;
                        labelSrc = inf.source;
                    }
                }
                int cx = center.optInt(0, 0);
                int cy = center.optInt(1, 0);

                menu.put(new JSONObject()
                        .put("n", n)
                        .put("k", kind)
                        .put("label", label)
                        .put("src", labelSrc)
                        .put("pw", pw));
                nextCache.put(n, new Target(n, kind, label, pw, cx, cy));
                n++;
            }
        }

        synchronized (LOCK) {
            lastGen = gen;
            lastHash = hash;
            lastPkg = pkg;
            cache = nextCache;
        }

        JSONObject out = new JSONObject();
        out.put("ok", !snap.has("error"));
        out.put("mode", "menu");
        out.put("generation", gen);
        out.put("screen_hash", hash);
        out.put("pkg", snap.opt("pkg"));
        if (snap.has("page_brief")) out.put("page_brief", snap.optJSONObject("page_brief"));
        if (snap.has("error")) out.put("error", snap.optString("error"));
        out.put("menu", menu);
        out.put("total_cached", nextCache.size());
        return out;
    }

    private static JSONObject staleResponse(HandService hand, String reason) throws Exception {
        JSONObject out = new JSONObject();
        out.put("ok", false);
        out.put("error", "STALE");
        out.put("stale", true);
        out.put("reason", reason);
        out.put("latest_menu", build(hand));
        return out;
    }

    private static Target resolveTarget(JSONObject step, long[] genOut, String[] hashOut) {
        synchronized (LOCK) {
            genOut[0] = lastGen;
            hashOut[0] = lastHash;
            if (step.has("expect_gen") && step.optLong("expect_gen", -2) != lastGen) {
                return null;
            }
            if (step.has("expect_screen_hash")) {
                String eh = step.optString("expect_screen_hash", "");
                if (!eh.isEmpty() && !eh.equals(lastHash)) return null;
            }
            return cache.get(step.optInt("n", -1));
        }
    }

    static JSONObject executeTap(Context ctx, HandService hand, JSONObject step)
            throws Exception {
        if (hand.sensitiveForeground()) {
            Security.audit(ctx, "menu_tap", "rejected", null, "blocked_sensitive_app");
            throw new SecurityException("blocked_sensitive_app");
        }
        long[] genRef = new long[1];
        String[] hashRef = new String[1];
        Target t = resolveTarget(step, genRef, hashRef);
        if (t == null) return staleResponse(hand, "target_or_state_mismatch");

        String verdict = hand.coordinateVerdict(t.cx, t.cy);
        if (verdict != null && verdict.startsWith("danger:")) {
            Security.audit(ctx, "menu_tap", "rejected", null, "danger_guard");
            throw new SecurityException("danger_guard: "
                    + verdict.substring("danger:".length()));
        }
        if ((t.pw || HandService.isDangerous(t.label))
                && Security.confirmSensitiveEnabled(ctx)) {
            boolean ok = Security.confirmSensitive(
                    ctx, Collections.singletonList("menu_tap"),
                    t.pw ? "***" : t.label);
            if (!ok) {
                Security.audit(ctx, "menu_tap", "rejected", null, "user_denied");
                return new JSONObject().put("ok", false).put("error", "confirm_denied");
            }
        }
        long genBefore = hand.generation();
        JSONObject res = hand.tapXy(t.cx, t.cy, "unknown".equals(verdict));
        hand.awaitQuiet(genBefore, 600, 40);
        Security.audit(ctx, "menu_tap", "ok", null, "n=" + t.n);
        return res;
    }

    static JSONObject executeType(Context ctx, HandService hand, JSONObject step)
            throws Exception {
        if (hand.sensitiveForeground()) {
            Security.audit(ctx, "menu_type", "rejected", null, "blocked_sensitive_app");
            throw new SecurityException("blocked_sensitive_app");
        }
        long[] genRef = new long[1];
        String[] hashRef = new String[1];
        Target t = resolveTarget(step, genRef, hashRef);
        if (t == null) return staleResponse(hand, "target_or_state_mismatch");

        if (t.pw && Security.confirmSensitiveEnabled(ctx)) {
            boolean ok = Security.confirmSensitive(
                    ctx, Collections.singletonList("menu_type"), "***");
            if (!ok) {
                Security.audit(ctx, "menu_type", "rejected", null, "pw_denied");
                return new JSONObject().put("ok", false).put("error", "confirm_denied");
            }
        }
        long genBefore = hand.generation();
        JSONObject res = hand.typeText(
                step.optString("value", ""),
                t.pw ? "" : t.label,
                step.optBoolean("clear", false),
                step.optBoolean("submit", false));
        hand.awaitQuiet(genBefore, 600, 40);
        Security.audit(ctx, "menu_type", "ok", null,
                "n=" + t.n + (t.pw ? ":pw" : ""));
        return res;
    }

    static JSONObject executeSeq(Context ctx, HandService hand, JSONObject step)
            throws Exception {
        JSONArray steps = step.optJSONArray("steps");
        if (steps == null) throw new IllegalArgumentException("missing_menu_steps");
        int limit = Math.min(steps.length(), 10);
        JSONArray results = new JSONArray();
        String startPkg;
        synchronized (LOCK) {
            startPkg = lastPkg;
        }
        String stoppedReason = "";
        boolean allOk = true;
        for (int i = 0; i < limit; i++) {
            JSONObject sub = steps.optJSONObject(i);
            if (sub == null) {
                allOk = false;
                stoppedReason = "invalid_step";
                break;
            }
            String op = sub.optString("action", "menu_tap");
            try {
                JSONObject r = "menu_type".equals(op)
                        ? executeType(ctx, hand, sub)
                        : executeTap(ctx, hand, sub);
                results.put(r);
                if (r.optBoolean("stale", false) || r.has("error")) {
                    allOk = false;
                    stoppedReason = r.optString("error", "step_failed");
                    break;
                }
                String curPkg = hand.currentPackage();
                if (HandService.isPermissionPackage(curPkg)) {
                    allOk = false;
                    stoppedReason = "permission_popup";
                    break;
                }
                if (!startPkg.isEmpty() && !curPkg.isEmpty() && !startPkg.equals(curPkg)) {
                    allOk = false;
                    stoppedReason = "package_changed";
                    break;
                }
            } catch (Exception e) {
                allOk = false;
                stoppedReason = e.getMessage() == null ? e.getClass().getSimpleName() : e.getMessage();
                results.put(new JSONObject().put("ok", false).put("error", stoppedReason));
                break;
            }
        }
        JSONObject out = new JSONObject();
        out.put("ok", allOk);
        out.put("results", results);
        if (!stoppedReason.isEmpty()) out.put("stopped_reason", stoppedReason);
        out.put("menu", build(hand));
        return out;
    }
}
