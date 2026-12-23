package com.binu.nyangson;

import android.accessibilityservice.AccessibilityService;
import android.content.Context;

import org.json.JSONArray;
import org.json.JSONObject;

/**
 * 릴레이 task 실행. 릴레이 규약은 단계1 단일 액션뿐이다:
 * {"id":"...", "action":"snapshot|tap|type|scroll|wait|wait_text|back|home|open_app|deep_link|batch",
 *  "target_package":"com.example"(선택), "allowed_actions":[...],
 *  "expires_at":epoch_seconds}
 * batch는 payload.steps(최대 20, 중첩 금지, snapshot 최대 2)를 단계마다 검증해 받는다.
 * APK가 단일 action을 내부 steps 1개로 변환해서 실행한다:
 *   snapshot                 -> steps[{action:snapshot}]
 *   tap + payload.label/text/target/content_description
 *                            -> steps[{action:tap_text, text, exact}]
 *   tap + payload.x/y        -> steps[{action:tap_xy, x, y}]
 *   type + payload.value (+선택 target/label/hint, clear)
 *                            -> steps[{action:type_text, value, target, clear}]
 *                              비밀번호 칸/위험 라벨 칸은 HandService가 다시 막는다.
 * 창 가드: target_package가 있으면 현재 앱이 일치해야 한다. 어긋나면 즉시 중단.
 * 설치 모드(사용자가 앱에서 직접 켠 10분 허가증)에서는 허용 패키지 전이에 한해
 * 창 가드만 완화하고 snapshot은 요약·마스킹으로 받는다. 위험 가드는 그대로다.
 * 위험 가드: 릴레이가 enqueue에서 막고, 여기서도 라벨/비밀번호 칸을 다시 막으며,
 * 실제 노드 글자는 HandService가 한 번 더 검사한다.
 */
final class JobExecutor {

    static final int MAX_STEPS = 50;
    static final long MAX_WAIT_MS = 10_000;

    interface StopCheck { boolean stopped(); }

    private JobExecutor() {}

    /** 릴레이 task를 내부 job으로 변환해 실행한다. 변환 실패도 결과로 돌려준다. */
    static JSONObject executeRelayTask(JSONObject task, StopCheck stop) {
        return executeRelayTask(null, task, stop);
    }

    static JSONObject executeRelayTask(Context ctx, JSONObject task, StopCheck stop) {
        try {
            return execute(ctx, relayTaskToJob(task), stop);
        } catch (Exception e) {
            JSONObject result = new JSONObject();
            try {
                result.put("job_id", task.optString("id", ""));
                result.put("ok", false);
                result.put("error", e.getClass().getSimpleName() + ": " + e.getMessage());
                result.put("steps", new JSONArray());
            } catch (Exception ignored) {}
            return result;
        }
    }

    static JSONObject relayTaskToJob(JSONObject task) throws Exception {
        String action = task.optString("action", "").trim();
        JSONArray allowed = task.optJSONArray("allowed_actions");
        if (allowed != null && allowed.length() > 0 && !contains(allowed, action)) {
            throw new SecurityException("action_not_allowed: " + action);
        }
        JSONObject payload = task.optJSONObject("payload");
        if (payload == null) payload = new JSONObject();

        JSONArray steps = new JSONArray();
        if ("batch".equals(action)) {
            JSONArray raw = payload.optJSONArray("steps");
            if (raw == null || raw.length() == 0) {
                throw new IllegalArgumentException("batch_needs_steps");
            }
            if (raw.length() > 20) throw new IllegalArgumentException("batch_too_many_steps");
            int snapshots = 0;
            for (int i = 0; i < raw.length(); i++) {
                JSONObject item = raw.getJSONObject(i);
                String stepAction = item.optString("action", "").trim();
                if ("batch".equals(stepAction)) {
                    throw new SecurityException("nested_batch_not_allowed");
                }
                if (allowed != null && allowed.length() > 0
                        && !contains(allowed, stepAction)) {
                    throw new SecurityException("action_not_allowed: " + stepAction);
                }
                if ("snapshot".equals(stepAction)) snapshots++;
                JSONObject stepPayload = item.optJSONObject("payload");
                steps.put(stepFor(stepAction,
                        stepPayload == null ? new JSONObject() : stepPayload));
            }
            if (snapshots > 2) throw new IllegalArgumentException("batch_too_many_snapshots");
        } else {
            steps.put(stepFor(action, payload));
        }

        JSONObject job = new JSONObject();
        job.put("id", task.optString("id", ""));
        String targetPkg = task.optString("target_package", "").trim();
        if (targetPkg.isEmpty()) targetPkg = task.optString("target_pkg", "").trim();
        if (!targetPkg.isEmpty()) job.put("target_pkg", targetPkg);
        long expires = task.optLong("expires_at", 0);
        if (expires > 0) {
            job.put("expires_at", expires < 10_000_000_000L ? expires * 1000L : expires);
        }
        job.put("steps", steps);
        return job;
    }

    /** 릴레이 액션 1개를 내부 step으로 변환하며 위험 가드를 적용한다. */
    static JSONObject stepFor(String action, JSONObject payload) throws Exception {
        JSONObject step = new JSONObject();
        switch (action) {
            case "snapshot":
                step.put("action", "snapshot");
                break;
            case "tap": {
                if (payload.optBoolean("is_password", false)) {
                    throw new SecurityException("danger_blocked_password_field");
                }
                String label = firstNonEmpty(payload,
                        "label", "text", "target", "content_description");
                if (!label.isEmpty() && HandService.isDangerous(label)) {
                    throw new SecurityException("danger_guard: " + label);
                }
                if (!label.isEmpty()) {
                    step.put("action", "tap_text");
                    step.put("text", label);
                    step.put("exact", payload.optBoolean("exact", false));
                } else if (payload.has("x") && payload.has("y")) {
                    step.put("action", "tap_xy");
                    step.put("x", payload.getInt("x"));
                    step.put("y", payload.getInt("y"));
                } else {
                    throw new IllegalArgumentException("tap_payload_needs_label_or_xy");
                }
                break;
            }
            case "type": {
                if (payload.optBoolean("is_password", false)) {
                    throw new SecurityException("danger_blocked_password_field");
                }
                String value = payload.has("value") ? payload.optString("value", "")
                        : payload.optString("text_to_type", "");
                boolean clear = payload.optBoolean("clear", false);
                if (value.isEmpty() && !clear) {
                    throw new IllegalArgumentException("type_payload_needs_value");
                }
                if (value.length() > 2000) {
                    throw new IllegalArgumentException("value_too_long");
                }
                String target = firstNonEmpty(payload,
                        "target", "label", "content_description", "hint");
                if (!target.isEmpty() && HandService.isDangerous(target)) {
                    throw new SecurityException("danger_guard: " + target);
                }
                step.put("action", "type_text");
                step.put("value", value);
                step.put("target", target);
                step.put("clear", clear);
                break;
            }
            case "scroll": {
                String direction = payload.optString("direction", "down").trim();
                step.put("action", "scroll");
                step.put("direction", direction.isEmpty() ? "down" : direction);
                step.put("target", firstNonEmpty(payload, "target", "label"));
                break;
            }
            case "wait":
                step.put("action", "wait");
                step.put("ms", Math.min(Math.max(payload.optLong("ms", 1000), 0), MAX_WAIT_MS));
                break;
            case "wait_text": {
                String text = payload.optString("text", "").trim();
                if (text.isEmpty()) throw new IllegalArgumentException("wait_text_needs_text");
                step.put("action", "wait_text");
                step.put("text", text);
                step.put("timeout_ms",
                        Math.min(Math.max(payload.optLong("timeout_ms", 5000), 0), 30_000));
                break;
            }
            case "back":
                step.put("action", "back");
                break;
            case "home":
                step.put("action", "home");
                break;
            case "open_app": {
                String pkg = firstNonEmpty(payload, "package", "pkg", "target_package");
                if (!pkg.matches("[A-Za-z][A-Za-z0-9_]*(\\.[A-Za-z][A-Za-z0-9_]*)+")) {
                    throw new IllegalArgumentException("bad_package: " + pkg);
                }
                step.put("action", "open_app");
                step.put("pkg", pkg);
                break;
            }
            case "deep_link": {
                String uri = firstNonEmpty(payload, "uri", "url");
                if (uri.isEmpty() || uri.length() > 2048) {
                    throw new IllegalArgumentException("bad_uri");
                }
                step.put("action", "deep_link");
                step.put("uri", uri);
                break;
            }
            case "wifi_on": case "wifi_off": case "bluetooth_on": case "bluetooth_off":
            case "dnd_on": case "dnd_off": case "flashlight_on": case "flashlight_off":
                step.put("action", action);
                break;
            case "volume_set": case "brightness_set": {
                int pct = payload.optInt("percent", -1);
                if (pct < 0 || pct > 100) throw new IllegalArgumentException("bad_percent");
                step.put("action", action);
                step.put("percent", pct);
                break;
            }
            case "youtube_play": {
                String query = payload.optString("query", "").trim();
                String url = payload.optString("url", "").trim();
                String videoId = payload.optString("video_id", "").trim();
                if (query.isEmpty() && url.isEmpty() && videoId.isEmpty()) {
                    throw new IllegalArgumentException("youtube_needs_query_or_url");
                }
                step.put("action", action);
                step.put("query", query);
                step.put("url", url);
                step.put("video_id", videoId);
                break;
            }
            case "notify": {
                String text = payload.optString("text", "").trim();
                if (text.isEmpty()) throw new IllegalArgumentException("notify_needs_text");
                step.put("action", action);
                step.put("text", text);
                break;
            }
            case "checkpoint": {
                step.put("action", action);
                step.put("question", payload.optString("question", ""));
                step.put("timeout_seconds", Math.min(Math.max(
                        payload.optLong("timeout_seconds", 120), 5), 600));
                String onTimeout = payload.optString("on_timeout", "stop_and_report");
                if (!onTimeout.equals("stop_and_report") && !onTimeout.equals("continue")) {
                    throw new IllegalArgumentException("bad_on_timeout");
                }
                step.put("on_timeout", onTimeout);
                break;
            }
            default:
                throw new SecurityException("action_not_allowed_stage1: " + action);
        }
        return step;
    }

    private static boolean contains(JSONArray arr, String value) {
        for (int i = 0; i < arr.length(); i++) {
            if (value.equals(arr.optString(i, ""))) return true;
        }
        return false;
    }

    private static String firstNonEmpty(JSONObject obj, String... keys) {
        for (String key : keys) {
            String v = obj.optString(key, "").trim();
            if (!v.isEmpty()) return v;
        }
        return "";
    }

    static JSONObject execute(JSONObject job, StopCheck stop) {
        return execute(null, job, stop);
    }

    static JSONObject execute(Context ctx, JSONObject job, StopCheck stop) {
        JSONObject result = new JSONObject();
        JSONArray stepResults = new JSONArray();
        try {
            result.put("job_id", job.optString("id", ""));
            long expires = job.optLong("expires_at", 0);
            if (expires > 0 && System.currentTimeMillis() > expires) {
                throw new IllegalStateException("job_expired");
            }
            JSONArray steps = job.optJSONArray("steps");
            if (steps == null) {
                steps = new JSONArray().put(job);
            }
            if (steps.length() > MAX_STEPS) throw new IllegalArgumentException("too_many_steps");
            String targetPkg = job.optString("target_pkg", "").trim();

            HandService hand = HandService.instance;
            // 시스템 액션만인 고정 루틴은 접근성 없이도 돈다.
            boolean needsHand = false;
            for (int i = 0; i < steps.length(); i++) {
                String a = steps.getJSONObject(i).optString("action", "");
                if (!isSystemAction(a) && !"wait".equals(a) && !"checkpoint".equals(a)) {
                    needsHand = true;
                }
            }
            if (hand == null && needsHand) {
                throw new IllegalStateException("accessibility_off");
            }

            for (int i = 0; i < steps.length(); i++) {
                if (stop.stopped()) throw new IllegalStateException("stopped_by_user");
                JSONObject step = steps.getJSONObject(i);
                String action = step.optString("action", "");
                guard(ctx, hand, targetPkg, action, step);
                long stepStartedAt = System.currentTimeMillis();
                JSONObject r = runStep(ctx, hand, action, step, stop, job.optString("routine_id", ""));
                r.put("action", action);
                r.put("elapsed_ms", System.currentTimeMillis() - stepStartedAt);
                stepResults.put(r);
                long settleMs = settleMs(action);
                if (settleMs > 0 && i < steps.length() - 1) {
                    Thread.sleep(settleMs);
                }
            }
            result.put("ok", true);
        } catch (Exception e) {
            try {
                result.put("ok", false);
                result.put("error", e.getClass().getSimpleName() + ": " + e.getMessage());
            } catch (Exception ignored) {}
        }
        try {
            result.put("steps", stepResults);
            HandService hand = HandService.instance;
            result.put("current_pkg", hand == null ? JSONObject.NULL : hand.currentPackage());
        } catch (Exception ignored) {}
        return result;
    }

    /** 단계 사이 고정 대기는 화면 전환이 실제로 필요한 액션에만 짧게 둔다. */
    private static long settleMs(String action) {
        switch (action) {
            case "wait": case "wait_text": case "snapshot": case "checkpoint":
            case "volume_set": case "brightness_set": case "notify":
            case "flashlight_on": case "flashlight_off": case "youtube_play":
            case "dnd_on": case "dnd_off":
                return 0;
            case "tap_text": case "tap_xy": case "type_text": case "scroll":
                return 180;
            default:
                return 250;
        }
    }

    static boolean isSystemAction(String action) {
        switch (action) {
            case "wifi_on": case "wifi_off": case "bluetooth_on": case "bluetooth_off":
            case "dnd_on": case "dnd_off": case "volume_set": case "brightness_set":
            case "flashlight_on": case "flashlight_off": case "youtube_play":
            case "notify":
                return true;
            default:
                return false;
        }
    }

    private static void guard(Context ctx, HandService hand, String targetPkg, String action, JSONObject step) {
        if (hand != null && InstallMode.active(ctx)) {
            // 설치 모드: 입력/좌표 탭 금지, 탭은 정확한 허용 라벨만.
            if ("type_text".equals(action) || "tap_xy".equals(action)) {
                throw new SecurityException("install_mode_action_blocked: " + action);
            }
            if ("tap_text".equals(action) && !InstallMode.tapLabelAllowed(step.optString("text", ""))) {
                throw new SecurityException("install_mode_tap_not_allowed: " + step.optString("text", ""));
            }
            String cur = hand.currentPackage();
            if (("snapshot".equals(action) || "wait_text".equals(action)
                    || "tap_text".equals(action) || "back".equals(action))
                    && InstallMode.packageAllowed(cur)) {
                return;  // 허용 전이 안에서는 창 가드 완화
            }
            if ("snapshot".equals(action) && !InstallMode.packageAllowed(cur)) {
                return;  // runStep에서 패키지만 보고하고 멈춘다
            }
        }
        if (targetPkg.isEmpty() || hand == null) return;
        if (isSystemAction(action) || "checkpoint".equals(action)) return;
        if ("wait".equals(action)) return;
        if ("deep_link".equals(action)) return; // 링크가 여는 앱은 도착 후 단계에서 가드
        if ("open_app".equals(action)) {
            String pkg = step.optString("pkg", "");
            if (!targetPkg.equals(pkg)) {
                throw new SecurityException("guard_mismatch: open_app " + pkg + " != target " + targetPkg);
            }
            return; // 아직 target이 전경이 아니어도 여는 단계는 허용
        }
        String cur = hand.currentPackage();
        if (!targetPkg.equals(cur)) {
            throw new SecurityException("guard_mismatch: current=" + cur + " target=" + targetPkg);
        }
    }

    private static JSONObject runStep(Context ctx, HandService hand, String action,
                                      JSONObject step, StopCheck stop, String routineId)
            throws Exception {
        if (isSystemAction(action)) {
            if (ctx == null) throw new IllegalStateException("system_action_needs_context");
            return SystemActions.run(ctx, action, step);
        }
        if ("checkpoint".equals(action)) {
            return checkpoint(ctx, hand, step, stop, routineId);
        }
        switch (action) {
            case "snapshot":
                if (InstallMode.active(ctx)) {
                    String cur = hand.currentPackage();
                    if (!InstallMode.packageAllowed(cur)) {
                        JSONObject out = new JSONObject();
                        out.put("ok", false);
                        out.put("mode", "summary");
                        out.put("pkg", cur == null ? JSONObject.NULL : cur);
                        out.put("nodes", new JSONArray());
                        out.put("error", "install_mode_outside_allowlist");
                        out.put("install_mode_remaining_ms", InstallMode.remainingMs(ctx));
                        return out;
                    }
                    InstallMode.consumeSnapshot(ctx);
                    JSONObject summary = hand.snapshotSummary();
                    summary.put("ok", true);
                    summary.put("install_mode", true);
                    summary.put("install_mode_remaining_ms", InstallMode.remainingMs(ctx));
                    summary.put("install_mode_snapshots_used", InstallMode.snapshotsUsed(ctx));
                    return summary;
                }
                return hand.snapshot();
            case "tap_text":
                return hand.tapText(step.optString("text", ""), step.optBoolean("exact", false));
            case "tap_xy":
                return hand.tapXy(step.getInt("x"), step.getInt("y"));
            case "type_text":
                return hand.typeText(step.optString("value", ""),
                        step.optString("target", ""), step.optBoolean("clear", false));
            case "scroll":
                return hand.scroll(step.optString("direction", "down"),
                        step.optString("target", ""));
            case "deep_link":
                return hand.deepLink(step.optString("uri", ""));
            case "back":
                return ok(hand.global(AccessibilityService.GLOBAL_ACTION_BACK));
            case "home":
                return ok(hand.global(AccessibilityService.GLOBAL_ACTION_HOME));
            case "open_app":
                return hand.openApp(step.optString("pkg", ""));
            case "wait": {
                long ms = Math.min(Math.max(step.optLong("ms", 1000), 0), MAX_WAIT_MS);
                sleepInterruptible(ms, stop);
                return ok(true).put("waited_ms", ms);
            }
            case "wait_text": {
                String text = step.optString("text", "");
                long timeout = Math.min(Math.max(step.optLong("timeout_ms", 5000), 0), 30_000);
                long deadline = System.currentTimeMillis() + timeout;
                while (System.currentTimeMillis() < deadline) {
                    if (stop.stopped()) throw new IllegalStateException("stopped_by_user");
                    if (hand.hasText(text)) return ok(true).put("found", text);
                    Thread.sleep(250);
                }
                throw new IllegalStateException("wait_text_timeout: " + text);
            }
            default:
                throw new IllegalArgumentException("unknown_action: " + action);
        }
    }

    /**
     * 체크포인트: snapshot을 릴레이에 올리고 Muse 판단을 기다린다.
     * continue=다음 단계, branch=대체 단계 실행, stop/ask_user=중단+보고.
     * 응답 없으면 on_timeout 정책(기본 stop_and_report).
     */
    private static JSONObject checkpoint(Context ctx, HandService hand, JSONObject step,
                                         StopCheck stop, String routineId) throws Exception {
        String question = step.optString("question", "");
        long timeoutSec = step.optLong("timeout_seconds", 120);
        String onTimeout = step.optString("on_timeout", "stop_and_report");
        JSONObject out = new JSONObject();
        out.put("question", question);
        if (ctx == null || !Config.configured(ctx)) {
            out.put("decision", "no_relay_" + onTimeout);
            if ("continue".equals(onTimeout)) return out.put("ok", true);
            throw new IllegalStateException("checkpoint_no_relay_stop");
        }
        RelayClient client = new RelayClient(Config.relayUrl(ctx), Config.deviceToken(ctx));
        JSONObject snapshot = hand == null ? null : (InstallMode.active(ctx) ? hand.snapshotSummary() : hand.snapshot());
        String cpId = client.postCheckpoint(routineId, question, snapshot);
        out.put("checkpoint_id", cpId);
        long deadline = System.currentTimeMillis() + timeoutSec * 1000L;
        while (System.currentTimeMillis() < deadline) {
            if (stop.stopped()) throw new IllegalStateException("stopped_by_user");
            JSONObject got = client.pollCheckpoint(cpId);
            if (got != null && "decided".equals(got.optString("status", ""))) {
                String decision = got.optString("decision", "stop");
                out.put("decision", decision);
                if ("continue".equals(decision)) return out.put("ok", true);
                if ("branch".equals(decision)) {
                    JSONArray branch = got.optJSONArray("branch_steps");
                    if (branch == null || branch.length() == 0) {
                        throw new IllegalStateException("checkpoint_branch_empty");
                    }
                    JSONArray steps = new JSONArray();
                    for (int i = 0; i < branch.length(); i++) {
                        JSONObject st = branch.getJSONObject(i);
                        JSONObject p = st.optJSONObject("payload");
                        steps.put(stepFor(st.optString("action", ""),
                                p == null ? new JSONObject() : p));
                    }
                    JSONObject job = new JSONObject();
                    job.put("id", "checkpoint-branch:" + cpId);
                    job.put("steps", steps);
                    job.put("routine_id", routineId);
                    JSONObject branchResult = execute(ctx, job, stop);
                    out.put("branch_result", branchResult);
                    if (!branchResult.optBoolean("ok", false)) {
                        throw new IllegalStateException("checkpoint_branch_failed: "
                                + branchResult.optString("error", ""));
                    }
                    return out.put("ok", true);
                }
                throw new IllegalStateException("checkpoint_" + decision);
            }
            Thread.sleep(800);
        }
        out.put("decision", "timeout_" + onTimeout);
        if ("continue".equals(onTimeout)) return out.put("ok", true);
        throw new IllegalStateException("checkpoint_timeout_stop");
    }

    private static JSONObject ok(boolean v) throws Exception {
        JSONObject o = new JSONObject();
        o.put("ok", v);
        if (!v) throw new IllegalStateException("action_failed");
        return o;
    }

    private static void sleepInterruptible(long ms, StopCheck stop) throws Exception {
        long deadline = System.currentTimeMillis() + ms;
        while (System.currentTimeMillis() < deadline) {
            if (stop.stopped()) throw new IllegalStateException("stopped_by_user");
            Thread.sleep(Math.min(200, deadline - System.currentTimeMillis()));
        }
    }
}
