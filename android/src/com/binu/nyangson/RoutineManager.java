package com.binu.nyangson;

import android.content.Context;

import org.json.JSONArray;
import org.json.JSONObject;

/** routine_* 작업 처리 + 루틴 실행. 작성은 Muse, 실행은 폰, 판단은 체크포인트. */
final class RoutineManager {
    private RoutineManager() {}

    static JSONObject handleTask(Context ctx, JSONObject task) {
        JSONObject result = new JSONObject();
        try {
            result.put("job_id", task.optString("id", ""));
            String action = task.optString("action", "");
            JSONObject payload = task.optJSONObject("payload");
            if (payload == null) payload = new JSONObject();
            switch (action) {
                case "routine_create": {
                    JSONObject routine = payload.optJSONObject("routine");
                    if (routine == null) throw new IllegalArgumentException("routine_required");
                    validate(routine);
                    if (!routine.has("enabled")) routine.put("enabled", true);
                    RoutineStore.upsert(ctx, routine);
                    RoutineScheduler.schedule(ctx, routine);
                    JSONObject stored = RoutineStore.find(ctx, routine.optString("id", ""));
                    result.put("routine", stored == null ? routine : stored);
                    break;
                }
                case "routine_list":
                    result.put("routines", RoutineStore.all(ctx));
                    result.put("audit", RoutineStore.audit(ctx));
                    break;
                case "routine_delete": {
                    String id = payload.optString("id", "");
                    RoutineScheduler.cancel(ctx, id);
                    result.put("deleted", RoutineStore.delete(ctx, id));
                    break;
                }
                case "routine_set_enabled": {
                    String id = payload.optString("id", "");
                    boolean enabled = payload.optBoolean("enabled", true);
                    boolean found = RoutineStore.setEnabled(ctx, id, enabled);
                    if (found) {
                        JSONObject r = RoutineStore.find(ctx, id);
                        if (r != null) RoutineScheduler.schedule(ctx, r);
                    }
                    result.put("found", found);
                    result.put("enabled", enabled);
                    break;
                }
                case "routine_run": {
                    String id = payload.optString("id", "");
                    JSONObject r = RoutineStore.find(ctx, id);
                    if (r == null) throw new IllegalStateException("routine_not_found: " + id);
                    JSONObject run = runRoutine(ctx, r, () -> false);
                    result.put("run", run);
                    if (!run.optBoolean("ok", false)) {
                        result.put("ok", false);
                        result.put("error", run.optString("error", "routine_failed"));
                        return result;
                    }
                    break;
                }
                default:
                    throw new IllegalArgumentException("unknown_routine_action: " + action);
            }
            result.put("ok", true);
        } catch (Exception e) {
            try {
                result.put("ok", false);
                result.put("error", e.getClass().getSimpleName() + ": " + e.getMessage());
            } catch (Exception ignored) {}
        }
        return result;
    }

    /** 릴레이 검증과 같은 규칙을 폰에서도 다시 검사한다. */
    static void validate(JSONObject routine) throws Exception {
        String id = routine.optString("id", "");
        if (!id.matches("[A-Za-z0-9_-]{1,64}")) {
            throw new IllegalArgumentException("bad_routine_id");
        }
        if (routine.optString("name", "").trim().isEmpty()) {
            throw new IllegalArgumentException("bad_routine_name");
        }
        JSONObject trigger = routine.optJSONObject("trigger");
        if (trigger == null || !"time".equals(trigger.optString("type", ""))
                || !trigger.optString("time", "").matches("([01]\\d|2[0-3]):[0-5]\\d")) {
            throw new IllegalArgumentException("bad_trigger_time");
        }
        JSONArray steps = routine.optJSONArray("steps");
        if (steps == null || steps.length() < 1 || steps.length() > 20) {
            throw new IllegalArgumentException("bad_routine_steps");
        }
        for (int i = 0; i < steps.length(); i++) {
            JSONObject st = steps.getJSONObject(i);
            String a = st.optString("action", "");
            if ("batch".equals(a) || a.startsWith("routine_")
                    // page2 페어링/셸/화면 이동은 루틴으로 예약 실행하지 않는다.
                    || "adb_pair".equals(a) || "adb_shell".equals(a)
                    || "adb_grant_self".equals(a) || "booster_open".equals(a)) {
                throw new SecurityException("routine_action_not_allowed: " + a);
            }
            // 변환 단계에서 위험 가드가 다시 걸린다.
            JobExecutor.stepFor(a, st.optJSONObject("payload") == null
                    ? new JSONObject() : st.optJSONObject("payload"));
        }
    }

    static JSONObject runRoutine(Context ctx, JSONObject routine,
                                 JobExecutor.StopCheck stop) {
        String id = routine.optString("id", "");
        JSONObject result;
        try {
            JSONArray rawSteps = routine.optJSONArray("steps");
            JSONArray steps = new JSONArray();
            for (int i = 0; i < rawSteps.length(); i++) {
                JSONObject st = rawSteps.getJSONObject(i);
                JSONObject p = st.optJSONObject("payload");
                steps.put(JobExecutor.stepFor(st.optString("action", ""),
                        p == null ? new JSONObject() : p));
            }
            JSONObject job = new JSONObject();
            job.put("id", "routine:" + id + ":" + System.currentTimeMillis());
            job.put("steps", steps);
            job.put("routine_id", id);
            String target = routine.optString("target_package", "").trim();
            if (!target.isEmpty()) job.put("target_pkg", target);
            result = JobExecutor.execute(ctx, job, stop);
        } catch (Exception e) {
            result = new JSONObject();
            try {
                result.put("ok", false);
                result.put("error", e.getClass().getSimpleName() + ": " + e.getMessage());
            } catch (Exception ignored) {}
        }
        RoutineStore.markRun(ctx, id, result.optBoolean("ok", false),
                result.optBoolean("ok", false) ? "ok" : result.optString("error", ""));
        return result;
    }

    /** 예시 루틴: 아침 8시 와이파이 끄기 (A등급 고정). */
    static JSONObject exampleWifiOff() throws Exception {
        return new JSONObject()
                .put("id", "morning-wifi-off")
                .put("name", "아침 8시 와이파이 끄기")
                .put("enabled", true)
                .put("trigger", new JSONObject().put("type", "time")
                        .put("time", "08:00").put("days", new JSONArray()))
                .put("missed_policy", "skip")
                .put("steps", new JSONArray().put(new JSONObject()
                        .put("action", "wifi_off").put("payload", new JSONObject())));
    }

    /** 예시 루틴: 아침 9시 오늘자 뉴스공장 틀기 (B등급 체크포인트). */
    static JSONObject exampleNewsFactory() throws Exception {
        return new JSONObject()
                .put("id", "morning-news-factory")
                .put("name", "아침 9시 오늘자 뉴스공장 틀기")
                .put("enabled", true)
                .put("trigger", new JSONObject().put("type", "time")
                        .put("time", "09:00").put("days", new JSONArray()))
                .put("missed_policy", "skip")
                .put("steps", new JSONArray()
                        .put(new JSONObject().put("action", "volume_set")
                                .put("payload", new JSONObject().put("percent", 40)))
                        .put(new JSONObject().put("action", "youtube_play")
                                .put("payload", new JSONObject()
                                        .put("query", "오늘자 뉴스공장")))
                        .put(new JSONObject().put("action", "checkpoint")
                                .put("payload", new JSONObject()
                                        .put("question",
                                                "뉴스공장 재생이 시작됐는지, 광고/로그인 화면이면 어떻게 할지 판단")
                                        // 재생은 이미 시작됐으니 판단이 늦어도
                                        // 루틴/릴레이를 오래 붙잡지 않는다.
                                        .put("timeout_seconds", 25)
                                        .put("on_timeout", "continue"))));
    }
}
