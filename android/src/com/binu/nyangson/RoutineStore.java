package com.binu.nyangson;

import android.content.Context;

import org.json.JSONArray;
import org.json.JSONObject;

/** 루틴 원본은 폰에 산다. Muse VM이 꺼져 있어도 고정 루틴은 돈다. */
final class RoutineStore {
    private static final String KEY = "routines_json";
    private static final String KEY_AUDIT = "routine_audit_json";
    static final int MAX_ROUTINES = 50;

    private RoutineStore() {}

    static synchronized JSONArray all(Context c) {
        try {
            return new JSONArray(Config.prefs(c).getString(KEY, "[]"));
        } catch (Exception e) {
            return new JSONArray();
        }
    }

    static synchronized JSONObject find(Context c, String id) {
        JSONArray arr = all(c);
        for (int i = 0; i < arr.length(); i++) {
            JSONObject r = arr.optJSONObject(i);
            if (r != null && id.equals(r.optString("id", ""))) return r;
        }
        return null;
    }

    static synchronized void upsert(Context c, JSONObject routine) throws Exception {
        JSONArray arr = all(c);
        String id = routine.optString("id", "");
        JSONArray out = new JSONArray();
        boolean replaced = false;
        for (int i = 0; i < arr.length(); i++) {
            JSONObject r = arr.optJSONObject(i);
            if (r == null) continue;
            if (id.equals(r.optString("id", ""))) {
                out.put(routine);
                replaced = true;
            } else {
                out.put(r);
            }
        }
        if (!replaced) {
            if (out.length() >= MAX_ROUTINES) {
                throw new IllegalStateException("too_many_routines");
            }
            out.put(routine);
        }
        save(c, out);
    }

    static synchronized boolean delete(Context c, String id) {
        JSONArray arr = all(c);
        JSONArray out = new JSONArray();
        boolean removed = false;
        for (int i = 0; i < arr.length(); i++) {
            JSONObject r = arr.optJSONObject(i);
            if (r == null) continue;
            if (id.equals(r.optString("id", ""))) removed = true;
            else out.put(r);
        }
        if (removed) save(c, out);
        return removed;
    }

    static synchronized boolean setEnabled(Context c, String id, boolean enabled)
            throws Exception {
        JSONObject r = find(c, id);
        if (r == null) return false;
        r.put("enabled", enabled);
        upsert(c, r);
        return true;
    }

    static synchronized void markRun(Context c, String id, boolean ok, String detail) {
        try {
            JSONObject r = find(c, id);
            if (r != null) {
                r.put("last_run_at", System.currentTimeMillis() / 1000L);
                r.put("last_ok", ok);
                r.put("last_detail", detail == null ? "" : detail.substring(
                        0, Math.min(200, detail.length())));
                upsert(c, r);
            }
            JSONArray audit;
            try {
                audit = new JSONArray(Config.prefs(c).getString(KEY_AUDIT, "[]"));
            } catch (Exception e) {
                audit = new JSONArray();
            }
            JSONObject entry = new JSONObject();
            entry.put("routine_id", id);
            entry.put("at", System.currentTimeMillis() / 1000L);
            entry.put("ok", ok);
            entry.put("detail", detail == null ? "" : detail);
            audit.put(entry);
            while (audit.length() > 50) audit.remove(0);
            Config.prefs(c).edit().putString(KEY_AUDIT, audit.toString()).apply();
        } catch (Exception ignored) {}
    }

    static JSONArray audit(Context c) {
        try {
            return new JSONArray(Config.prefs(c).getString(KEY_AUDIT, "[]"));
        } catch (Exception e) {
            return new JSONArray();
        }
    }

    private static void save(Context c, JSONArray arr) {
        Config.prefs(c).edit().putString(KEY, arr.toString()).apply();
    }
}
