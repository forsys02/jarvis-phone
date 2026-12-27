package com.binu.nyangson;

import android.content.Context;
import android.content.SharedPreferences;
import android.graphics.Rect;

import org.json.JSONObject;

import java.util.ArrayList;
import java.util.HashMap;
import java.util.Iterator;
import java.util.List;
import java.util.Locale;
import java.util.Map;

/**
 * 의존성 없는 경량 라벨 휴리스틱 + SharedPreferences 로컬 캐시.
 * 텍스트/설명이 비어 있는 아이콘 버튼에 대해
 *  1) ocr_cache (릴레이 OCR 결과 캐시)
 *  2) id_hint   (resource-id 정확 토큰 매칭)
 *  3) pos_hint  (위치/크기 보조 추정)
 *  4) unknown
 * 순으로 출처 태그와 함께 추정 라벨을 돌려준다.
 * 비밀번호 노드는 절대 캐시하지 않는다.
 */
final class LabelHeuristic {

    static final String PREFS_NAME = "nyangson_label_cache";
    static final String KEY_MAP = "entries_json";
    static final int MAX_CACHE_ENTRIES = 400;
    private static final int BOUNDS_BUCKET_PX = 24;

    static final String SRC_OCR_CACHE = "ocr_cache";
    static final String SRC_ID_HINT = "id_hint";
    static final String SRC_POS_HINT = "pos_hint";
    static final String SRC_UNKNOWN = "unknown";

    static final class Result {
        final String label;
        final String source;

        Result(String label, String source) {
            this.label = label == null ? "" : label;
            this.source = source == null ? SRC_UNKNOWN : source;
        }
    }

    private static final Map<String, String> TOKEN_MAP = new HashMap<>();

    static {
        putAll("닫기", "close", "dismiss", "cancel");
        putAll("뒤로", "back", "prev", "previous", "up");
        putAll("검색", "search", "find");
        putAll("장바구니", "cart", "basket", "bag");
        putAll("공유", "share");
        putAll("메뉴", "menu", "more", "overflow");
        putAll("설정", "setting", "settings", "config", "gear");
        putAll("홈", "home");
        putAll("찜", "like", "heart", "wish", "wishlist", "fav", "favorite", "favourite");
        putAll("필터/정렬", "filter", "sort");
    }

    private static void putAll(String label, String... tokens) {
        for (String t : tokens) TOKEN_MAP.put(t, label);
    }

    private LabelHeuristic() {}

    /**
     * resource-id를 '_', '-', '.', '/', ':' 및 camelCase 경계로 분리해
     * 소문자 정확 토큰 리스트로 만든다(부분 문자열 오탐 방지).
     */
    static List<String> tokenizeResourceId(String resourceId) {
        List<String> out = new ArrayList<>();
        if (resourceId == null || resourceId.isEmpty()) return out;
        String tail = resourceId;
        int slash = tail.indexOf(":id/");
        if (slash >= 0) tail = tail.substring(slash + 4);
        String splitCamel = tail.replaceAll("([a-z0-9])([A-Z])", "$1_$2");
        String[] parts = splitCamel.split("[_\\-./:\\s]+");
        for (String p : parts) {
            String tok = p.trim().toLowerCase(Locale.ROOT);
            if (!tok.isEmpty()) out.add(tok);
        }
        return out;
    }

    static Result inferFromResourceId(String resourceId) {
        List<String> tokens = tokenizeResourceId(resourceId);
        if (tokens.isEmpty()) return null;
        // popup + close 복합 조합 우선 처리
        if (tokens.contains("popup") && tokens.contains("close")) {
            return new Result("닫기", SRC_ID_HINT);
        }
        for (String tok : tokens) {
            String mapped = TOKEN_MAP.get(tok);
            if (mapped != null) return new Result(mapped, SRC_ID_HINT);
        }
        return null;
    }

    static Result inferFromPosition(Rect bounds, int screenW, int screenH) {
        if (bounds == null || screenW <= 0 || screenH <= 0) {
            return new Result("", SRC_UNKNOWN);
        }
        int bw = bounds.width();
        int bh = bounds.height();
        if (bw <= 0 || bh <= 0) return new Result("", SRC_UNKNOWN);
        int cx = bounds.centerX();
        if (bounds.top < (int) (screenH * 0.14f) && bw <= (int) (screenW * 0.22f)) {
            if (cx < (int) (screenW * 0.22f)) return new Result("뒤로/메뉴", SRC_POS_HINT);
            if (cx > (int) (screenW * 0.78f)) return new Result("메뉴/닫기", SRC_POS_HINT);
        }
        if (bounds.bottom > (int) (screenH * 0.88f) && bw <= (int) (screenW * 0.30f)) {
            return new Result("하단 탭", SRC_POS_HINT);
        }
        return new Result("", SRC_UNKNOWN);
    }

    static Result infer(Context ctx, String pkg, String resourceId, Rect bounds,
                        int screenW, int screenH, boolean isPassword) {
        if (isPassword) return new Result("***", SRC_UNKNOWN);
        String cached = getCachedLabel(ctx, pkg, resourceId, bounds, false);
        if (cached != null && !cached.isEmpty()) {
            return new Result(cached, SRC_OCR_CACHE);
        }
        Result byId = inferFromResourceId(resourceId);
        if (byId != null) return byId;
        return inferFromPosition(bounds, screenW, screenH);
    }

    private static int bucket(int v) {
        return Math.round(v / (float) BOUNDS_BUCKET_PX) * BOUNDS_BUCKET_PX;
    }

    static String cacheKey(String pkg, String resourceId, Rect bounds) {
        String p = pkg == null ? "" : pkg.trim();
        if (resourceId != null && !resourceId.trim().isEmpty()) {
            return p + "|" + resourceId.trim();
        }
        if (bounds == null) return p + "|unknown";
        return p + "|b:" + bucket(bounds.left) + "," + bucket(bounds.top)
                + "," + bucket(bounds.right) + "," + bucket(bounds.bottom);
    }

    private static SharedPreferences prefs(Context ctx) {
        return ctx.getSharedPreferences(PREFS_NAME, Context.MODE_PRIVATE);
    }

    static synchronized String getCachedLabel(Context ctx, String pkg,
                                                String resourceId, Rect bounds,
                                                boolean isPassword) {
        if (ctx == null || isPassword || pkg == null || pkg.isEmpty()) return null;
        try {
            String raw = prefs(ctx).getString(KEY_MAP, "{}");
            JSONObject map = new JSONObject(raw);
            String key = cacheKey(pkg, resourceId, bounds);
            String val = map.optString(key, "");
            return val.isEmpty() ? null : val;
        } catch (Exception ignored) {
            return null;
        }
    }

    static synchronized boolean putCachedLabel(Context ctx, String pkg,
                                                 String resourceId, Rect bounds,
                                                 boolean isPassword, String label) {
        if (ctx == null || isPassword || pkg == null || pkg.trim().isEmpty()) {
            return false;
        }
        String clean = label == null ? "" : label.trim();
        if (clean.isEmpty() || "***".equals(clean)) return false;
        if (clean.length() > 64) clean = clean.substring(0, 64);
        try {
            String raw = prefs(ctx).getString(KEY_MAP, "{}");
            JSONObject map = new JSONObject(raw);
            String key = cacheKey(pkg, resourceId, bounds);
            map.put(key, clean);
            while (map.length() > MAX_CACHE_ENTRIES) {
                Iterator<String> it = map.keys();
                if (!it.hasNext()) break;
                map.remove(it.next());
            }
            prefs(ctx).edit().putString(KEY_MAP, map.toString()).apply();
            return true;
        } catch (Exception ignored) {
            return false;
        }
    }
}
