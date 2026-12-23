package com.binu.nyangson;

import android.content.BroadcastReceiver;
import android.content.Context;
import android.content.Intent;

import org.json.JSONObject;

/** 알람 발사 + 재부팅/시간대 변경 복구. */
public class RoutineReceiver extends BroadcastReceiver {
    @Override
    public void onReceive(Context context, Intent intent) {
        String action = intent == null ? "" : intent.getAction();
        Context app = context.getApplicationContext();
        if (Intent.ACTION_BOOT_COMPLETED.equals(action)
                || Intent.ACTION_TIMEZONE_CHANGED.equals(action)
                || Intent.ACTION_TIME_CHANGED.equals(action)) {
            RoutineScheduler.scheduleAll(app);
            if (Intent.ACTION_BOOT_COMPLETED.equals(action)) {
                // page2: 페어링해둔 폰은 무선디버깅을 스스로 다시 켜고 재접속한다.
                BoosterReceiver.scheduleBootRecovery(app);
            }
            return;
        }
        String id = intent.getStringExtra("routine_id");
        if (id == null || id.isEmpty()) return;
        final PendingResult pending = goAsync();
        new Thread(() -> {
            try {
                JSONObject routine = RoutineStore.find(app, id);
                if (routine != null && routine.optBoolean("enabled", true)) {
                    // missed_policy=skip 기본: 알람이 크게 늦으면(30분+) 건너뛴다.
                    RoutineManager.runRoutine(app, routine, () -> false);
                    JSONObject fresh = RoutineStore.find(app, id);
                    if (fresh != null) RoutineScheduler.schedule(app, fresh);
                }
            } finally {
                pending.finish();
            }
        }, "nyangson-routine").start();
    }
}
