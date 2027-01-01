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
 * batch는 payload.steps(최대 50, 중첩 금지, snapshot 최대 2)를 단계마다 검증해 받는다.
 * 속도: 단계마다 expect_text/expect_package를 이벤트로 기다리고(고정 대기 없음),
 * 결과에 최종 관찰(observe=diff/compact/touchable/full/none)을 같은 응답에 실어
 * act→observe 왕복을 없앤다. if_package 단계는 창이 다르면 건너뛴다.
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
        // 릴레이 allowed_actions는 아는 액션 카탈로그일 뿐 게이트가 아니다.
        // 옛 릴레이 목록에 없는 새 액션도 폰이 구현했으면 실행하고,
        // 최종 판정은 아래 stepFor 스위치(없는 액션 거부)가 한다.
        JSONObject payload = task.optJSONObject("payload");
        if (payload == null) payload = new JSONObject();

        JSONArray steps = new JSONArray();
        if ("batch".equals(action) || "program_run".equals(action)) {
            JSONArray raw = payload.optJSONArray("steps");
            if (raw == null || raw.length() == 0) {
                throw new IllegalArgumentException("batch_needs_steps");
            }
            if (raw.length() > 50) throw new IllegalArgumentException("batch_too_many_steps");
            int snapshots = 0;
            int screenshots = 0;
            int listens = 0;
            int cameras = 0;
            for (int i = 0; i < raw.length(); i++) {
                JSONObject item = raw.getJSONObject(i);
                String stepAction = item.optString("action", "").trim();
                if ("batch".equals(stepAction) || "program_run".equals(stepAction)
                        || stepAction.startsWith("routine_")
                        || stepAction.startsWith("file_")
                        || stepAction.startsWith("adb_")
                        || ("program_run".equals(action)
                        && ("screenshot".equals(stepAction)
                        || "audio_listen".equals(stepAction)
                        || "camera_capture".equals(stepAction)))) {
                    throw new SecurityException("program_action_not_allowed: " + stepAction);
                }
                if ("snapshot".equals(stepAction)) snapshots++;
                if ("screenshot".equals(stepAction)) screenshots++;
                if ("audio_listen".equals(stepAction)) listens++;
                if ("camera_capture".equals(stepAction)) cameras++;
                JSONObject stepPayload = item.optJSONObject("payload");
                if (stepPayload == null) {
                    // 평평한 원큐 단계({action, text, step_id, when_*})도
                    // 받는다: action/서명 필드를 뺀 나머지가 payload다.
                    stepPayload = new JSONObject();
                    java.util.Iterator<String> keys = item.keys();
                    while (keys.hasNext()) {
                        String k = keys.next();
                        if (k.equals("action") || k.equals("step_id")
                                || k.equals("when_package")
                                || k.equals("when_text")
                                || k.equals("on_error")) continue;
                        stepPayload.put(k, item.get(k));
                    }
                    if ("tap_text".equals(stepAction)) {
                        stepAction = "tap";
                        if (!stepPayload.has("label")
                                && stepPayload.has("text")) {
                            stepPayload.put("label",
                                    stepPayload.get("text"));
                            stepPayload.remove("text");
                        }
                    } else if ("type".equals(stepAction)
                            && !stepPayload.has("value")
                            && stepPayload.has("text")) {
                        stepPayload.put("value", stepPayload.get("text"));
                        stepPayload.remove("text");
                    } else if ("snapshot".equals(stepAction)
                            && !stepPayload.has("mode")
                            && stepPayload.has("observe")) {
                        stepPayload.put("mode", stepPayload.get("observe"));
                        stepPayload.remove("observe");
                    }
                } else {
                    stepPayload = new JSONObject(stepPayload.toString());
                }
                if (!stepPayload.has("on_error")) {
                    String stepOnError = item.optString("on_error", "").trim();
                    if (!stepOnError.isEmpty()) {
                        stepPayload.put("on_error", stepOnError);
                    }
                }
                if (!stepPayload.has("step_id")) {
                    String stepId = optStringOrEmpty(item, "step_id");
                    if (!stepId.isEmpty()) {
                        stepPayload.put("step_id", stepId);
                    }
                }
                // 중간진입 서명 정식 위치는 단계 최상위다. 릴레이가
                // payload로 정규화하지만, 옛 릴레이/직접 제출도 받게
                // 최상위 fallback을 둔다.
                if (!stepPayload.has("when_package")) {
                    String whenPkg = optStringOrEmpty(item, "when_package");
                    if (!whenPkg.isEmpty()) {
                        stepPayload.put("when_package", whenPkg);
                    }
                }
                if (!stepPayload.has("when_text")
                        && item.has("when_text")
                        && !item.isNull("when_text")) {
                    stepPayload.put("when_text", item.get("when_text"));
                }
                steps.put(stepFor(stepAction, stepPayload));
            }
            if (snapshots > 2) throw new IllegalArgumentException("batch_too_many_snapshots");
            if (screenshots > 1) throw new IllegalArgumentException("batch_too_many_screenshots");
            if (listens > 1) throw new IllegalArgumentException("batch_too_many_audio_listen");
            if (cameras > 1) throw new IllegalArgumentException("batch_too_many_camera_capture");
        } else {
            steps.put(stepFor(action, payload));
        }

        JSONObject job = new JSONObject();
        job.put("id", task.optString("id", ""));
        String targetPkg = optStringOrEmpty(task, "target_package");
        if (targetPkg.isEmpty()) targetPkg = optStringOrEmpty(task, "target_pkg");
        if (!targetPkg.isEmpty()) job.put("target_pkg", targetPkg);
        String observe = optStringOrEmpty(payload, "observe");
        if (observe.isEmpty()) observe = optStringOrEmpty(task, "observe");
        if (!observe.isEmpty()) {
            if (!observe.equals("none") && !observe.equals("diff")
                    && !observe.equals("compact") && !observe.equals("touchable")
                    && !observe.equals("full") && !observe.equals("summary")) {
                throw new IllegalArgumentException("bad_observe: " + observe);
            }
            job.put("observe", observe);
        } else if ("program_run".equals(action)) {
            // 눈감고 귀열고: 정상 경로에서는 화면을 보내지 않는다.
            job.put("observe", "none");
        } else if ("batch".equals(action)) {
            job.put("observe", "diff");
        } else if (action.equals("tap") || action.equals("type")
                || action.equals("search") || action.equals("tap_best")
                || action.equals("scroll_find_tap") || action.equals("scroll_find")
                || action.equals("scroll_find_toggle")
                || action.equals("scroll")) {
            job.put("observe", "compact");
        }
        long expires = task.optLong("expires_at", 0);
        if (expires > 0) {
            job.put("expires_at", expires < 10_000_000_000L ? expires * 1000L : expires);
        }
        job.put("steps", steps);
        if ("batch".equals(action)) {
            // batch 원큐도 중간진입: 폰이 현재 화면 서명으로 step을
            // 판단해 가장 늦은 섹션에서 합류한다.
            if (payload.has("start_at_step") && !payload.isNull("start_at_step")) {
                job.put("start_at_step", payload.get("start_at_step"));
            }
            if (payload.has("resume_auto") && !payload.isNull("resume_auto")) {
                job.put("resume_auto", payload.optBoolean("resume_auto", false));
            }
        }
        if ("program_run".equals(action)) {
            job.put("program_id", payload.optString("program_id", "program"));
            job.put("routine_id", "program:" + payload.optString("program_id", "program"));
            // resume_auto/start_at_step 정식 위치는 program 루트,
            // 릴레이가 task payload로 정규화한다. payload에 없으면
            // program 루트를 fallback으로 본다.
            JSONObject progObj = payload.optJSONObject("program");
            if (payload.has("start_at_step") && !payload.isNull("start_at_step")) {
                job.put("start_at_step", payload.get("start_at_step"));
            } else if (progObj != null && progObj.has("start_at_step")
                    && !progObj.isNull("start_at_step")) {
                job.put("start_at_step", progObj.get("start_at_step"));
            }
            if (payload.has("resume_auto") && !payload.isNull("resume_auto")) {
                job.put("resume_auto", payload.optBoolean("resume_auto", false));
            } else if (progObj != null && progObj.has("resume_auto")
                    && !progObj.isNull("resume_auto")) {
                job.put("resume_auto", progObj.optBoolean("resume_auto", false));
            }
        }
        return job;
    }

    /** 릴레이 액션 1개를 내부 step으로 변환하며 위험 가드를 적용한다. */
    static JSONObject stepFor(String action, JSONObject payload) throws Exception {
        // 기본 빌드에는 부스터 코드가 없다. 변환 단계에서 바로 거부한다.
        if (Security.isBoosterAction(action) && !BoosterBridge.INCLUDED) {
            throw new SecurityException("booster_not_included: " + action);
        }
        JSONObject step = new JSONObject();
        switch (action) {
            case "snapshot": {
                step.put("action", "snapshot");
                String mode = payload.optString("mode", "full").trim();
                if (!mode.equals("full") && !mode.equals("compact")
                        && !mode.equals("touchable") && !mode.equals("diff")
                        && !mode.equals("summary")) {
                    throw new IllegalArgumentException("bad_snapshot_mode: " + mode);
                }
                step.put("mode", mode);
                step.put("max_nodes", Math.min(Math.max(
                        payload.optInt("max_nodes", 0), 0), 300));
                break;
            }
            case "tap": {
                if (payload.optBoolean("is_password", false)) {
                    throw new SecurityException("danger_blocked_password_field");
                }
                String label = firstNonEmpty(payload,
                        "label", "text", "target", "content_description");
                if (!label.isEmpty() && HandService.isDangerous(label)) {
                    throw new SecurityException("danger_guard: " + label);
                }
                boolean userApprovedAllow =
                        payload.optBoolean("user_approved_allow", false);
                if (HandService.isPermissionOnlyThisTimeLabel(label)) {
                    // "이번만 허용"은 팝업이 다시 떠서 금지(2026-12-25).
                    throw new SecurityException(
                            "permission_only_this_time_forbidden: " + label);
                }
                if (userApprovedAllow) {
                    // 옛 호환 표시: 시스템 권한 창 허용 라벨 정확 일치
                    // 탭에만 붙을 수 있다. 좌표 탭·다른 라벨에 붙이면
                    // 변환 단계에서 거부한다(가드 우회 스위치 금지).
                    if (!HandService.isPermissionAllowLabel(label)
                            || payload.has("x") || payload.has("y")) {
                        throw new SecurityException(
                                "user_approved_allow_bad_label: " + label);
                    }
                }
                if (!label.isEmpty()) {
                    step.put("action", "tap_text");
                    step.put("text", label);
                    step.put("exact", userApprovedAllow
                            || HandService.isPermissionAllowLabel(label)
                            || payload.optBoolean("exact", false));
                    if (userApprovedAllow) {
                        step.put("user_approved_allow", true);
                    }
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
                step.put("submit", payload.optBoolean("submit", false));
                break;
            }
            case "search": {
                // 검색 한큐: 잔제 교체 입력 + IME 엔터 제출까지 한 단계.
                if (payload.optBoolean("is_password", false)) {
                    throw new SecurityException("danger_blocked_password_field");
                }
                String value = payload.has("value") ? payload.optString("value", "")
                        : payload.optString("query", "");
                if (value.isEmpty()) throw new IllegalArgumentException("search_needs_value");
                if (value.length() > 2000) throw new IllegalArgumentException("value_too_long");
                String target = firstNonEmpty(payload,
                        "target", "label", "content_description", "hint");
                if (!target.isEmpty() && HandService.isDangerous(target)) {
                    throw new SecurityException("danger_guard: " + target);
                }
                step.put("action", "search_text");
                step.put("value", value);
                step.put("target", target);
                break;
            }
            case "pick_and_tap": {
                String sort = payload.optString("sort", "score").trim().toLowerCase(java.util.Locale.ROOT);
                if (!sort.equals("score") && !sort.equals("lowest_price")
                        && !sort.equals("highest_price") && !sort.equals("first")) {
                    throw new IllegalArgumentException("bad_pick_sort: " + sort);
                }
                String targetBtn = payload.optString("target_button", "").trim();
                if (!targetBtn.isEmpty() && HandService.isDangerous(targetBtn)) {
                    throw new SecurityException("danger_guard: " + targetBtn);
                }
                step.put("action", action);
                step.put("sort", sort);
                if (!targetBtn.isEmpty()) step.put("target_button", targetBtn);
                step.put("dry_run", payload.optBoolean("dry_run", false));
                JSONArray reqKw = payload.optJSONArray("require_keywords");
                if (reqKw != null) step.put("require_keywords", reqKw);
                JSONArray excKw = payload.optJSONArray("exclude");
                if (excKw != null) step.put("exclude", excKw);
                JSONArray prefKw = payload.optJSONArray("prefer");
                if (prefKw != null) step.put("prefer", prefKw);
                break;
            }
            case "tap_best": case "scroll_find_tap":
            case "scroll_find": case "scroll_find_toggle": {
                String query = firstNonEmpty(payload, "query", "label", "text", "target");
                if (query.isEmpty()) throw new IllegalArgumentException("tap_best_needs_query");
                if (HandService.isDangerous(query)) {
                    throw new SecurityException("danger_guard: " + query);
                }
                step.put("action", action);
                step.put("query", query);
                // 긴 목록(앱 160개 등) 한 번 지정으로 도달: 기본 60, 상한 120.
                // 끝 도달은 폰이 화면 서명 불변으로 감지해 먼저 멈춘다.
                step.put("max_scrolls", Math.min(Math.max(
                        payload.optInt("max_scrolls", 60), 0), 120));
                step.put("direction", payload.optString("direction", "down"));
                String mode = payload.optString("mode", "").trim().toLowerCase();
                if (mode.isEmpty()) {
                    mode = "scroll_find".equals(action) ? "locate"
                            : "scroll_find_toggle".equals(action) ? "toggle"
                            : "tap";
                }
                if (!mode.equals("tap") && !mode.equals("locate")
                        && !mode.equals("toggle")) {
                    throw new IllegalArgumentException("bad_mode: " + mode);
                }
                step.put("mode", mode);
                step.put("both_ways", payload.optBoolean("both_ways", true));
                String state = firstNonEmpty(payload, "state", "desired_state")
                        .trim().toLowerCase();
                if (!state.isEmpty() && !state.equals("on")
                        && !state.equals("off")) {
                    throw new IllegalArgumentException("bad_state: " + state);
                }
                step.put("state", state);
                // 위치 기억(연습으로 빨라지기)은 기본 ON, memory=false로 끈다.
                step.put("memory", payload.optBoolean("memory", true));
                break;
            }
            case "wait_package": {
                String pkg = firstNonEmpty(payload, "package", "pkg", "target_package");
                if (!pkg.matches("[A-Za-z][A-Za-z0-9_]*(\\.[A-Za-z][A-Za-z0-9_]*)+")) {
                    throw new IllegalArgumentException("bad_package: " + pkg);
                }
                step.put("action", "wait_package");
                step.put("pkg", pkg);
                step.put("timeout_ms", Math.min(Math.max(
                        payload.optLong("timeout_ms", 5000), 0), 30_000));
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
                step.put("exact", payload.optBoolean("exact", false));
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
                if (!HandService.deepLinkAllowed(uri)) {
                    int colon = uri.indexOf(':');
                    throw new SecurityException("danger_blocked_scheme: "
                            + (colon > 0 ? uri.substring(0, colon) : "unknown"));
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
                // 허용 호스트/영상 ID만. 임의 URL 주입은 변환 단계에서 거부.
                String url = SystemActions.validatedYoutubeUrl(
                        payload.optString("url", ""),
                        payload.optString("video_id", ""));
                if (url == null) url = "";
                String videoId = "";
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
            case "media_play_pause": case "media_play": case "media_pause":
            case "media_next": case "media_previous": case "media_stop":
            case "media_fast_forward": case "media_rewind":
            case "media_volume_up": case "media_volume_down":
            case "media_volume_mute": case "media_shuffle_all":
                // 미디어 버튼은 payload가 필요 없다(text 요구 금지).
                step.put("action", action);
                break;
            case "booster_status":
                step.put("action", action);
                break;
            case "booster_open": {
                String screen = payload.optString("screen", "").trim();
                if (!screen.matches("device_info|developer|wireless_debug|vpn"
                        + "|tailscale_install|tailscale_app|tailscale_app_info")) {
                    throw new IllegalArgumentException("bad_booster_screen: " + screen);
                }
                step.put("action", action);
                step.put("screen", screen);
                break;
            }
            case "adb_pair": {
                String code = payload.optString("code", "").trim();
                if (!code.matches("\\d{6}")) {
                    throw new IllegalArgumentException("pair_code_must_be_6_digits");
                }
                step.put("action", action);
                step.put("code", code);
                int pairingPort = payload.optInt("pairing_port", -1);
                if (pairingPort > 0 && pairingPort < 65536) {
                    step.put("pairing_port", pairingPort);
                }
                break;
            }
            case "adb_connect": {
                step.put("action", action);
                int connectPort = payload.optInt("connect_port", -1);
                if (connectPort > 0 && connectPort < 65536) {
                    step.put("connect_port", connectPort);
                }
                break;
            }
            case "adb_grant_self":
            case "adb_fixed_5555": {
                step.put("action", action);
                step.put("on", payload.optBoolean("on", true));
                break;
            }
            case "wireless_debug_on": case "wireless_debug_off":
            case "tailscale_on": case "tailscale_off":
                step.put("action", action);
                break;
            case "adb_batch": {
                org.json.JSONArray cmds = payload.optJSONArray("commands");
                if (cmds == null || cmds.length() == 0 || cmds.length() > 50) {
                    throw new IllegalArgumentException("adb_batch_commands_1_to_50");
                }
                for (int i = 0; i < cmds.length(); i++) {
                    if (!BoosterBridge.shellAllowed(cmds.optString(i, ""))) {
                        throw new SecurityException("adb_shell_not_allowed: "
                                + cmds.optString(i, ""));
                    }
                }
                step.put("action", action);
                step.put("commands", cmds);
                break;
            }
            case "adb_one_cue": {
                org.json.JSONArray ops = payload.optJSONArray("ops");
                if (ops == null || ops.length() == 0 || ops.length() > 30) {
                    throw new IllegalArgumentException("adb_one_cue_ops_1_to_30");
                }
                step.put("action", action);
                step.put("ops", ops);
                break;
            }
            case "adb_shell": {
                String command = payload.optString("command", "").trim();
                if (!BoosterBridge.shellAllowed(command)) {
                    throw new SecurityException("adb_shell_not_allowed: " + command);
                }
                step.put("action", action);
                step.put("command", command);
                break;
            }
            case "file_list": {
                step.put("action", action);
                step.put("path", FileAccess.validateRelPath(
                        payload.optString("path", ""), true));
                break;
            }
            case "file_read": {
                String path = FileAccess.validateRelPath(
                        payload.optString("path", ""), false);
                FileAccess.validateReadableName(
                        path.substring(path.lastIndexOf('/') + 1));
                step.put("action", action);
                step.put("path", path);
                step.put("offset", Math.max(0, payload.optLong("offset", 0)));
                step.put("max_bytes", Math.min(Math.max(
                        payload.optLong("max_bytes", FileAccess.DEFAULT_READ_BYTES), 1),
                        FileAccess.MAX_READ_BYTES));
                break;
            }
            case "file_write": {
                String path = FileAccess.validateRelPath(
                        payload.optString("path", ""), false);
                FileAccess.validateReadableName(
                        path.substring(path.lastIndexOf('/') + 1));
                String text = payload.optString("text", "");
                if (text.getBytes(java.nio.charset.StandardCharsets.UTF_8).length
                        > FileAccess.MAX_READ_BYTES) {
                    throw new IllegalArgumentException("file_write_too_large");
                }
                step.put("action", action);
                step.put("path", path);
                step.put("text", text);
                step.put("overwrite", payload.optBoolean("overwrite", false));
                step.put("append", payload.optBoolean("append", false));
                break;
            }
            case "file_mkdir": case "file_delete": {
                String path = FileAccess.validateRelPath(
                        payload.optString("path", ""), false);
                if ("file_delete".equals(action)) {
                    FileAccess.validateReadableName(
                            path.substring(path.lastIndexOf('/') + 1));
                }
                step.put("action", action);
                step.put("path", path);
                break;
            }
            case "file_rename": {
                String path = FileAccess.validateRelPath(
                        payload.optString("path", ""), false);
                String newName = payload.optString("new_name", "").trim();
                if (newName.isEmpty() || newName.contains("/")
                        || newName.contains("\\")) {
                    throw new IllegalArgumentException("bad_file_new_name");
                }
                step.put("action", action);
                step.put("path", path);
                step.put("new_name", newName);
                break;
            }
            case "file_stat": {
                step.put("action", action);
                step.put("path", FileAccess.validateRelPath(
                        payload.optString("path", ""), false));
                step.put("sha256", payload.optBoolean("sha256", false));
                break;
            }
            case "screen_timeout_set": {
                int sec = payload.optInt("seconds", 0);
                if (sec < 15 || sec > 1800) {
                    throw new IllegalArgumentException("bad_screen_timeout_seconds");
                }
                step.put("action", action);
                step.put("seconds", sec);
                break;
            }
            case "settings_open": {
                String screen = payload.optString("screen", "").trim();
                if (!screen.matches("wifi|bluetooth|display|sound|location"
                        + "|airplane|data|hotspot|battery|apps|accessibility"
                        + "|date|language|nfc")) {
                    throw new SecurityException("settings_screen_not_allowed: " + screen);
                }
                step.put("action", action);
                step.put("screen", screen);
                break;
            }
            case "auto_rotate_on": case "auto_rotate_off":
            case "brightness_auto_on": case "brightness_auto_off":
            case "airplane_on": case "airplane_off":
            case "location_on": case "location_off":
            case "mobile_data_on": case "mobile_data_off":
            case "hotspot_on": case "hotspot_off":
            case "settings_status": case "screen_off":
                step.put("action", action);
                break;
            case "wol_wake": {
                String mac = payload.optString("mac", "").trim();
                if (!mac.matches("(?i)([0-9a-f]{2}[:-]){5}[0-9a-f]{2}|[0-9a-f]{12}")) {
                    throw new IllegalArgumentException("wol_bad_mac");
                }
                String broadcast = payload.optString("broadcast", "").trim();
                if (!broadcast.isEmpty()
                        && !broadcast.matches("(\\d{1,3}\\.){3}255")) {
                    throw new IllegalArgumentException("wol_bad_broadcast");
                }
                int port = payload.optInt("port", 9);
                if (port != 7 && port != 9) {
                    throw new IllegalArgumentException("wol_bad_port");
                }
                step.put("action", action);
                step.put("mac", mac);
                step.put("broadcast", broadcast);
                step.put("port", port);
                step.put("count", Math.max(1, Math.min(5,
                        payload.optInt("count", 3))));
                break;
            }
            case "http_post": {
                step.put("action", action);
                step.put("url", payload.optString("url", ""));
                step.put("body", payload.optString("body", ""));
                JSONObject hdrs = payload.optJSONObject("headers");
                if (hdrs != null) step.put("headers", hdrs);
                step.put("timeout_ms", Math.max(1000, Math.min(60000,
                        payload.optInt("timeout_ms", 15000))));
                break;
            }
            case "screenshot": {
                int maxWidth = payload.optInt("max_width", 720);
                int quality = payload.optInt("quality", 70);
                if (maxWidth < 320 || maxWidth > 1440
                        || quality < 40 || quality > 90) {
                    throw new IllegalArgumentException("bad_screenshot_params");
                }
                step.put("action", action);
                step.put("max_width", maxWidth);
                step.put("quality", quality);
                JSONArray bounds = payload.optJSONArray("bounds");
                if (bounds != null) {
                    if (bounds.length() != 4) {
                        throw new IllegalArgumentException("bad_crop_bounds");
                    }
                    step.put("bounds", bounds);
                }
                break;
            }
            case "label_cache_get":
            case "label_cache_put": {
                step.put("action", action);
                step.put("pkg", payload.optString("pkg", ""));
                step.put("resource_id", payload.optString("resource_id", ""));
                JSONArray bounds = payload.optJSONArray("bounds");
                if (bounds != null) step.put("bounds", bounds);
                step.put("password", payload.optBoolean("password", false));
                if ("label_cache_put".equals(action)) {
                    step.put("label", payload.optString("label", ""));
                }
                break;
            }
            case "audio_play": {
                String text = payload.optString("text", "").trim();
                String b64 = payload.optString("audio_base64", "").trim();
                if ((!text.isEmpty() && !b64.isEmpty())
                        || (text.isEmpty() && b64.isEmpty())) {
                    throw new IllegalArgumentException(
                            "audio_play_needs_text_or_audio_base64");
                }
                if (text.length() > Senses.MAX_TEXT
                        || b64.length() > 4_200_000) {
                    throw new IllegalArgumentException("audio_play_too_large");
                }
                String format = payload.optString("format", "mp3")
                        .trim().toLowerCase();
                if (!format.matches("mp3|m4a|wav|ogg|aac|flac")) {
                    throw new IllegalArgumentException("bad_audio_format: " + format);
                }
                step.put("action", action);
                step.put("text", text);
                step.put("audio_base64", b64);
                step.put("format", format);
                step.put("language", payload.optString("language", "ko-KR"));
                step.put("rate", Math.max(0.5, Math.min(2.0,
                        payload.optDouble("rate", 1.0))));
                step.put("pitch", Math.max(0.5, Math.min(2.0,
                        payload.optDouble("pitch", 1.0))));
                step.put("wait", payload.optBoolean("wait", false));
                break;
            }
            case "audio_listen": {
                int duration = payload.optInt("duration_ms", 5000);
                int sampleRate = payload.optInt("sample_rate", 16000);
                if (duration < 1000 || duration > 30_000
                        || (sampleRate != 8000 && sampleRate != 16000
                        && sampleRate != 44100 && sampleRate != 48000)) {
                    throw new IllegalArgumentException("bad_audio_listen_params");
                }
                step.put("action", action);
                step.put("duration_ms", duration);
                step.put("sample_rate", sampleRate);
                break;
            }
            case "audio_stop":
                step.put("action", action);
                break;
            case "camera_capture": {
                String facing = payload.optString("facing", "back").trim().toLowerCase();
                int maxWidth = payload.optInt("max_width", 1280);
                int quality = payload.optInt("quality", 80);
                if (!facing.matches("back|front")
                        || maxWidth < 320 || maxWidth > 1920
                        || quality < 40 || quality > 90) {
                    throw new IllegalArgumentException("bad_camera_capture_params");
                }
                step.put("action", action);
                step.put("facing", facing);
                step.put("max_width", maxWidth);
                step.put("quality", quality);
                break;
            }
            case "exception_resolve": {
                // 예외 루틴: 팝업인가 권한인가 폰 안에서 자동 분기한다.
                int rounds = payload.optInt("max_rounds", 3);
                if (rounds < 1 || rounds > 3) {
                    throw new IllegalArgumentException("bad_max_rounds");
                }
                step.put("action", action);
                step.put("max_rounds", rounds);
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
                String cpMode = payload.optString("checkpoint_mode", "diff").trim().toLowerCase(java.util.Locale.ROOT);
                if (!cpMode.equals("diff") && !cpMode.equals("menu")
                        && !cpMode.equals("compact") && !cpMode.equals("full")) {
                    throw new IllegalArgumentException("bad_checkpoint_mode");
                }
                step.put("checkpoint_mode", cpMode);
                break;
            }
            default:
                throw new SecurityException("action_not_allowed_stage1: " + action);
        }
        // 공통 속도/가드 필드: expect(다음 화면 신호), if_package(조건 단계),
        // generation(낡은 snapshot 탭 방지).
        String expectText = payload.optString("expect_text", "").trim();
        if (!expectText.isEmpty()) step.put("expect_text", expectText);
        // 눈감고 귀열고: 다음 분기에 나올 글자 목록. any=하나라도 감지되면
        // 즉시 진행, all=전부 감지돼야 진행. XML에서는 "글자1|글자2" 문자열.
        JSONArray expectTexts = payload.optJSONArray("expect_texts");
        if (expectTexts == null && payload.has("expect_texts")) {
            expectTexts = new JSONArray();
            for (String t : payload.optString("expect_texts", "").split("\\|")) {
                if (!t.trim().isEmpty()) expectTexts.put(t.trim());
            }
        }
        if (expectTexts != null && expectTexts.length() > 0) {
            if (expectTexts.length() > 8) {
                throw new IllegalArgumentException("bad_expect_texts");
            }
            JSONArray clean = new JSONArray();
            for (int i = 0; i < expectTexts.length(); i++) {
                String t = expectTexts.optString(i, "").trim();
                if (t.isEmpty() || t.length() > 100) {
                    throw new IllegalArgumentException("bad_expect_texts");
                }
                clean.put(t);
            }
            step.put("expect_texts", clean);
        }
        String expectMode = payload.optString("expect_mode", "").trim();
        if (!expectMode.isEmpty()) {
            if (!expectMode.equals("any") && !expectMode.equals("all")) {
                throw new IllegalArgumentException("bad_expect_mode");
            }
            step.put("expect_mode", expectMode);
        }
        // Unix expect semantics: 패턴 목록 중 먼저 감지된 것으로 분기한다.
        // expect_branches=[{text, steps:[...]}] — 감지된 text의 steps를
        // 실행하고 원래 흐름으로 돌아온다. 아무 패턴도 제한 시간 안에
        // 안 나오면 expect_timeout -> 예외 루틴 -> checkpoint(뇌 호출).
        JSONArray branches = payload.optJSONArray("expect_branches");
        if (branches != null && branches.length() > 0) {
            if (branches.length() > 4) {
                throw new IllegalArgumentException("bad_expect_branches");
            }
            JSONArray cleanBranches = new JSONArray();
            JSONArray texts = step.optJSONArray("expect_texts");
            if (texts == null) texts = new JSONArray();
            for (int i = 0; i < branches.length(); i++) {
                JSONObject b = branches.optJSONObject(i);
                if (b == null) throw new IllegalArgumentException("bad_expect_branches");
                String bText = b.optString("text", "").trim();
                JSONArray bSteps = b.optJSONArray("steps");
                if (bText.isEmpty() || bText.length() > 100
                        || bSteps == null || bSteps.length() == 0
                        || bSteps.length() > 5) {
                    throw new IllegalArgumentException("bad_expect_branches");
                }
                JSONArray cleanSteps = new JSONArray();
                for (int j = 0; j < bSteps.length(); j++) {
                    JSONObject bs = bSteps.optJSONObject(j);
                    if (bs == null) {
                        throw new IllegalArgumentException("bad_expect_branches");
                    }
                    JSONObject bp = bs.optJSONObject("payload");
                    cleanSteps.put(stepFor(bs.optString("action", ""),
                            bp == null ? new JSONObject() : bp));
                }
                cleanBranches.put(new JSONObject()
                        .put("text", bText).put("steps", cleanSteps));
                boolean seen = false;
                for (int k = 0; k < texts.length(); k++) {
                    if (bText.equals(texts.optString(k, ""))) seen = true;
                }
                if (!seen) texts.put(bText);
            }
            step.put("expect_branches", cleanBranches);
            step.put("expect_texts", texts);
            if (!step.has("expect_mode")) step.put("expect_mode", "any");
        }
        String expectAbsent = payload.optString("expect_absent_text", "").trim();
        if (!expectAbsent.isEmpty()) step.put("expect_absent_text", expectAbsent);
        String expectPkg = payload.optString("expect_package", "").trim();
        if (!expectPkg.isEmpty()) step.put("expect_package", expectPkg);
        if (payload.has("expect_timeout_ms")) {
            step.put("expect_timeout_ms", Math.min(Math.max(
                    payload.optLong("expect_timeout_ms", 5000), 0), 30_000));
        }
        String ifPkg = firstNonEmpty(payload, "if_package", "if_window_package");
        if (!ifPkg.isEmpty()) step.put("if_package", ifPkg);
        if (payload.has("generation")) step.put("generation", payload.optLong("generation", -1));
        if (payload.optBoolean("allow_stale", false)) step.put("allow_stale", true);
        String onError = payload.optString("on_error", "").trim();
        if (!onError.isEmpty()) {
            if (!onError.equals("checkpoint") && !onError.equals("stop")
                    && !onError.equals("continue")) {
                throw new IllegalArgumentException("bad_on_error");
            }
            step.put("on_error", onError);
        }
        // 자동 checkpoint 모드: 일반 단계 payload의 checkpoint_mode도
        // 보존해야 실패 시 cpStep 복사가 실제로 동작한다.
        String cpMode = payload.optString("checkpoint_mode", "").trim()
                .toLowerCase(java.util.Locale.ROOT);
        if (!cpMode.isEmpty()) {
            if (!cpMode.equals("diff") && !cpMode.equals("menu")
                    && !cpMode.equals("compact") && !cpMode.equals("full")) {
                throw new IllegalArgumentException("bad_checkpoint_mode");
            }
            step.put("checkpoint_mode", cpMode);
        }
        String stepId = optStringOrEmpty(payload, "step_id");
        if (!stepId.isEmpty()) {
            if (!stepId.matches("[A-Za-z0-9_-]{1,64}")) {
                throw new IllegalArgumentException("bad_step_id");
            }
            step.put("step_id", stepId);
        }
        String whenPkg = optStringOrEmpty(payload, "when_package");
        if (!whenPkg.isEmpty()) {
            if (whenPkg.length() > 128 || !whenPkg.matches("[A-Za-z0-9._-]+")) {
                throw new IllegalArgumentException("bad_when_package");
            }
            step.put("when_package", whenPkg);
        }
        if (payload.has("when_text") && !payload.isNull("when_text")) {
            Object rawWt = payload.get("when_text");
            JSONArray wtArr = new JSONArray();
            if (rawWt instanceof JSONArray) {
                JSONArray src = (JSONArray) rawWt;
                for (int k = 0; k < src.length(); k++) {
                    String t = src.optString(k, "").trim();
                    if (!t.isEmpty()) wtArr.put(t);
                }
            } else {
                String[] parts = String.valueOf(rawWt).split("\\|");
                for (String p : parts) {
                    String t = p.trim();
                    if (!t.isEmpty()) wtArr.put(t);
                }
            }
            if (wtArr.length() == 0 || wtArr.length() > 8) {
                throw new IllegalArgumentException("bad_when_text");
            }
            step.put("when_text", wtArr);
        }
        return step;
    }

    private static String firstNonEmpty(JSONObject obj, String... keys) {
        for (String key : keys) {
            String v = optStringOrEmpty(obj, key);
            if (!v.isEmpty()) return v;
        }
        return "";
    }

    /**
     * JSON null은 빈 값이다. org.json optString은 명시적 null을
     * 문자열 "null"로 돌려줘서, 릴레이가 observe:null을 실어 보내면
     * bad_observe: null로 죽었다(미디어 액션 실측). isNull로 먼저 거른다.
     */
    private static String optStringOrEmpty(JSONObject obj, String key) {
        if (obj == null || obj.isNull(key)) return "";
        return obj.optString(key, "").trim();
    }

    private static boolean isAutoResumeExcluded(JSONObject step) {
        String action = step.optString("action", "");
        if ("tap_xy".equals(action) || Security.isSensitiveAction(action)) {
            return true;
        }
        String[] labelKeys = {"text", "label", "query", "value"};
        for (String key : labelKeys) {
            String v = optStringOrEmpty(step, key);
            if (!v.isEmpty() && HandService.isDangerous(v)) return true;
        }
        return false;
    }

    private static int resolveStartIndex(HandService hand, JSONObject job,
            JSONArray steps, String[] reasonOut) throws Exception {
        if (job.has("start_at_step") && !job.isNull("start_at_step")) {
            Object raw = job.get("start_at_step");
            int idx = -1;
            if (raw instanceof Number && !(raw instanceof Double) && !(raw instanceof Float)) {
                idx = ((Number) raw).intValue();
            } else {
                String sv = String.valueOf(raw).trim();
                if (sv.matches("\\d+")) {
                    idx = Integer.parseInt(sv);
                } else {
                    for (int i = 0; i < steps.length(); i++) {
                        JSONObject st = steps.getJSONObject(i);
                        if (sv.equals(optStringOrEmpty(st, "step_id"))) {
                            idx = i;
                            break;
                        }
                    }
                }
            }
            if (idx < 0 || idx >= steps.length()) {
                throw new IllegalArgumentException("bad_start_at_step: " + raw);
            }
            reasonOut[0] = "explicit";
            return idx;
        }
        if (job.optBoolean("resume_auto", false)
                && hand != null && !hand.sensitiveForeground()) {
            String curPkg = hand.currentPackage();
            java.util.Set<String> visible = hand.collectVisibleTexts(400);
            if (curPkg != null && !curPkg.isEmpty() && !visible.isEmpty()) {
                for (int i = steps.length() - 1; i >= 0; i--) {
                    JSONObject st = steps.getJSONObject(i);
                    if (isAutoResumeExcluded(st)) continue;
                    String wPkg = optStringOrEmpty(st, "when_package");
                    JSONArray wTexts = st.optJSONArray("when_text");
                    if (wPkg.isEmpty() || wTexts == null || wTexts.length() == 0) continue;
                    if (!curPkg.equals(wPkg)) continue;
                    boolean allHit = true;
                    for (int k = 0; k < wTexts.length(); k++) {
                        String needle = wTexts.optString(k, "").trim();
                        if (needle.isEmpty()) continue;
                        boolean hit = false;
                        for (String txt : visible) {
                            if (txt.contains(needle)) {
                                hit = true;
                                break;
                            }
                        }
                        if (!hit) {
                            allHit = false;
                            break;
                        }
                    }
                    if (allHit) {
                        reasonOut[0] = "auto_match";
                        return i;
                    }
                }
            }
        }
        reasonOut[0] = "default";
        return 0;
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
            // ctx를 안 넘긴 호출자도 설치 모드/보안 게이트를 우회하지 못하게
            // 접근성 서비스를 컨텍스트로 쓴다.
            if (ctx == null) ctx = hand;
            enforceFeatureGates(ctx, steps);
            // 민감 액션이 하나라도 있으면 실행 전에 한 번에 폰 확인을 받는다.
            // 일상 액션만인 작업은 확인 없이 기존 속도로 간다.
            java.util.List<String> sensitive = Security.sensitiveActionsIn(steps);
            if (!sensitive.isEmpty()
                    && !Security.confirmSensitive(ctx, sensitive,
                            job.optString("routine_id", "").isEmpty()
                                    ? "릴레이 작업"
                                    : "루틴 " + job.optString("routine_id", ""))) {
                throw new SecurityException("sensitive_confirmation_rejected: "
                        + Security.joinActions(sensitive));
            }
            // 시스템 액션만인 고정 루틴은 접근성 없이도 돈다.
            boolean needsHand = false;
            for (int i = 0; i < steps.length(); i++) {
                String a = steps.getJSONObject(i).optString("action", "");
                if (!isSystemAction(a) && !"wait".equals(a) && !"checkpoint".equals(a)) {
                    needsHand = true;
                }
            }
            if (hand == null && needsHand) {
                // 업데이트 직후에는 설정은 켜져 있어도 서비스 바인딩이 늦을 수 있다.
                long deadline = System.currentTimeMillis() + 15000;
                while (hand == null && System.currentTimeMillis() < deadline) {
                    Thread.sleep(300);
                    hand = HandService.instance;
                }
                if (hand == null) {
                    throw new IllegalStateException("accessibility_off settings_enabled="
                            + Config.accessibilityEnabled(ctx));
                }
            }

            String[] entryReason = new String[] {"default"};
            int startIdx = resolveStartIndex(hand, job, steps, entryReason);
            result.put("start_index", startIdx);
            result.put("entry_reason", entryReason[0]);
            for (int i = startIdx; i < steps.length(); i++) {
                if (stop.stopped()) throw new IllegalStateException("stopped_by_user");
                JSONObject step = steps.getJSONObject(i);
                String action = step.optString("action", "");
                String ifPkg = step.optString("if_package", "");
                if (!ifPkg.isEmpty() && hand != null
                        && !ifPkg.equals(hand.currentPackage())) {
                    JSONObject skipped = new JSONObject();
                    skipped.put("action", action);
                    skipped.put("ok", true);
                    skipped.put("skipped", "if_package_mismatch:" + hand.currentPackage());
                    skipped.put("elapsed_ms", 0);
                    stepResults.put(skipped);
                    continue;
                }
                if (hand != null && step.has("generation")
                        && !step.optBoolean("allow_stale", false)
                        && step.optLong("generation", -1) != hand.generation()) {
                    throw new IllegalStateException("stale_generation: step="
                            + step.optLong("generation", -1)
                            + " current=" + hand.generation());
                }
                JSONObject permissionAuto = autoResolvePermission(
                        ctx, hand, action, step);
                guard(ctx, hand, targetPkg, action, step);
                long genBefore = hand == null ? 0 : hand.generation();
                long stepStartedAt = System.currentTimeMillis();
                JSONObject r;
                JSONObject expect = null;
                try {
                    r = runStep(ctx, hand, action, step, stop,
                            job.optString("routine_id", ""));
                    // expect: 다음 화면 신호를 이벤트로 기다린다.
                    expect = awaitExpect(hand, step, stop);
                    runExpectBranch(ctx, hand, step, expect, stop,
                            job.optString("routine_id", ""));
                } catch (Exception e) {
                    // 명령집합 예외 정책: checkpoint면 Muse를 호출해
                    // 판단(continue/branch/stop)을 받고, continue면 다음
                    // 단계로, stop(기본 batch)이면 중단한다. 위험 가드
                    // 거부와 사용자 중단은 정책으로 우회하지 않는다.
                    String onError = step.optString("on_error", "stop");
                    String msg = String.valueOf(e.getMessage());
                    boolean hardStop = "checkpoint".equals(action)
                            || msg.startsWith("stopped_by_user")
                            || msg.contains("danger") || msg.contains("guard")
                            || msg.contains("sensitive_confirmation")
                            || msg.contains("feature_disabled")
                            || msg.contains("permission_only_this_time");
                    if (hardStop) {
                        result.put("failed_step", i);
                        result.put("failed_action", action);
                        throw e;
                    }
                    // 뇌 호출 전 예외 루틴: 예상 화면이 안 나온 이유가
                    // 권한 창/광고·공지 팝업이면 폰 안에서 먼저 처리하고
                    // 원래 단계를 한 번 재시도한다. 그래도 안 되면 아래
                    // checkpoint로 뇌 판단을 받는다.
                    JSONObject exceptionInfo = null;
                    if (hand != null && !InstallMode.active(ctx)
                            && !"exception_resolve".equals(action)) {
                        try {
                            exceptionInfo = hand.resolveException(3);
                        } catch (Exception resolveErr) {
                            String rmsg = String.valueOf(
                                    resolveErr.getMessage());
                            if (rmsg.contains("danger")
                                    || rmsg.contains("guard")) {
                                result.put("failed_step", i);
                                result.put("failed_action", action);
                                throw resolveErr;
                            }
                            exceptionInfo = null;
                        }
                    }
                    if (exceptionInfo != null
                            && exceptionInfo.optBoolean("resolved", false)) {
                        Security.audit(ctx, "exception_resolve", "ok", null,
                                exceptionInfo.optString("kind", "none"));
                        try {
                            // 팝업만 치우면 expect가 바로 맞는 경우가 많다.
                            // 그때는 단계를 다시 실행하지 않는다(중복 탭/입력 방지).
                            JSONObject retryExpect = null;
                            boolean expectOnly = false;
                            if (msg.startsWith("expect_timeout")) {
                                retryExpect = awaitExpect(hand, step, stop);
                                expectOnly = true;
                            }
                            JSONObject retry = expectOnly
                                    ? ok(true) : runStep(ctx, hand, action,
                                            step, stop,
                                            job.optString("routine_id", ""));
                            if (!expectOnly) {
                                retryExpect = awaitExpect(hand, step, stop);
                            }
                            if (retryExpect != null) {
                                runExpectBranch(ctx, hand, step, retryExpect,
                                        stop, job.optString("routine_id", ""));
                            }
                            retry.put("recovered", "exception:"
                                    + exceptionInfo.optString("kind", ""));
                            retry.put("exception", exceptionInfo);
                            retry.put("first_error", msg);
                            r = retry;
                            expect = retryExpect;
                            // 아래 공통 후처리로 합류한다.
                            if (expect != null) r.put("expect", expect);
                            if (permissionAuto != null) {
                                r.put("permission_auto", permissionAuto);
                            }
                            r.put("action", action);
                            r.put("elapsed_ms",
                                    System.currentTimeMillis() - stepStartedAt);
                            stepResults.put(r);
                            continue;
                        } catch (Exception retryErr) {
                            String rmsg = String.valueOf(retryErr.getMessage());
                            if (rmsg.startsWith("stopped_by_user")
                                    || rmsg.contains("danger")
                                    || rmsg.contains("guard")
                                    || rmsg.contains("sensitive_confirmation")
                                    || rmsg.contains("feature_disabled")
                                    || rmsg.contains(
                                            "permission_only_this_time")) {
                                result.put("failed_step", i);
                                result.put("failed_action", action);
                                throw retryErr;
                            }
                            // 재시도도 실패: 예외 처리 내역을 붙여 뇌로 넘긴다.
                            e = retryErr;
                            msg = rmsg;
                        }
                    }
                    if ("stop".equals(onError)) {
                        // 예외 루틴으로도 못 살렸으면 batch 기본대로 중단.
                        // 실패 관찰은 바깥 catch가 같은 응답에 싣는다.
                        result.put("failed_step", i);
                        result.put("failed_action", action);
                        if (exceptionInfo != null) {
                            result.put("exception", exceptionInfo);
                        }
                        throw e;
                    }
                    r = new JSONObject();
                    r.put("ok", false);
                    r.put("error", e.getClass().getSimpleName() + ": " + msg);
                    r.put("recovered", onError);
                    if (exceptionInfo != null) r.put("exception", exceptionInfo);
                    if ("checkpoint".equals(onError)) {
                        JSONObject cpStep = new JSONObject();
                        cpStep.put("action", "checkpoint");
                        cpStep.put("question", "명령집합 단계 " + i + " (" + action
                                + ") 실패: " + msg
                                + (exceptionInfo == null ? ""
                                        : " (예외 루틴 먼저 시도: kind="
                                        + exceptionInfo.optString("kind", "none")
                                        + " actions="
                                        + exceptionInfo.optJSONArray("actions")
                                        + ")")
                                + " — 화면을 보고 continue(다음 단계)/branch(대체 단계)/stop 중 판단");
                        cpStep.put("timeout_seconds", 120);
                        cpStep.put("on_timeout", "stop_and_report");
                        cpStep.put("failed_step", i);
                        cpStep.put("remaining_count", Math.max(0, steps.length() - i - 1));
                        String nextStepId = (i + 1 < steps.length())
                                ? optStringOrEmpty(steps.getJSONObject(i + 1), "step_id")
                                : "";
                        cpStep.put("next_step_id", nextStepId);
                        String cpMode = step.optString("checkpoint_mode", "").trim();
                        if ("diff".equals(cpMode) || "menu".equals(cpMode)
                                || "compact".equals(cpMode) || "full".equals(cpMode)) {
                            cpStep.put("checkpoint_mode", cpMode);
                        }
                        JSONObject cp = checkpoint(ctx, hand, cpStep, stop,
                                job.optString("routine_id", ""));
                        r.put("checkpoint", cp);
                    }
                }
                if (expect != null) r.put("expect", expect);
                if (permissionAuto != null) {
                    r.put("permission_auto", permissionAuto);
                }
                r.put("action", action);
                r.put("elapsed_ms", System.currentTimeMillis() - stepStartedAt);
                stepResults.put(r);
                // 고정 settle 대신 이벤트 안정화. expect/wait 단계는 이미 기다렸다.
                if (hand != null && i < steps.length() - 1 && expect == null) {
                    long maxQuiet = quietMaxMs(action);
                    if (maxQuiet > 0) hand.awaitQuiet(genBefore, maxQuiet, 40);
                }
            }
            result.put("ok", true);
            result.put("completed_steps", stepResults.length());
            String observe = job.optString("observe", "");
            if (hand != null && !observe.isEmpty() && !"none".equals(observe)) {
                try {
                    result.put("observation", InstallMode.active(ctx)
                            ? installModeSnapshot(ctx, hand, false)
                            : hand.snapshot(observe, 0));
                    result.put("observe", observe);
                } catch (Exception ignored) {}
            }
        } catch (Exception e) {
            try {
                result.put("ok", false);
                result.put("error", e.getClass().getSimpleName() + ": " + e.getMessage());
                result.put("completed_steps", stepResults.length());
                // 실패 지점 관찰은 같은 응답에 싣는다(재시도 왕복 절약).
                // 단 창 가드 어긋남이면 남의 화면을 읽지 않는다.
                HandService hand = HandService.instance;
                String msg = String.valueOf(e.getMessage());
                if (hand != null && !msg.startsWith("guard_mismatch")
                        && !msg.startsWith("stale_generation")) {
                    try {
                        result.put("observation", InstallMode.active(ctx)
                                ? installModeSnapshot(ctx, hand, false)
                                : hand.snapshot("compact", 0));
                    } catch (Exception ignored) {}
                }
            } catch (Exception ignored) {}
        }
        try {
            result.put("steps", stepResults);
            HandService hand = HandService.instance;
            result.put("current_pkg", hand == null ? JSONObject.NULL : hand.currentPackage());
        } catch (Exception ignored) {}
        return result;
    }

    /**
     * 기능별 토글 게이트. 꺼진 기능 액션은 feature_disabled로 거부한다.
     * 부스터는 기본 빌드 booster_not_included, 부스터 빌드는 허용
     * 토글(기본 OFF) 게이트가 SystemActions/BoosterBridge에서 걸린다.
     */
    private static void enforceFeatureGates(Context ctx, JSONArray steps) {
        for (int i = 0; i < steps.length(); i++) {
            String action = steps.optJSONObject(i) == null ? ""
                    : steps.optJSONObject(i).optString("action", "");
            if (Security.isBoosterAction(action) && !BoosterBridge.INCLUDED) {
                throw new SecurityException("booster_not_included: " + action);
            }
            if (action.startsWith("file_")
                    && !Security.fileFeatureEnabled(ctx)) {
                throw new SecurityException("feature_disabled: file_access");
            }
            if (Security.isSettingsAction(action)
                    && !Security.settingsFeatureEnabled(ctx)) {
                throw new SecurityException("feature_disabled: settings_change");
            }
        }
    }

    /** 액션 뒤 이벤트 안정화 상한. 이벤트가 오면 조용해지는 즉시 끝난다. */
    private static long quietMaxMs(String action) {
        switch (action) {
            case "wait": case "wait_text": case "wait_package": case "snapshot":
            case "checkpoint": case "volume_set": case "brightness_set":
            case "notify": case "flashlight_on": case "flashlight_off":
            case "media_play_pause": case "media_play": case "media_pause":
            case "media_next": case "media_previous": case "media_stop":
            case "media_fast_forward": case "media_rewind":
            case "media_volume_up": case "media_volume_down":
            case "media_volume_mute": case "media_shuffle_all":
            case "youtube_play": case "dnd_on": case "dnd_off":
            case "screenshot": case "audio_play": case "audio_listen":
            case "audio_stop": case "camera_capture": case "screen_off": case "wol_wake": case "http_post":
            case "search_text": case "tap_best": case "scroll_find_tap":
            case "scroll_find": case "scroll_find_toggle":
                return 0;
            case "tap_text": case "tap_xy": case "type_text": case "scroll":
            case "back": case "home":
                return 500;
            case "open_app": case "deep_link":
                return 1200;
            default:
                return 400;
        }
    }

    /**
     * 눈감고 귀열고 expect: expect_text/expect_texts(any|all)/
     * expect_absent_text/expect_package를 접근성 이벤트로 기다린다.
     * 정상 경로에서는 화면을 어디로도 보내지 않고, 감지 즉시 다음 단계로
     * 넘어간다. 타임아웃이면 expect_timeout 예외가 되어 예외 루틴 ->
     * checkpoint(그때만 snapshot/diff + 뇌 호출)로 간다.
     */
    private static JSONObject awaitExpect(HandService hand, JSONObject step,
                                          StopCheck stop) throws Exception {
        java.util.List<String> texts = new java.util.ArrayList<>();
        String single = step.optString("expect_text", "");
        if (!single.isEmpty()) texts.add(single);
        JSONArray arr = step.optJSONArray("expect_texts");
        if (arr != null) {
            for (int i = 0; i < arr.length(); i++) {
                String t = arr.optString(i, "").trim();
                if (!t.isEmpty() && !texts.contains(t)) texts.add(t);
            }
        }
        String mode = step.optString("expect_mode", "any");
        String absent = step.optString("expect_absent_text", "");
        String pkg = step.optString("expect_package", "");
        if (texts.isEmpty() && absent.isEmpty() && pkg.isEmpty()) return null;
        if (hand == null) throw new IllegalStateException("expect_needs_accessibility");
        long timeout = step.has("expect_timeout_ms")
                ? step.optLong("expect_timeout_ms", 5000) : 5000;
        long started = System.currentTimeMillis();
        long deadline = started + timeout;
        while (true) {
            if (stop.stopped()) throw new IllegalStateException("stopped_by_user");
            JSONArray matched = new JSONArray();
            for (String t : texts) {
                if (hand.hasText(t, false)) matched.put(t);
            }
            boolean okText = texts.isEmpty()
                    || ("all".equals(mode)
                            ? matched.length() == texts.size()
                            : matched.length() > 0);
            boolean okAbsent = absent.isEmpty() || !hand.hasText(absent, false);
            boolean okPkg = pkg.isEmpty() || pkg.equals(hand.currentPackage());
            if (okText && okAbsent && okPkg) {
                JSONObject o = new JSONObject();
                o.put("ok", true);
                o.put("elapsed_ms", System.currentTimeMillis() - started);
                o.put("mode", mode);
                o.put("matched_texts", matched);
                if (!pkg.isEmpty()) o.put("package", pkg);
                return o;
            }
            long left = deadline - System.currentTimeMillis();
            if (left <= 0) {
                throw new IllegalStateException("expect_timeout: texts=" + texts
                        + " mode=" + mode + " absent=" + absent
                        + " package=" + pkg
                        + " current=" + hand.currentPackage());
            }
            hand.awaitGeneration(hand.generation(), Math.min(left, 250));
        }
    }

    /**
     * Unix expect 분기 실행: 먼저 감지된 패턴의 steps만 실행한다.
     * 분기 단계도 각자 expect를 가질 수 있고, 실패하면 예외로 올라가
     * 예외 루틴 -> checkpoint(뇌 호출)로 간다.
     */
    private static void runExpectBranch(Context ctx, HandService hand,
            JSONObject step, JSONObject expect, StopCheck stop,
            String routineId) throws Exception {
        if (expect == null) return;
        JSONArray branches = step.optJSONArray("expect_branches");
        JSONArray matched = expect.optJSONArray("matched_texts");
        if (branches == null || matched == null) return;
        for (int i = 0; i < branches.length(); i++) {
            JSONObject b = branches.getJSONObject(i);
            String bText = b.optString("text", "");
            boolean hit = false;
            for (int k = 0; k < matched.length(); k++) {
                if (bText.equals(matched.optString(k, ""))) hit = true;
            }
            if (!hit) continue;
            long started = System.currentTimeMillis();
            JSONArray bSteps = b.optJSONArray("steps");
            JSONArray results = new JSONArray();
            for (int j = 0; j < bSteps.length(); j++) {
                JSONObject bs = bSteps.getJSONObject(j);
                JSONObject br = runStep(ctx, hand,
                        bs.optString("action", ""), bs, stop, routineId);
                JSONObject bExpect = awaitExpect(hand, bs, stop);
                runExpectBranch(ctx, hand, bs, bExpect, stop, routineId);
                if (bExpect != null) br.put("expect", bExpect);
                br.put("action", bs.optString("action", ""));
                results.put(br);
            }
            expect.put("branch_text", bText);
            expect.put("branch_steps", results);
            expect.put("branch_elapsed_ms",
                    System.currentTimeMillis() - started);
            return;  // 먼저 감지된 패턴 하나만 (Unix expect)
        }
    }

    static boolean isSystemAction(String action) {
        switch (action) {
            case "wifi_on": case "wifi_off": case "bluetooth_on": case "bluetooth_off":
            case "dnd_on": case "dnd_off": case "volume_set": case "brightness_set":
            case "flashlight_on": case "flashlight_off": case "youtube_play":
            case "notify":
            case "media_play_pause": case "media_play": case "media_pause":
            case "media_next": case "media_previous": case "media_stop":
            case "media_fast_forward": case "media_rewind":
            case "media_volume_up": case "media_volume_down":
            case "media_volume_mute": case "media_shuffle_all":
            case "booster_status": case "booster_open": case "adb_pair":
            case "adb_connect": case "adb_shell": case "adb_batch": case "adb_one_cue": case "adb_grant_self": case "adb_fixed_5555":
            case "wireless_debug_on": case "wireless_debug_off":
            case "tailscale_on": case "tailscale_off":
            case "file_list": case "file_read": case "file_write":
            case "file_mkdir": case "file_rename": case "file_delete":
            case "file_stat":
            case "screen_timeout_set": case "auto_rotate_on": case "auto_rotate_off":
            case "brightness_auto_on": case "brightness_auto_off":
            case "airplane_on": case "airplane_off":
            case "location_on": case "location_off":
            case "mobile_data_on": case "mobile_data_off":
            case "hotspot_on": case "hotspot_off":
            case "settings_open": case "settings_status": case "screen_off": case "wol_wake": case "http_post":
            case "audio_play": case "audio_listen": case "audio_stop":
            case "camera_capture":
                return true;
            default:
                return false;
        }
    }

    /**
     * 작업 중 시스템 권한 창 자동 허용(2026-12-25: 묻지 말고 자동).
     * "앱 사용 중일 때만 허용" 우선, 없으면 "허용", "이번만 허용" 금지.
     * 설치 모드(최종 승인 사용자 직접)와 탈출(back)·거부 탭에서는
     * 자동 허용하지 않는다. 다른 위험 가드는 그대로다.
     */
    private static JSONObject autoResolvePermission(Context ctx,
            HandService hand, String action, JSONObject step)
            throws Exception {
        if (hand == null || ctx == null) return null;
        if (InstallMode.active(ctx)) return null;
        if ("back".equals(action) || "home".equals(action)) return null;
        if ("tap_text".equals(action)) {
            String text = step.optString("text", "").trim().toLowerCase();
            if (text.equals("허용 안함") || text.equals("허용하지 않음")
                    || text.equals("don't allow")
                    || text.equals("do not allow")) {
                return null;  // 거부 의도는 존중한다
            }
        }
        JSONObject last = null;
        for (int i = 0; i < 3; i++) {
            if (!HandService.isPermissionPackage(hand.currentPackage())) break;
            JSONObject auto = hand.autoResolvePermissionDialog();
            if (auto == null) break;
            Security.audit(ctx, "tap_permission_allow", "ok", null,
                    "auto:" + auto.optString("permission_auto_allow"));
            last = auto;
            hand.awaitQuiet(hand.generation(), 800, 40);
        }
        return last;
    }

    private static void guard(Context ctx, HandService hand, String targetPkg, String action, JSONObject step) {
        if (InstallMode.active(ctx)) {
            // 설치 모드 허용 액션 화이트리스트. 여기 없는 액션은 전부
            // 거부한다 — 접미사(_on/_off) 블랙리스트로는 adb_shell,
            // youtube_play, notify, volume_set, deep_link, routine_*
            // 같은 우회로가 남았다. hand가 없어도(접근성 꺼짐) 막는다:
            // 시스템 액션은 접근성 없이도 실행되기 때문이다.
            switch (action) {
                case "snapshot": case "tap_text": case "scroll":
                case "back": case "home": case "open_app":
                case "wait": case "wait_text": case "wait_package":
                case "checkpoint":
                    break;
                default:
                    throw new SecurityException(
                            "install_mode_action_blocked: " + action);
            }
            if ("tap_text".equals(action)
                    && !InstallMode.tapLabelAllowed(step.optString("text", ""))
                    && !(step.optBoolean("user_approved_allow", false)
                            && HandService.isPermissionAllowLabel(
                                    step.optString("text", "")))) {
                // 설치 모드에서는 자동 허용을 하지 않는다. 허용 라벨은
                // 옛 호환 표시가 있을 때만 열고 최종 승인은 사용자 직접이다.
                throw new SecurityException("install_mode_tap_not_allowed: "
                        + step.optString("text", ""));
            }
            String cur = hand == null ? null : hand.currentPackage();
            if (("snapshot".equals(action) || "wait_text".equals(action)
                    || "tap_text".equals(action) || "back".equals(action)
                    || "scroll".equals(action))
                    && InstallMode.packageAllowed(cur)) {
                return;  // 허용 전이 안에서는 창 가드 완화
            }
            if ("snapshot".equals(action) && !InstallMode.packageAllowed(cur)) {
                return;  // installModeSnapshot에서 패키지만 보고하고 멈춘다
            }
            // 허용 패키지 밖 화면은 읽지도(wait_text 오라클), 누르지도,
            // 스크롤하지도 않는다. back/home 탈출과 허용 패키지
            // open_app만 예외다. deep_link는 화이트리스트 밖이라 막힌다.
            if (("wait_text".equals(action) || "tap_text".equals(action)
                    || "scroll".equals(action))
                    && !InstallMode.packageAllowed(cur)) {
                throw new SecurityException(
                        "install_mode_outside_allowlist: " + cur);
            }
            if ("open_app".equals(action)
                    && !InstallMode.packageAllowed(step.optString("pkg", ""))) {
                throw new SecurityException("install_mode_outside_allowlist: "
                        + step.optString("pkg", ""));
            }
            if ("open_app".equals(action) || "back".equals(action)
                    || "home".equals(action)) {
                return;  // 허용 패키지 열기/탈출은 창 가드 완화 대상
            }
        }
        // 민감 앱 하드 차단: snapshot은 패키지만 반환(hand.snapshot),
        // 탭/입력/검색/스크롤/wait_text 오라클은 여기서 거부한다.
        if (hand != null && ctx != null) {
            String cur = hand.currentPackage();
            if (Security.isSensitivePackage(ctx, cur)) {
                switch (action) {
                    case "screenshot":
                    case "tap_text": case "tap_xy": case "type_text":
                    case "search_text": case "tap_best": case "pick_and_tap":
                    case "menu_tap": case "menu_type": case "menu_seq":
                    case "label_cache_get": case "label_cache_put":
                    case "scroll_find_tap": case "scroll_find":
                    case "scroll_find_toggle": case "scroll":
                    case "wait_text":
                        throw new SecurityException("blocked_sensitive_app");
                    default:
                        break;
                }
            }
            if ("open_app".equals(action)
                    && Security.isSensitivePackage(ctx, step.optString("pkg", ""))) {
                throw new SecurityException("blocked_sensitive_app: "
                        + step.optString("pkg", ""));
            }
        }
        if (targetPkg.isEmpty() || hand == null) return;
        if (isSystemAction(action) || "checkpoint".equals(action)) return;
        if ("wait".equals(action) || "wait_package".equals(action)) return;
        if ("deep_link".equals(action)) return; // 링크가 여는 앱은 도착 후 단계에서 가드
        if ("open_app".equals(action)) {
            String pkg = step.optString("pkg", "");
            if (!targetPkg.equals(pkg)) {
                throw new SecurityException("guard_mismatch: open_app " + pkg + " != target " + targetPkg);
            }
            return; // 아직 target이 전경이 아니어도 여는 단계는 허용
        }
        String cur = hand.currentPackage();
        if (cur == null) {
            // 창 전이 순간 current=null이면 바로 죽이지 않고 이벤트를
            // 기다려 짧게 재확인한다. 그래도 비면 아래 판정으로 간다.
            long deadline = System.currentTimeMillis() + 1500;
            while (cur == null && System.currentTimeMillis() < deadline) {
                hand.awaitGeneration(hand.generation(), 250);
                cur = hand.currentPackage();
            }
        }
        if (HandService.isPermissionPackage(cur)) {
            // 시스템 권한 창은 대상 앱이 띄운 창이라 target과 어긋나는
            // 게 정상이다. 허용은 묻지 않고 자동이다(2026-12-25):
            // 단계 전 autoResolvePermission이 "앱 사용 중일 때만 허용"
            // 우선으로 눌렀고, 여기 남은 허용 탭도 그대로 연다.
            // "이번만 허용"만 금지한다.
            if ("tap_text".equals(action)
                    && HandService.isPermissionOnlyThisTimeLabel(
                            step.optString("text", ""))) {
                throw new SecurityException(
                        "permission_only_this_time_forbidden: "
                        + step.optString("text", ""));
            }
            if ("snapshot".equals(action) || "wait_text".equals(action)
                    || "back".equals(action)
                    || "tap_text".equals(action)) {
                return;
            }
        }
        if (cur == null && "tap_text".equals(action)
                && HandService.isPermissionAllowLabel(
                        step.optString("text", ""))) {
            // current를 끝내 못 읽어도 허용 탭은 tapText가 실제 루트
            // 패키지를 다시 검사하므로 여기서 막지 않는다.
            // 권한 창이 아니면 tapText가 거부한다.
            return;
        }
        if (!targetPkg.equals(cur)) {
            throw new SecurityException("guard_mismatch: current=" + cur + " target=" + targetPkg);
        }
    }

    /**
     * 설치 모드 요약 snapshot 단일 경로. 명시 snapshot·observe·실패 관찰·
     * 체크포인트가 전부 여기를 거친다: 허용 패키지 밖이면 화면 내용 없이
     * 패키지명만 보내고, 30회 상한은 어느 경로든 공통으로 센다.
     * 예전에는 observe/체크포인트가 allowlist와 상한을 모두 우회했다.
     */
    private static JSONObject installModeSnapshot(Context ctx, HandService hand,
                                                  boolean enforceInterval)
            throws Exception {
        String cur = hand.currentPackage();
        InstallMode.consumeSnapshot(ctx, enforceInterval);
        if (!InstallMode.packageAllowed(cur)) {
            JSONObject out = new JSONObject();
            out.put("ok", false);
            out.put("mode", "summary");
            out.put("pkg", cur == null ? JSONObject.NULL : cur);
            out.put("nodes", new JSONArray());
            out.put("error", "install_mode_outside_allowlist");
            out.put("install_mode", true);
            out.put("install_mode_remaining_ms", InstallMode.remainingMs(ctx));
            out.put("install_mode_snapshots_used", InstallMode.snapshotsUsed(ctx));
            return out;
        }
        JSONObject summary = hand.snapshotSummary();
        summary.put("ok", true);
        summary.put("install_mode", true);
        summary.put("install_mode_remaining_ms", InstallMode.remainingMs(ctx));
        summary.put("install_mode_snapshots_used", InstallMode.snapshotsUsed(ctx));
        return summary;
    }

    private static JSONObject runStep(Context ctx, HandService hand, String action,
                                      JSONObject step, StopCheck stop, String routineId)
            throws Exception {
        if (isSystemAction(action)) {
            if (ctx == null) throw new IllegalStateException("system_action_needs_context");
            return SystemActions.run(ctx, action, step, stop);
        }
        if ("checkpoint".equals(action)) {
            return checkpoint(ctx, hand, step, stop, routineId);
        }
        switch (action) {
            case "screenshot": {
                if (InstallMode.active(ctx)) {
                    throw new SecurityException(
                            "install_mode_action_blocked: screenshot");
                }
                JSONArray cb = step.optJSONArray("bounds");
                if (cb != null && cb.length() == 4) {
                    android.graphics.Rect rect = new android.graphics.Rect(
                            cb.optInt(0), cb.optInt(1), cb.optInt(2), cb.optInt(3));
                    return hand.screenshotCrop(rect,
                            Math.min(480, step.optInt("max_width", 480)),
                            step.optInt("quality", 72));
                }
                return hand.screenshot(step.optInt("max_width", 720),
                        step.optInt("quality", 70));
            }
            case "label_cache_get": {
                JSONArray cb = step.optJSONArray("bounds");
                android.graphics.Rect rect = (cb != null && cb.length() == 4)
                        ? new android.graphics.Rect(
                                cb.optInt(0), cb.optInt(1), cb.optInt(2), cb.optInt(3))
                        : null;
                boolean pw = step.optBoolean("password", false);
                String val = LabelHeuristic.getCachedLabel(
                        ctx, step.optString("pkg", ""),
                        step.optString("resource_id", ""), rect, pw);
                return new JSONObject()
                        .put("ok", true)
                        .put("found", val != null)
                        .put("label", val == null ? "" : val)
                        .put("source", val != null
                                ? LabelHeuristic.SRC_OCR_CACHE
                                : LabelHeuristic.SRC_UNKNOWN);
            }
            case "label_cache_put": {
                JSONArray cb = step.optJSONArray("bounds");
                android.graphics.Rect rect = (cb != null && cb.length() == 4)
                        ? new android.graphics.Rect(
                                cb.optInt(0), cb.optInt(1), cb.optInt(2), cb.optInt(3))
                        : null;
                boolean pw = step.optBoolean("password", false);
                boolean saved = LabelHeuristic.putCachedLabel(
                        ctx, step.optString("pkg", ""),
                        step.optString("resource_id", ""), rect, pw,
                        step.optString("label", ""));
                return new JSONObject()
                        .put("ok", saved)
                        .put("blocked", pw);
            }
            case "exception_resolve": {
                if (InstallMode.active(ctx)) {
                    throw new SecurityException(
                            "install_mode_action_blocked: exception_resolve");
                }
                JSONObject resolved = hand.resolveException(
                        step.optInt("max_rounds", 3));
                Security.audit(ctx, "exception_resolve",
                        resolved.optBoolean("resolved", false) ? "ok" : "none",
                        null, resolved.optString("kind", "none"));
                return resolved;
            }
            case "snapshot": {
                if (InstallMode.active(ctx)) {
                    return installModeSnapshot(ctx, hand, true);
                }
                JSONObject snap = hand.snapshot(step.optString("mode", "full"),
                        step.optInt("max_nodes", 0));
                if (step.optBoolean("reflex", false)) {
                    JSONArray reflexes = LocalReflex.maybeApply(ctx, hand, snap);
                    if (reflexes.length() > 0) {
                        snap.put("reflexes_applied", reflexes);
                    }
                }
                return snap;
            }
            case "tap_text": {
                // 설치 모드에서는 허용 라벨과 정확히 일치하는 노드만 누른다
                // (부분 일치로 "다음"이 긴 라벨의 일부를 누르는 우회 방지).
                boolean userApprovedAllow =
                        step.optBoolean("user_approved_allow", false);
                JSONObject tapped = hand.tapText(step.optString("text", ""),
                        InstallMode.active(ctx) || step.optBoolean("exact", false),
                        userApprovedAllow);
                if (tapped.has("permission_auto_allow")) {
                    Security.audit(ctx, "tap_permission_allow", "ok", null,
                            "auto:" + tapped.optString(
                                    "permission_auto_allow"));
                } else if (userApprovedAllow) {
                    Security.audit(ctx, "tap_permission_allow", "ok", null,
                            "user_approved_allow");
                    tapped.put("user_approved_allow", true);
                }
                return tapped;
            }
            case "tap_xy": {
                int x = step.getInt("x");
                int y = step.getInt("y");
                String verdict = hand.coordinateVerdict(x, y);
                if (verdict.startsWith("danger:")) {
                    throw new SecurityException("danger_guard: "
                            + verdict.substring("danger:".length()));
                }
                // 좌표 탭은 expect 원큐의 핵심이라 허가 팝업을 띄우지
                // 않는다(2026-12-25 지시: 최소한 안 뜨게 그냥 진행).
                // 위험 라벨이 조회되면 위 danger 가드가 막고, 라벨이
                // 없는 좌표는 감사 로그만 남기고 진행한다. 결제·삭제
                // 실행 직전 최종 확인은 위험 라벨 가드가 따로 맡는다.
                boolean confirmed = "unknown".equals(verdict);
                if (confirmed) {
                    Security.audit(ctx, "tap_xy_unverifiable", "ok", null,
                            "no_popup_proceed");
                }
                return hand.tapXy(x, y, confirmed);
            }
            case "type_text":
                return hand.typeText(step.optString("value", ""),
                        step.optString("target", ""), step.optBoolean("clear", false),
                        step.optBoolean("submit", false));
            case "menu_tap":
                return ActionMenu.executeTap(ctx, hand, step);
            case "menu_type":
                return ActionMenu.executeType(ctx, hand, step);
            case "menu_seq":
                return ActionMenu.executeSeq(ctx, hand, step);
            case "search_text":
                return hand.searchText(step.optString("value", ""),
                        step.optString("target", ""));
            case "pick_and_tap":
                return hand.pickAndTap(step);
            case "tap_best":
                return hand.tapBest(step.optString("query", ""));
            case "scroll_find_tap": case "scroll_find":
            case "scroll_find_toggle":
                return hand.scrollFind(step.optString("query", ""),
                        step.optInt("max_scrolls", 60),
                        step.optString("direction", "down"),
                        step.optString("mode",
                                "scroll_find".equals(action) ? "locate"
                                        : "scroll_find_toggle".equals(action)
                                                ? "toggle" : "tap"),
                        step.optBoolean("both_ways", true),
                        step.optString("state", ""),
                        step.optBoolean("memory", true));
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
                // expect 신호가 있으면 고정 sleep은 건너뛴다(귀열고 대기).
                boolean hasExpect = !step.optString("expect_text", "").isEmpty()
                        || step.optJSONArray("expect_texts") != null
                        || !step.optString("expect_absent_text", "").isEmpty()
                        || !step.optString("expect_package", "").isEmpty();
                if (hasExpect) {
                    return ok(true).put("waited_ms", 0)
                            .put("skipped_fixed_wait", true);
                }
                long ms = Math.min(Math.max(step.optLong("ms", 1000), 0), MAX_WAIT_MS);
                sleepInterruptible(ms, stop);
                return ok(true).put("waited_ms", ms);
            }
            case "wait_text": {
                String text = step.optString("text", "");
                long timeout = Math.min(Math.max(step.optLong("timeout_ms", 5000), 0), 30_000);
                long started = System.currentTimeMillis();
                // 이벤트 기반: 화면이 바뀌는 순간 재검사한다(고정 폴링 없음).
                while (true) {
                    if (stop.stopped()) throw new IllegalStateException("stopped_by_user");
                    if (hand.hasText(text, step.optBoolean("exact", false))) {
                        return ok(true).put("found", text)
                                .put("elapsed_ms", System.currentTimeMillis() - started);
                    }
                    long left = started + timeout - System.currentTimeMillis();
                    if (left <= 0) break;
                    hand.awaitGeneration(hand.generation(), Math.min(left, 250));
                }
                throw new IllegalStateException("wait_text_timeout: " + text);
            }
            case "wait_package": {
                String pkg = step.optString("pkg", "");
                long timeout = Math.min(Math.max(step.optLong("timeout_ms", 5000), 0), 30_000);
                if (!hand.waitPackage(pkg, timeout)) {
                    throw new IllegalStateException("wait_package_timeout: " + pkg
                            + " current=" + hand.currentPackage());
                }
                return ok(true).put("package", pkg);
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
        // 체크포인트는 아직 E2E 봉투 규약 밖이라 평문으로 보낸다
        // (snapshot은 요약/마스킹·민감 앱 차단이 적용된 것만 올라간다).
        RelayClient client = new RelayClient(Config.relayUrl(ctx), Config.deviceToken(ctx),
                Config.pairId(ctx), Config.appVersion(ctx));
        // 예외에서만 화면을 올린다.
        // 기본(diff)은 기존 호환성을 유지하면서 action_menu(page_brief+번호 메뉴)를 함께 싣고,
        // checkpoint_mode="menu"일 때는 가벼운 page_brief+번호 메뉴만 보내 토큰·지연을 줄인다.
        String cpMode = step.optString("checkpoint_mode", "diff");
        JSONObject snapshot;
        if (hand == null) {
            snapshot = null;
        } else if (InstallMode.active(ctx)) {
            snapshot = installModeSnapshot(ctx, hand, false);
        } else if ("menu".equals(cpMode)) {
            snapshot = ActionMenu.build(hand);
        } else {
            snapshot = hand.snapshot(cpMode, 0);
            try {
                JSONObject menu = ActionMenu.build(hand);
                snapshot.put("action_menu", menu);
                if (!snapshot.has("page_brief") && menu.has("page_brief")) {
                    snapshot.put("page_brief", menu.optJSONObject("page_brief"));
                }
            } catch (Exception ignored) {
                // 메뉴 첨부 실패가 기존 checkpoint 에스컬레이션을 막지 않게 둔다.
            }
        }
        out.put("checkpoint_mode", cpMode);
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
            Thread.sleep(100);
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
