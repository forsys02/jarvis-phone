package com.binu.nyangson;

import android.app.Notification;
import android.app.NotificationChannel;
import android.app.NotificationManager;
import android.app.PendingIntent;
import android.app.Service;
import android.content.Context;
import android.content.Intent;
import android.content.pm.ServiceInfo;
import android.os.Build;
import android.os.IBinder;

import org.json.JSONObject;

/**
 * 포그라운드 서비스 + 상시 알림(중지 버튼 포함).
 * 릴레이를 폴링해 작업을 받아 실행하고 결과를 POST 한다.
 */
public class RelayService extends Service {

    static final String ACTION_START = "com.binu.nyangson.START";
    static final String ACTION_STOP = "com.binu.nyangson.STOP";
    private static final String CHANNEL = "nyangson_relay";
    private static final int NOTIF_ID = 1;
    private static final long POLL_IDLE_MS = 3_000;
    private static final long POLL_ERROR_MS = 10_000;

    static volatile boolean running;
    static volatile String statusText = "중지됨";

    private volatile boolean stopRequested;
    private Thread worker;

    static void start(Context c) {
        Intent i = new Intent(c, RelayService.class).setAction(ACTION_START);
        if (Build.VERSION.SDK_INT >= 26) c.startForegroundService(i);
        else c.startService(i);
    }

    static void stop(Context c) {
        Intent i = new Intent(c, RelayService.class).setAction(ACTION_STOP);
        c.startService(i);
    }

    @Override
    public int onStartCommand(Intent intent, int flags, int startId) {
        String action = intent == null ? ACTION_START : intent.getAction();
        if (ACTION_STOP.equals(action)) {
            Config.setDesiredOn(this, false);
            stopRequested = true;
            setStatus("중지됨");
            stopForeground(true);
            stopSelf();
            return START_NOT_STICKY;
        }
        if (!Config.configured(this)) {
            setStatus("릴레이 URL/기기 토큰 없음 — 페어링 코드를 입력하세요");
            stopSelf();
            return START_NOT_STICKY;
        }
        Config.setDesiredOn(this, true);
        RoutineScheduler.scheduleAll(this);
        stopRequested = false;
        ensureChannel();
        startForegroundCompat(buildNotification("연결 중…"));
        if (worker == null || !worker.isAlive()) {
            worker = new Thread(this::loop, "nyangson-relay");
            worker.start();
        }
        return START_STICKY;
    }

    private void loop() {
        running = true;
        try {
            while (!stopRequested) {
                try {
                    // 매번 설정을 다시 읽어 재페어링(새 URL/토큰)을 바로 반영한다.
                    if (!Config.configured(this)) {
                        setStatus("릴레이 URL/기기 토큰 없음 — 페어링 코드를 입력하세요");
                        break;
                    }
                    RelayClient client = new RelayClient(
                            Config.relayUrl(this), Config.deviceToken(this));
                    setStatus("대기 중 (릴레이 폴링)");
                    JSONObject task = client.pollTask();
                    if (task == null) {
                        sleep(POLL_IDLE_MS);
                        continue;
                    }
                    String taskId = task.optString("id", "");
                    setStatus("작업 중: " + taskId);
                    updateNotification("작업 중…");
                    JSONObject result = task.optString("action", "").startsWith("routine_")
                            ? RoutineManager.handleTask(this, task)
                            : JobExecutor.executeRelayTask(this, task, () -> stopRequested);
                    client.postResult(taskId, result);
                    setStatus(result.optBoolean("ok", false)
                            ? "작업 완료: " + taskId
                            : "작업 실패: " + result.optString("error", ""));
                    updateNotification("대기 중");
                } catch (RelayClient.UnauthorizedException e) {
                    // 토큰 거부: 재시도해도 안 풀린다. 새 페어링 코드를 받아야 한다.
                    Config.setDesiredOn(this, false);
                    setStatus("기기 토큰 거부됨 — 새 페어링 코드를 입력하세요");
                    stopRequested = true;
                    stopForeground(true);
                    stopSelf();
                    break;
                } catch (Exception e) {
                    if (stopRequested) break;
                    setStatus("연결 오류, 재시도 대기: " + e.getMessage());
                    sleep(POLL_ERROR_MS);
                }
            }
        } finally {
            running = false;
        }
    }

    private void sleep(long ms) {
        try {
            Thread.sleep(ms);
        } catch (InterruptedException ignored) {}
    }

    private void setStatus(String s) {
        statusText = s;
        Config.setLastStatus(this, s);
    }

    // ---------- 알림 ----------

    private void ensureChannel() {
        NotificationManager nm = getSystemService(NotificationManager.class);
        if (nm.getNotificationChannel(CHANNEL) == null) {
            nm.createNotificationChannel(new NotificationChannel(
                    CHANNEL, "냥손 연결", NotificationManager.IMPORTANCE_LOW));
        }
    }

    private Notification buildNotification(String text) {
        if (InstallMode.active(this)) {
            text = text + " · 설치 도움 중(남은 "
                    + Math.max(1, InstallMode.remainingMs(this) / 60000) + "분)";
        }
        Intent open = new Intent(this, MainActivity.class);
        PendingIntent openPi = PendingIntent.getActivity(this, 0, open,
                PendingIntent.FLAG_UPDATE_CURRENT | PendingIntent.FLAG_IMMUTABLE);
        Intent stop = new Intent(this, RelayService.class).setAction(ACTION_STOP);
        PendingIntent stopPi = PendingIntent.getService(this, 1, stop,
                PendingIntent.FLAG_UPDATE_CURRENT | PendingIntent.FLAG_IMMUTABLE);
        return new Notification.Builder(this, CHANNEL)
                .setContentTitle("냥손")
                .setContentText(text)
                .setSmallIcon(R.drawable.ic_stat_nyangson)
                .setContentIntent(openPi)
                .setOngoing(true)
                .addAction(new Notification.Action.Builder(null, "중지", stopPi).build())
                .build();
    }

    private void updateNotification(String text) {
        NotificationManager nm = getSystemService(NotificationManager.class);
        nm.notify(NOTIF_ID, buildNotification(text));
    }

    private void startForegroundCompat(Notification n) {
        if (Build.VERSION.SDK_INT >= 34) {
            startForeground(NOTIF_ID, n, ServiceInfo.FOREGROUND_SERVICE_TYPE_SPECIAL_USE);
        } else {
            startForeground(NOTIF_ID, n);
        }
    }

    @Override
    public void onDestroy() {
        stopRequested = true;
        running = false;
        super.onDestroy();
    }

    @Override
    public IBinder onBind(Intent intent) {
        return null;
    }
}
