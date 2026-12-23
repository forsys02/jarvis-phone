package com.binu.nyangson;

import android.accessibilityservice.AccessibilityService;
import android.accessibilityservice.GestureDescription;
import android.content.Intent;
import android.net.Uri;
import android.graphics.Path;
import android.graphics.Rect;
import android.os.Bundle;
import android.view.accessibility.AccessibilityEvent;
import android.view.accessibility.AccessibilityNodeInfo;

import org.json.JSONArray;
import org.json.JSONObject;

import java.util.ArrayDeque;
import java.util.Locale;
import java.util.concurrent.CountDownLatch;
import java.util.concurrent.TimeUnit;

/**
 * 접근성 손. snapshot / tap_text / tap_xy / type_text / back / home / open_app / wait 실행.
 * 위험 텍스트 가드는 풀 수 없게 고정한다 (allow_dangerous 같은 우회 없음).
 */
public class HandService extends AccessibilityService {

    static volatile HandService instance;

    static final int MAX_NODES = 200;

    /** 이 텍스트를 가진 것은 절대 누르지 않는다. */
    private static final String[] DANGER = {
            "구매", "결제", "삭제", "송금", "비밀번호", "패스워드", "인증번호",
            "이체", "출금", "주문하기", "바로구매", "탈퇴", "초기화",
            "password", "passwd", "pay now", "purchase", "delete", "transfer"
    };

    static boolean isDangerous(String s) {
        if (s == null) return false;
        String low = s.toLowerCase(Locale.ROOT);
        for (String d : DANGER) {
            if (low.contains(d)) return true;
        }
        return false;
    }

    @Override
    protected void onServiceConnected() {
        instance = this;
        // 접근성이 다시 켜졌고 사용자가 연결을 원해둔 상태면 릴레이도 되살린다.
        if (Config.configured(this) && Config.desiredOn(this)) {
            try {
                RelayService.start(this);
            } catch (Exception ignored) {
                // 백그라운드 FGS 시작이 막히면 사용자가 앱을 열 때 다시 시작된다.
            }
        }
    }

    @Override
    public void onAccessibilityEvent(AccessibilityEvent event) {
        // 단계1은 폴링+스냅샷 방식이라 이벤트로 할 일이 없다.
    }

    @Override
    public void onInterrupt() {}

    @Override
    public boolean onUnbind(Intent intent) {
        if (instance == this) instance = null;
        return super.onUnbind(intent);
    }

    String currentPackage() {
        AccessibilityNodeInfo root = getRootInActiveWindow();
        if (root == null) return null;
        CharSequence p = root.getPackageName();
        root.recycle();
        return p == null ? null : p.toString();
    }

    // ---------- snapshot ----------

    JSONObject snapshot() throws Exception {
        AccessibilityNodeInfo root = getRootInActiveWindow();
        JSONObject out = new JSONObject();
        if (root == null) {
            out.put("pkg", JSONObject.NULL);
            out.put("nodes", new JSONArray());
            out.put("error", "no_active_window");
            return out;
        }
        out.put("pkg", String.valueOf(root.getPackageName()));
        JSONArray nodes = new JSONArray();
        ArrayDeque<AccessibilityNodeInfo> queue = new ArrayDeque<>();
        queue.add(root);
        boolean truncated = false;
        while (!queue.isEmpty()) {
            AccessibilityNodeInfo n = queue.poll();
            if (nodes.length() >= MAX_NODES) {
                truncated = true;
                n.recycle();
                continue;
            }
            String text = str(n.getText());
            String desc = str(n.getContentDescription());
            // 비밀번호 칸은 text뿐 아니라 desc/hint까지 내용을 절대 내보내지 않는다.
            if (n.isPassword()) { text = "***"; desc = "***"; }
            text = maskSensitive(truncate(text, 200));
            desc = maskSensitive(truncate(desc, 200));
            Rect b = new Rect();
            n.getBoundsInScreen(b);
            boolean interesting = !text.isEmpty() || !desc.isEmpty() || n.isClickable();
            if (interesting && b.width() > 0 && b.height() > 0) {
                JSONObject o = new JSONObject();
                o.put("text", text);
                o.put("desc", desc);
                o.put("cls", shortClass(str(n.getClassName())));
                o.put("bounds", new JSONArray().put(b.left).put(b.top).put(b.right).put(b.bottom));
                o.put("clickable", n.isClickable());
                o.put("enabled", n.isEnabled());
                if (isEditable(n)) o.put("editable", true);
                if (n.isScrollable()) o.put("scrollable", true);
                if (n.isFocused()) o.put("focused", true);
                String hint = n.isPassword() ? "***" : maskSensitive(truncate(str(n.getHintText()), 200));
                if (!hint.isEmpty()) o.put("hint", hint);
                if (n.isPassword()) o.put("password", true);
                nodes.put(o);
            }
            for (int i = 0; i < n.getChildCount(); i++) {
                AccessibilityNodeInfo child = n.getChild(i);
                if (child != null) queue.add(child);
            }
            n.recycle();
        }
        out.put("nodes", nodes);
        out.put("truncated", truncated);
        return out;
    }

    /**
     * 설치 모드용 요약 snapshot: 클릭 가능/입력칸/라벨만, 입력값 제외,
     * 비밀번호·민감 패턴 마스킹, 긴 본문 절단. 전체 덤프보다 노출이 적다.
     */
    JSONObject snapshotSummary() throws Exception {
        AccessibilityNodeInfo root = getRootInActiveWindow();
        JSONObject out = new JSONObject();
        out.put("mode", "summary");
        out.put("captured_at", System.currentTimeMillis());
        if (root == null) {
            out.put("pkg", JSONObject.NULL);
            out.put("nodes", new JSONArray());
            out.put("error", "no_active_window");
            return out;
        }
        out.put("pkg", String.valueOf(root.getPackageName()));
        JSONArray nodes = new JSONArray();
        ArrayDeque<AccessibilityNodeInfo> queue = new ArrayDeque<>();
        queue.add(root);
        boolean truncated = false;
        StringBuilder hashSeed = new StringBuilder();
        while (!queue.isEmpty()) {
            AccessibilityNodeInfo n = queue.poll();
            Rect b = new Rect();
            n.getBoundsInScreen(b);
            boolean editable = isEditable(n);
            String text = n.isPassword() || editable ? "" : maskSensitive(truncate(str(n.getText()), 80));
            String desc = n.isPassword() ? "***" : maskSensitive(truncate(str(n.getContentDescription()), 80));
            boolean interesting = n.isClickable() || editable || !text.isEmpty() || !desc.isEmpty();
            if (interesting && b.width() > 0 && b.height() > 0) {
                if (nodes.length() >= 80) {
                    truncated = true;
                } else {
                    JSONObject o = new JSONObject();
                    if (!text.isEmpty()) o.put("text", text);
                    if (!desc.isEmpty()) o.put("desc", desc);
                    o.put("cls", shortClass(str(n.getClassName())));
                    o.put("bounds", new JSONArray().put(b.left).put(b.top).put(b.right).put(b.bottom));
                    o.put("clickable", n.isClickable());
                    o.put("enabled", n.isEnabled());
                    if (editable) o.put("editable", true);
                    if (n.isPassword()) o.put("password", true);
                    String hint = n.isPassword() ? "***" : maskSensitive(truncate(str(n.getHintText()), 80));
                    if (!hint.isEmpty()) o.put("hint", hint);
                    nodes.put(o);
                    hashSeed.append(text).append('|').append(desc).append(';');
                }
            }
            for (int i = 0; i < n.getChildCount(); i++) {
                AccessibilityNodeInfo child = n.getChild(i);
                if (child != null) queue.add(child);
            }
            n.recycle();
        }
        out.put("nodes", nodes);
        out.put("truncated", truncated);
        out.put("screen_hash", Integer.toHexString(hashSeed.toString().hashCode()));
        return out;
    }

    private static String truncate(String s, int max) {
        if (s == null) return "";
        return s.length() <= max ? s : s.substring(0, max) + "…";
    }

    /** 이메일·전화·긴 숫자열(카드/계좌처럼 보이는 것) 마스킹. */
    static String maskSensitive(String s) {
        if (s == null || s.isEmpty()) return s == null ? "" : s;
        s = s.replaceAll("[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\\.[A-Za-z]{2,}", "***@***");
        s = s.replaceAll("01[016789][- ]?\\d{3,4}[- ]?\\d{4}", "***-****-****");
        s = s.replaceAll("\\d[\\d -]{11,}\\d", "***");
        return s;
    }

    // ---------- tap ----------

    /** text/desc에 query가 든 노드를 찾아 누른다. exact면 전체 일치만. */
    JSONObject tapText(String query, boolean exact) throws Exception {
        if (query == null || query.isEmpty()) throw new IllegalArgumentException("text required");
        if (isDangerous(query)) throw new SecurityException("danger_guard: " + query);
        AccessibilityNodeInfo root = getRootInActiveWindow();
        if (root == null) throw new IllegalStateException("no_active_window");
        AccessibilityNodeInfo found = findByText(root, query, exact);
        if (found == null) {
            root.recycle();
            throw new IllegalStateException("not_found: " + query);
        }
        String matched = str(found.getText());
        if (matched.isEmpty()) matched = str(found.getContentDescription());
        if (isDangerous(matched)) {
            found.recycle();
            root.recycle();
            throw new SecurityException("danger_guard: " + matched);
        }
        Rect b = new Rect();
        found.getBoundsInScreen(b);
        boolean clicked = clickNodeOrAncestor(found);
        found.recycle();
        root.recycle();
        if (!clicked) clicked = dispatchTap(b.centerX(), b.centerY());
        JSONObject out = new JSONObject();
        out.put("tapped_text", matched);
        out.put("x", b.centerX());
        out.put("y", b.centerY());
        out.put("ok", clicked);
        if (!clicked) throw new IllegalStateException("tap_failed: " + query);
        return out;
    }

    /**
     * 유튜브 검색 결과에서 query에 맞는 첫 영상 카드를 찾아 누른다.
     * 검색창(편집 가능/상단 영역)은 제외하고, 가장 긴 토큰(예: 뉴스공장)을
     * 핵심어로 삼아 제목·채널명이 든 넓은 카드를 우선한다.
     * 결과가 아직 안 떴으면 not_found를 던져 호출자가 짧게 폴링하게 한다.
     */
    JSONObject tapVideoResult(String query) throws Exception {
        if (query == null || query.trim().isEmpty()) {
            throw new IllegalArgumentException("query required");
        }
        if (isDangerous(query)) throw new SecurityException("danger_guard: " + query);
        String[] tokens = query.trim().split("\\s+");
        String key = tokens[0];
        for (String t : tokens) if (t.length() > key.length()) key = t;
        AccessibilityNodeInfo root = getRootInActiveWindow();
        if (root == null) throw new IllegalStateException("no_active_window");
        try {
            Rect rootBounds = new Rect();
            root.getBoundsInScreen(rootBounds);
            int headerCut = rootBounds.top + Math.max(80, rootBounds.height() / 10);
            AccessibilityNodeInfo best = null;
            String bestLabel = "";
            Rect bestBounds = null;
            int bestScore = Integer.MIN_VALUE;
            ArrayDeque<AccessibilityNodeInfo> queue = new ArrayDeque<>();
            queue.add(AccessibilityNodeInfo.obtain(root));
            while (!queue.isEmpty()) {
                AccessibilityNodeInfo n = queue.poll();
                Rect b = new Rect();
                n.getBoundsInScreen(b);
                String text = n.isPassword() ? "" : str(n.getText());
                String desc = str(n.getContentDescription());
                String label = text.isEmpty() ? desc : text;
                boolean candidate = !n.isPassword() && !isEditable(n) && n.isEnabled()
                        && b.width() > rootBounds.width() / 3 && b.height() > 0
                        && b.top >= headerCut
                        && (text.contains(key) || desc.contains(key))
                        && !isDangerous(label);
                if (candidate) {
                    int score = 50;
                    boolean all = true;
                    for (String t : tokens) {
                        if (!text.contains(t) && !desc.contains(t)) all = false;
                    }
                    if (all) score += 40;
                    if (n.isClickable()) score += 20;
                    score += (int) Math.min(20, (long) b.width() * b.height() / 100_000L);
                    score -= Math.max(0, b.top - headerCut) / 60; // 위쪽 결과 우선
                    if (score > bestScore) {
                        if (best != null) best.recycle();
                        best = AccessibilityNodeInfo.obtain(n);
                        bestLabel = label;
                        bestBounds = new Rect(b);
                        bestScore = score;
                    }
                }
                for (int i = 0; i < n.getChildCount(); i++) {
                    AccessibilityNodeInfo child = n.getChild(i);
                    if (child != null) queue.add(child);
                }
                n.recycle();
            }
            if (best == null) throw new IllegalStateException("not_found: " + key);
            boolean clicked = clickNodeOrAncestor(best);
            best.recycle();
            if (!clicked) clicked = dispatchTap(bestBounds.centerX(), bestBounds.centerY());
            if (!clicked) throw new IllegalStateException("tap_failed: " + query);
            JSONObject out = new JSONObject();
            out.put("tapped_text", bestLabel);
            out.put("x", bestBounds.centerX());
            out.put("y", bestBounds.centerY());
            out.put("score", bestScore);
            out.put("ok", true);
            return out;
        } finally {
            root.recycle();
        }
    }

    JSONObject tapXy(int x, int y) throws Exception {
        // 좌표 아래 노드의 글자가 위험하면 좌표 탭으로도 우회 못 한다.
        AccessibilityNodeInfo root = getRootInActiveWindow();
        if (root != null) {
            String danger = dangerTextAt(root, x, y);
            root.recycle();
            if (danger != null) throw new SecurityException("danger_guard: " + danger);
        }
        if (!dispatchTap(x, y)) throw new IllegalStateException("tap_failed_xy");
        JSONObject out = new JSONObject();
        out.put("x", x);
        out.put("y", y);
        out.put("ok", true);
        return out;
    }


    // ---------- type ----------

    /**
     * 텍스트 입력. target(라벨/힌트/설명 부분 일치)이 있으면 그 입력칸,
     * 없으면 포커스된 입력칸, 그래도 없으면 첫 입력칸에 쓴다.
     * clear=false면 기존 글 뒤에 붙이고, true면 통째로 바꾼다.
     * 비밀번호 칸과 위험 라벨(비밀번호/인증번호 등) 칸은 절대 쓰지 않는다.
     */
    JSONObject typeText(String value, String target, boolean clear) throws Exception {
        if (value == null) value = "";
        if (value.length() > 2000) throw new IllegalArgumentException("value_too_long");
        if (value.isEmpty() && !clear) throw new IllegalArgumentException("value_required");
        if (target != null && isDangerous(target)) {
            throw new SecurityException("danger_guard: " + target);
        }
        AccessibilityNodeInfo root = getRootInActiveWindow();
        if (root == null) throw new IllegalStateException("no_active_window");
        AccessibilityNodeInfo field = findEditable(root, target == null ? "" : target.trim());
        root.recycle();
        if (field == null) throw new IllegalStateException("editable_not_found"
                + (target == null || target.isEmpty() ? "" : ": " + target));
        try {
            if (field.isPassword()) {
                throw new SecurityException("danger_blocked_password_field");
            }
            String label = str(field.getContentDescription());
            if (label.isEmpty()) label = str(field.getHintText());
            if (isDangerous(label)) throw new SecurityException("danger_guard: " + label);

            String existing = str(field.getText());
            String hint = str(field.getHintText());
            if (existing.equals(hint)) existing = "";
            String newText = clear ? value : existing + value;

            if (!field.isFocused()) field.performAction(AccessibilityNodeInfo.ACTION_FOCUS);
            Bundle args = new Bundle();
            args.putCharSequence(
                    AccessibilityNodeInfo.ACTION_ARGUMENT_SET_TEXT_CHARSEQUENCE, newText);
            boolean ok = field.performAction(AccessibilityNodeInfo.ACTION_SET_TEXT, args);
            if (!ok) throw new IllegalStateException("type_failed");

            field.refresh();
            String after = str(field.getText());
            boolean verified = after.equals(newText)
                    || (!value.isEmpty() && after.contains(value));
            if (!verified) throw new IllegalStateException("type_verify_failed");

            Rect b = new Rect();
            field.getBoundsInScreen(b);
            JSONObject out = new JSONObject();
            out.put("ok", true);
            out.put("typed_chars", value.length());
            out.put("mode", clear ? "replace" : "append");
            out.put("verified", true);
            out.put("field_cls", shortClass(str(field.getClassName())));
            out.put("bounds", new JSONArray().put(b.left).put(b.top).put(b.right).put(b.bottom));
            return out;
        } finally {
            field.recycle();
        }
    }

    private static boolean isEditable(AccessibilityNodeInfo n) {
        if (n.isEditable()) return true;
        String cls = str(n.getClassName());
        return cls.endsWith("EditText");
    }

    private AccessibilityNodeInfo findEditable(AccessibilityNodeInfo root, String target) {
        ArrayDeque<AccessibilityNodeInfo> queue = new ArrayDeque<>();
        queue.add(AccessibilityNodeInfo.obtain(root));
        AccessibilityNodeInfo best = null;
        int bestScore = -1;
        boolean passwordOnly = false;
        while (!queue.isEmpty()) {
            AccessibilityNodeInfo n = queue.poll();
            Rect b = new Rect();
            n.getBoundsInScreen(b);
            if (isEditable(n) && n.isEnabled() && b.width() > 0 && b.height() > 0) {
                String text = n.isPassword() ? "" : str(n.getText());
                String desc = str(n.getContentDescription());
                String hint = str(n.getHintText());
                String viewId = str(n.getViewIdResourceName());
                boolean targetHit = target.isEmpty()
                        || text.contains(target) || desc.contains(target)
                        || hint.contains(target) || viewId.contains(target);
                if (targetHit) {
                    if (n.isPassword()) {
                        passwordOnly = true;
                    } else {
                        int score = 0;
                        if (n.isFocused()) score += 40;
                        if (!target.isEmpty()) {
                            if (desc.equals(target) || hint.equals(target)) score += 30;
                            else score += 10;
                        }
                        if (score > bestScore) {
                            if (best != null) best.recycle();
                            best = AccessibilityNodeInfo.obtain(n);
                            bestScore = score;
                        }
                    }
                }
            }
            for (int i = 0; i < n.getChildCount(); i++) {
                AccessibilityNodeInfo child = n.getChild(i);
                if (child != null) queue.add(child);
            }
            n.recycle();
        }
        if (best == null && passwordOnly) {
            throw new SecurityException("danger_blocked_password_field");
        }
        return best;
    }

    private boolean dispatchTap(int x, int y) throws Exception {
        Path path = new Path();
        path.moveTo(x, y);
        GestureDescription gesture = new GestureDescription.Builder()
                .addStroke(new GestureDescription.StrokeDescription(path, 0, 60))
                .build();
        final CountDownLatch latch = new CountDownLatch(1);
        final boolean[] ok = {false};
        boolean dispatched = dispatchGesture(gesture, new GestureResultCallback() {
            @Override public void onCompleted(GestureDescription g) { ok[0] = true; latch.countDown(); }
            @Override public void onCancelled(GestureDescription g) { latch.countDown(); }
        }, null);
        if (!dispatched) return false;
        latch.await(3, TimeUnit.SECONDS);
        return ok[0];
    }

    private boolean clickNodeOrAncestor(AccessibilityNodeInfo node) {
        AccessibilityNodeInfo cur = AccessibilityNodeInfo.obtain(node);
        for (int depth = 0; depth < 6 && cur != null; depth++) {
            if (cur.isClickable() && cur.isEnabled()) {
                boolean ok = cur.performAction(AccessibilityNodeInfo.ACTION_CLICK);
                cur.recycle();
                return ok;
            }
            AccessibilityNodeInfo parent = cur.getParent();
            cur.recycle();
            cur = parent;
        }
        if (cur != null) cur.recycle();
        return false;
    }

    private AccessibilityNodeInfo findByText(AccessibilityNodeInfo root, String query, boolean exact) {
        ArrayDeque<AccessibilityNodeInfo> queue = new ArrayDeque<>();
        queue.add(AccessibilityNodeInfo.obtain(root));
        AccessibilityNodeInfo partial = null;
        while (!queue.isEmpty()) {
            AccessibilityNodeInfo n = queue.poll();
            String text = n.isPassword() ? "" : str(n.getText());
            String desc = str(n.getContentDescription());
            boolean hit = exact
                    ? (text.equals(query) || desc.equals(query))
                    : (text.contains(query) || desc.contains(query));
            if (hit && n.isEnabled()) {
                Rect b = new Rect();
                n.getBoundsInScreen(b);
                if (b.width() > 0 && b.height() > 0) {
                    // 정확히 일치하는 쪽을 부분 일치보다 우선한다.
                    if (text.equals(query) || desc.equals(query)) {
                        drain(queue);
                        if (partial != null) partial.recycle();
                        return n;
                    }
                    if (partial == null) partial = AccessibilityNodeInfo.obtain(n);
                }
            }
            for (int i = 0; i < n.getChildCount(); i++) {
                AccessibilityNodeInfo child = n.getChild(i);
                if (child != null) queue.add(child);
            }
            n.recycle();
        }
        return partial;
    }

    private String dangerTextAt(AccessibilityNodeInfo root, int x, int y) {
        ArrayDeque<AccessibilityNodeInfo> queue = new ArrayDeque<>();
        queue.add(AccessibilityNodeInfo.obtain(root));
        String found = null;
        while (!queue.isEmpty()) {
            AccessibilityNodeInfo n = queue.poll();
            Rect b = new Rect();
            n.getBoundsInScreen(b);
            if (b.contains(x, y)) {
                String text = n.isPassword() ? "" : str(n.getText());
                String desc = str(n.getContentDescription());
                if (isDangerous(text)) found = text;
                else if (isDangerous(desc)) found = desc;
                for (int i = 0; i < n.getChildCount(); i++) {
                    AccessibilityNodeInfo child = n.getChild(i);
                    if (child != null) queue.add(child);
                }
            }
            n.recycle();
        }
        return found;
    }

    private void drain(ArrayDeque<AccessibilityNodeInfo> queue) {
        while (!queue.isEmpty()) queue.poll().recycle();
    }


    // ---------- scroll / deep link ----------

    /** direction: down/up/left/right. 스크롤 가능한 노드 액션 우선, 안 되면 스와이프 제스처. */
    JSONObject scroll(String direction, String target) throws Exception {
        String dir = direction == null ? "down" : direction.trim().toLowerCase(Locale.ROOT);
        if (!dir.equals("down") && !dir.equals("up")
                && !dir.equals("left") && !dir.equals("right")) {
            throw new IllegalArgumentException("bad_direction: " + direction);
        }
        boolean forward = dir.equals("down") || dir.equals("right");
        AccessibilityNodeInfo root = getRootInActiveWindow();
        if (root == null) throw new IllegalStateException("no_active_window");
        AccessibilityNodeInfo node = findScrollable(root, target == null ? "" : target.trim());
        Rect bounds = null;
        boolean acted = false;
        if (node != null) {
            bounds = new Rect();
            node.getBoundsInScreen(bounds);
            acted = node.performAction(forward
                    ? AccessibilityNodeInfo.ACTION_SCROLL_FORWARD
                    : AccessibilityNodeInfo.ACTION_SCROLL_BACKWARD);
            node.recycle();
        }
        root.recycle();
        String method = "node";
        if (!acted) {
            // 노드 스크롤이 안 먹는 WebView/캔버스 폴백: 화면 중앙 스와이프.
            Rect area = bounds;
            if (area == null || area.width() <= 0) {
                android.util.DisplayMetrics dm = getResources().getDisplayMetrics();
                area = new Rect(0, 0, dm.widthPixels, dm.heightPixels);
            }
            int cx = area.centerX(), cy = area.centerY();
            int dx = (int) (area.width() * 0.35), dy = (int) (area.height() * 0.35);
            int x1 = cx, y1 = cy, x2 = cx, y2 = cy;
            if (dir.equals("down")) { y1 = cy + dy; y2 = cy - dy; }
            else if (dir.equals("up")) { y1 = cy - dy; y2 = cy + dy; }
            else if (dir.equals("right")) { x1 = cx + dx; x2 = cx - dx; }
            else { x1 = cx - dx; x2 = cx + dx; }
            acted = dispatchSwipe(x1, y1, x2, y2);
            method = "swipe";
        }
        if (!acted) throw new IllegalStateException("scroll_failed: " + dir);
        JSONObject out = new JSONObject();
        out.put("ok", true);
        out.put("direction", dir);
        out.put("method", method);
        return out;
    }

    private AccessibilityNodeInfo findScrollable(AccessibilityNodeInfo root, String target) {
        ArrayDeque<AccessibilityNodeInfo> queue = new ArrayDeque<>();
        queue.add(AccessibilityNodeInfo.obtain(root));
        AccessibilityNodeInfo best = null;
        long bestArea = -1;
        while (!queue.isEmpty()) {
            AccessibilityNodeInfo n = queue.poll();
            Rect b = new Rect();
            n.getBoundsInScreen(b);
            if (n.isScrollable() && n.isEnabled() && b.width() > 0 && b.height() > 0) {
                String label = str(n.getText()) + " " + str(n.getContentDescription());
                boolean hit = target.isEmpty() || label.contains(target);
                long area = (long) b.width() * b.height();
                // target 지정 시 일치 노드, 아니면 가장 큰 스크롤 영역.
                if (hit && (target.isEmpty() ? area > bestArea : best == null)) {
                    if (best != null) best.recycle();
                    best = AccessibilityNodeInfo.obtain(n);
                    bestArea = area;
                }
            }
            for (int i = 0; i < n.getChildCount(); i++) {
                AccessibilityNodeInfo child = n.getChild(i);
                if (child != null) queue.add(child);
            }
            n.recycle();
        }
        return best;
    }

    private boolean dispatchSwipe(int x1, int y1, int x2, int y2) throws Exception {
        Path path = new Path();
        path.moveTo(x1, y1);
        path.lineTo(x2, y2);
        GestureDescription gesture = new GestureDescription.Builder()
                .addStroke(new GestureDescription.StrokeDescription(path, 0, 350))
                .build();
        final CountDownLatch latch = new CountDownLatch(1);
        final boolean[] ok = {false};
        boolean dispatched = dispatchGesture(gesture, new GestureResultCallback() {
            @Override public void onCompleted(GestureDescription g) { ok[0] = true; latch.countDown(); }
            @Override public void onCancelled(GestureDescription g) { latch.countDown(); }
        }, null);
        if (!dispatched) return false;
        latch.await(3, TimeUnit.SECONDS);
        return ok[0];
    }

    /** 딥링크 열기. 위험 스킴(file/content/intent/javascript 등)은 거부. */
    JSONObject deepLink(String uri) throws Exception {
        if (uri == null || uri.trim().isEmpty() || uri.length() > 2048) {
            throw new IllegalArgumentException("bad_uri");
        }
        Uri parsed = Uri.parse(uri.trim());
        String scheme = parsed.getScheme() == null ? ""
                : parsed.getScheme().toLowerCase(Locale.ROOT);
        String[] blocked = {"file", "content", "intent", "javascript", "data", "blob", "about"};
        for (String b : blocked) {
            if (b.equals(scheme)) throw new SecurityException("danger_blocked_scheme: " + scheme);
        }
        if (scheme.isEmpty()) throw new IllegalArgumentException("bad_uri_scheme");
        Intent intent = new Intent(Intent.ACTION_VIEW, parsed);
        intent.addFlags(Intent.FLAG_ACTIVITY_NEW_TASK);
        try {
            startActivity(intent);
        } catch (Exception e) {
            throw new IllegalStateException("deep_link_failed: " + e.getMessage());
        }
        JSONObject out = new JSONObject();
        out.put("ok", true);
        out.put("opened_uri_scheme", scheme);
        return out;
    }

    // ---------- 기타 액션 ----------

    boolean global(int action) {
        return performGlobalAction(action);
    }

    JSONObject openApp(String pkg) throws Exception {
        if (pkg == null || pkg.isEmpty()) throw new IllegalArgumentException("pkg required");
        Intent intent = getPackageManager().getLaunchIntentForPackage(pkg);
        if (intent == null) throw new IllegalStateException("app_not_found: " + pkg);
        intent.addFlags(Intent.FLAG_ACTIVITY_NEW_TASK | Intent.FLAG_ACTIVITY_RESET_TASK_IF_NEEDED);
        startActivity(intent);
        JSONObject out = new JSONObject();
        out.put("opened", pkg);
        out.put("ok", true);
        return out;
    }

    boolean hasText(String query) {
        AccessibilityNodeInfo root = getRootInActiveWindow();
        if (root == null) return false;
        AccessibilityNodeInfo found = findByText(root, query, false);
        boolean ok = found != null;
        if (found != null) found.recycle();
        root.recycle();
        return ok;
    }

    private static String str(CharSequence cs) {
        return cs == null ? "" : cs.toString().trim();
    }

    private static String shortClass(String cls) {
        int i = cls.lastIndexOf('.');
        return i >= 0 ? cls.substring(i + 1) : cls;
    }
}
