package com.binu.nyangson;

import android.app.AlarmManager;
import android.app.PendingIntent;
import android.app.RemoteInput;
import android.content.BroadcastReceiver;
import android.content.Context;
import android.content.Intent;
import android.os.Bundle;
import android.os.SystemClock;

/**
 * page2 부스터 수신기: 페어링 코드 알림 답장 + 재부팅 복구 재시도.
 * 코드는 받는 즉시 페어링에만 쓰고 저장하지 않는다.
 */
public class BoosterReceiver extends BroadcastReceiver {
    static final String ACTION_BOOT_RETRY = "com.binu.nyangson.BOOSTER_BOOT_RETRY";
    private static final String EXTRA_ATTEMPT = "attempt";

    @Override
    public void onReceive(Context context, Intent intent) {
        Context app = context.getApplicationContext();
        String action = intent == null ? "" : intent.getAction();
        if (Booster.ACTION_PAIR_REPLY.equals(action)) {
            Bundle results = RemoteInput.getResultsFromIntent(intent);
            CharSequence code = results == null ? null
                    : results.getCharSequence("pair_code");
            Booster.cancelPairNotification(app);
            if (code == null) return;
            final PendingResult pending = goAsync();
            new Thread(() -> {
                try {
                    // "123456" 또는 "123456 37119" / "123456:37119"
                    String raw = code.toString().trim();
                    String[] parts = raw.split("[\\s:]+");
                    int port = -1;
                    if (parts.length > 1) {
                        try { port = Integer.parseInt(parts[1]); }
                        catch (NumberFormatException ignored) {}
                    }
                    AdbManager.get(app).pairWithCode(parts[0], port);
                    Booster.notifyResult(app, "냥손 무선디버깅 페어링 완료",
                            "내장 ADB가 연결됐어요. page2에서 상태를 확인하세요.");
                } catch (Exception e) {
                    Booster.notifyResult(app, "냥손 페어링 실패",
                            e.getMessage() == null ? "다시 시도해주세요" : e.getMessage());
                } finally {
                    pending.finish();
                }
            }, "nyangson-booster-pair").start();
            return;
        }
        if (ACTION_BOOT_RETRY.equals(action)) {
            int attempt = intent.getIntExtra(EXTRA_ATTEMPT, 0);
            final PendingResult pending = goAsync();
            new Thread(() -> {
                try {
                    if (!Booster.bootRecover(app)) return;
                    boolean ok = AdbManager.get(app).recoverAfterBoot();
                    if (!ok && attempt < 4) {
                        scheduleRetry(app, attempt + 1);
                    }
                } finally {
                    pending.finish();
                }
            }, "nyangson-booster-boot").start();
        }
    }

    /** 부팅 직후: Wi-Fi 연결을 기다리며 30초→2분→5분 간격으로 재시도한다. */
    static void scheduleBootRecovery(Context ctx) {
        if (!Booster.bootRecover(ctx)) return;
        scheduleRetry(ctx, 0);
    }

    private static void scheduleRetry(Context ctx, int attempt) {
        long[] delays = {30_000L, 60_000L, 120_000L, 300_000L, 300_000L};
        long delay = delays[Math.min(attempt, delays.length - 1)];
        AlarmManager am = ctx.getSystemService(AlarmManager.class);
        Intent i = new Intent(ctx, BoosterReceiver.class)
                .setAction(ACTION_BOOT_RETRY)
                .putExtra(EXTRA_ATTEMPT, attempt);
        PendingIntent pi = PendingIntent.getBroadcast(ctx, 7000 + attempt, i,
                PendingIntent.FLAG_UPDATE_CURRENT | PendingIntent.FLAG_IMMUTABLE);
        try {
            am.setAndAllowWhileIdle(AlarmManager.ELAPSED_REALTIME_WAKEUP,
                    SystemClock.elapsedRealtime() + delay, pi);
        } catch (Exception ignored) {}
    }
}
