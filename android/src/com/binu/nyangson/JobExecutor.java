package com.binu.nyangson;

import android.accessibilityservice.AccessibilityService;

import org.json.JSONArray;
import org.json.JSONObject;

/**
 * 릴레이 task 실행. 릴레이 규약은 단계1 단일 액션뿐이다:
 * {"id":"...", "action":"snapshot|tap", "payload":{...},
 *  "target_package":"com.example"(선택), "allowed_actions":[...],
 *  "expires_at":epoch_seconds}
 * payload.steps 같은 다단계 봉투는 릴레이가 검증하지 않으므로 받지 않는다.
 * APK가 단일 action을 내부 steps 1개로 변환해서 실행한다:
 *   snapshot                 -> steps[{action:snapshot}]
 *   tap + payload.label/text/target/content_description
 *                            -> steps[{action:tap_text, text, exact}]
 *   tap + payload.x/y        -> steps[{action:tap_xy, x, y}]
 * 창 가드: target_package가 있으면 현재 앱이 일치해야 한다. 어긋나면 즉시 중단.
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
        try {
            return execute(relayTaskToJob(task), stop);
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

        JSONObject step = new JSONObject();
        if ("snapshot".equals(action)) {
            step.put("action", "snapshot");
        } else if ("tap".equals(action)) {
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
                throw new IllegalArgumentException(
                        "tap_payload_needs_label_or_xy");
            }
        } else {
            // back/home/open_app/wait 등 내부 액션은 릴레이로 받지 않는다(단계1).
            throw new SecurityException("action_not_allowed_stage1: " + action);
        }

        JSONObject job = new JSONObject();
        job.put("id", task.optString("id", ""));
        String targetPkg = task.optString("target_package", "").trim();
        if (targetPkg.isEmpty()) targetPkg = task.optString("target_pkg", "").trim();
        if (!targetPkg.isEmpty()) job.put("target_pkg", targetPkg);
        long expires = task.optLong("expires_at", 0);
        if (expires > 0) {
            // 릴레이는 epoch 초, 내부 job은 epoch ms. 이미 ms면 그대로 둔다.
            job.put("expires_at", expires < 10_000_000_000L ? expires * 1000L : expires);
        }
        job.put("steps", new JSONArray().put(step));
        return job;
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
            if (hand == null) throw new IllegalStateException("accessibility_off");

            for (int i = 0; i < steps.length(); i++) {
                if (stop.stopped()) throw new IllegalStateException("stopped_by_user");
                JSONObject step = steps.getJSONObject(i);
                String action = step.optString("action", "");
                guard(hand, targetPkg, action, step);
                JSONObject r = runStep(hand, action, step, stop);
                r.put("action", action);
                stepResults.put(r);
                if (!"wait".equals(action) && !"wait_text".equals(action)) {
                    Thread.sleep(350); // 화면 전환 여유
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

    private static void guard(HandService hand, String targetPkg, String action, JSONObject step) {
        if (targetPkg.isEmpty()) return;
        if ("wait".equals(action)) return;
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

    private static JSONObject runStep(HandService hand, String action, JSONObject step, StopCheck stop)
            throws Exception {
        switch (action) {
            case "snapshot":
                return hand.snapshot();
            case "tap_text":
                return hand.tapText(step.optString("text", ""), step.optBoolean("exact", false));
            case "tap_xy":
                return hand.tapXy(step.getInt("x"), step.getInt("y"));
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
