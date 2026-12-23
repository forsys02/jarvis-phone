package com.binu.nyangson;

import android.app.AlarmManager;
import android.app.PendingIntent;
import android.content.Context;
import android.content.Intent;
import android.os.Build;

import org.json.JSONArray;
import org.json.JSONObject;

import java.util.Calendar;

/** 시간 트리거 예약. 정확 알람 권한 없으면 부정확으로 폴백하고 표시한다. */
final class RoutineScheduler {
    static final String ACTION_FIRE = "com.binu.nyangson.ROUTINE_FIRE";

    private RoutineScheduler() {}

    static void scheduleAll(Context c) {
        JSONArray arr = RoutineStore.all(c);
        for (int i = 0; i < arr.length(); i++) {
            JSONObject r = arr.optJSONObject(i);
            if (r != null) schedule(c, r);
        }
    }

    static void schedule(Context c, JSONObject routine) {
        String id = routine.optString("id", "");
        AlarmManager am = c.getSystemService(AlarmManager.class);
        PendingIntent pi = pendingIntent(c, id);
        am.cancel(pi);
        if (!routine.optBoolean("enabled", true)) return;
        long next = nextTriggerMillis(routine, System.currentTimeMillis());
        if (next <= 0) return;
        boolean exact = Build.VERSION.SDK_INT < 31 || am.canScheduleExactAlarms();
        try {
            if (exact) {
                am.setExactAndAllowWhileIdle(AlarmManager.RTC_WAKEUP, next, pi);
            } else {
                am.setAndAllowWhileIdle(AlarmManager.RTC_WAKEUP, next, pi);
            }
            routine.put("next_run_at", next / 1000L);
            routine.put("exact_alarm", exact);
            RoutineStore.upsert(c, routine);
        } catch (Exception ignored) {}
    }

    static void cancel(Context c, String id) {
        AlarmManager am = c.getSystemService(AlarmManager.class);
        am.cancel(pendingIntent(c, id));
    }

    private static PendingIntent pendingIntent(Context c, String id) {
        Intent i = new Intent(c, RoutineReceiver.class)
                .setAction(ACTION_FIRE)
                .putExtra("routine_id", id);
        return PendingIntent.getBroadcast(c, id.hashCode(), i,
                PendingIntent.FLAG_UPDATE_CURRENT | PendingIntent.FLAG_IMMUTABLE);
    }

    /** days: 1=월..7=일, 비면 매일. 다음 발생 시각(ms), 없으면 -1. */
    static long nextTriggerMillis(JSONObject routine, long nowMs) {
        JSONObject trigger = routine.optJSONObject("trigger");
        if (trigger == null || !"time".equals(trigger.optString("type", ""))) return -1;
        String time = trigger.optString("time", "");
        String[] parts = time.split(":");
        if (parts.length != 2) return -1;
        int hour, minute;
        try {
            hour = Integer.parseInt(parts[0]);
            minute = Integer.parseInt(parts[1]);
        } catch (NumberFormatException e) {
            return -1;
        }
        JSONArray days = trigger.optJSONArray("days");
        for (int add = 0; add < 8; add++) {
            Calendar cal = Calendar.getInstance();
            cal.setTimeInMillis(nowMs);
            cal.add(Calendar.DAY_OF_YEAR, add);
            cal.set(Calendar.HOUR_OF_DAY, hour);
            cal.set(Calendar.MINUTE, minute);
            cal.set(Calendar.SECOND, 0);
            cal.set(Calendar.MILLISECOND, 0);
            if (cal.getTimeInMillis() <= nowMs) continue;
            if (days != null && days.length() > 0) {
                int dow = cal.get(Calendar.DAY_OF_WEEK); // 1=일..7=토
                int iso = dow == Calendar.SUNDAY ? 7 : dow - 1; // 1=월..7=일
                boolean hit = false;
                for (int i = 0; i < days.length(); i++) {
                    if (days.optInt(i, 0) == iso) hit = true;
                }
                if (!hit) continue;
            }
            return cal.getTimeInMillis();
        }
        return -1;
    }
}
