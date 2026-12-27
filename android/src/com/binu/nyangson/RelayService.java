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
    /** 롱폴링이 비어 돌아온 뒤 다음 폴링까지의 간격. 길면 작업 수신이 그만큼 늦는다. */
    private static final long POLL_IDLE_MS = 50;
    /** 연결 오류 백오프: 1→2→4→8→15초. 길면 공간 큐 작업이 그만큼
     *  늦게 닿는다(25~85초 지연 실측). VM 리셋 복구도 빨리 감지한다. */
    private static final long[] POLL_BACKOFF_MS = {1_000, 2_000, 4_000, 8_000, 15_000};
    /** 연속 실패 이만큼이면 랑데부 포인터에서 새 주소를 찾아본다. */
    private static final int RENDEZVOUS_AFTER_FAILURES = 2;
    private static final long RENDEZVOUS_MIN_INTERVAL_MS = 30_000;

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
        // 서비스 시작(업데이트 후 재실행 포함) 즉시 광고 패킷.
        Hello.sendAsync(this, true, true, null);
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
        int failures = 0;
        long lastHelloAt = 0;
        Boolean lastA11y = null;
        long lastRendezvousAt = 0;
        try {
            while (!stopRequested) {
                try {
                    // 매번 설정을 다시 읽어 재페어링(새 URL/토큰)을 바로 반영한다.
                    if (!Config.configured(this)) {
                        setStatus("릴레이 URL/기기 토큰 없음 — 페어링 코드를 입력하세요");
                        break;
                    }
                    // 접근성 상태가 바뀌었거나 5분이 지났으면 광고 패킷 재전송.
                    boolean a11y = Config.accessibilityEnabled(this);
                    long nowMs = System.currentTimeMillis();
                    if (lastA11y == null || lastA11y != a11y
                            || nowMs - lastHelloAt >= 300_000) {
                        lastA11y = a11y;
                        lastHelloAt = nowMs;
                        Hello.sendAsync(this, true, true, null);
                    }
                    RelayClient client = new RelayClient(
                            Config.relayUrl(this), Config.deviceToken(this),
                            Config.pairId(this), Config.appVersion(this),
                            Config.rendezvousSecret(this));
                    setStatus("대기 중 (릴레이 폴링)");
                    RelayClient.PollResult polled = client.pollTask();
                    failures = 0;
                    if (polled == null) {
                        sleep(POLL_IDLE_MS);
                        continue;
                    }
                    JSONObject task = polled.task;
                    String taskId = task.optString("id", "");
                    setStatus("작업 중: " + taskId);
                    updateNotification("작업 중…");
                    JSONObject result = task.optString("action", "").startsWith("routine_")
                            ? RoutineManager.handleTask(this, task)
                            : JobExecutor.executeRelayTask(this, task, () -> stopRequested);
                    // 감사 로그: 액션 종류·결과·평문/E2E 여부만. 내용은 안 남긴다.
                    Security.audit(this, taskActions(task),
                            auditResult(result), polled.e2e,
                            polled.e2e ? "" : "plaintext_task_received");
                    client.postResult(taskId, result);
                    setStatus(result.optBoolean("ok", false)
                            ? "작업 완료: " + taskId
                            : "작업 실패: " + result.optString("error", ""));
                    updateNotification("대기 중");
                } catch (RelayClient.UnauthorizedException e) {
                    // 주소가 낡아 엉뚱한 릴레이에 붙은 경우일 수 있다.
                    // 랑데부 포인터로 새 주소를 한 번 찾아보고, 주소가 실제로
                    // 바뀔 때만 계속한다. 그래도 거부면 토큰 자체가 죽은 것이라
                    // 재페어링이 필요하다.
                    if (tryRendezvous("토큰 거부")) {
                        failures = 0;
                        continue;
                    }
                    Config.setDesiredOn(this, false);
                    setStatus("기기 토큰 거부됨 — 새 페어링 코드를 입력하세요");
                    stopRequested = true;
                    stopForeground(true);
                    stopSelf();
                    break;
                } catch (Exception e) {
                    if (stopRequested) break;
                    failures++;
                    // VM 리셋/터널 주소 변경: 연속 실패하면 고정 랑데부
                    // 포인터를 읽어 서명 검증 후 주소만 갈아탄다(탭 0번).
                    long now = System.currentTimeMillis();
                    if (failures >= RENDEZVOUS_AFTER_FAILURES
                            && now - lastRendezvousAt >= RENDEZVOUS_MIN_INTERVAL_MS) {
                        lastRendezvousAt = now;
                        if (tryRendezvous("연결 실패 " + failures + "회")) {
                            failures = 0;
                            continue;
                        }
                    }
                    setStatus("연결 오류, 재시도 대기: " + e.getMessage());
                    sleep(POLL_BACKOFF_MS[Math.min(failures - 1, POLL_BACKOFF_MS.length - 1)]);
                }
            }
        } finally {
            running = false;
        }
    }

    /** 감사 로그용 액션 이름 목록 (batch는 단계 액션까지, 값은 제외). */
    private static String taskActions(JSONObject task) {
        String action = task.optString("action", "");
        if (!"batch".equals(action)) return action;
        java.util.List<String> names = new java.util.ArrayList<>();
        org.json.JSONObject payload = task.optJSONObject("payload");
        org.json.JSONArray steps = payload == null
                ? null : payload.optJSONArray("steps");
        if (steps != null) {
            for (int i = 0; i < steps.length(); i++) {
                org.json.JSONObject step = steps.optJSONObject(i);
                if (step != null) names.add(step.optString("action", ""));
            }
        }
        return "batch(" + Security.joinActions(names) + ")";
    }

    private static String auditResult(JSONObject result) {
        if (result.optBoolean("ok", false)) return "ok";
        String error = result.optString("error", "");
        if (error.contains("sensitive_confirmation_rejected")
                || error.contains("blocked_sensitive_app")
                || error.contains("feature_disabled")
                || error.contains("booster_not_included")
                || error.contains("danger_guard")
                || error.contains("install_mode")) {
            return "rejected";
        }
        return "failed";
    }

    /**
     * 랑데부 포인터에서 새 릴레이 주소를 받아 검증 후 적용한다.
     * 주소가 실제로 바뀌었을 때만 true. 포인터가 없거나 검증에 실패하면
     * 기존 주소를 그대로 두고 false (옛 주소 재시도는 백오프로 계속된다).
     */
    private boolean tryRendezvous(String reason) {
        String pointerUrl = Config.rendezvousUrl(this);
        if (pointerUrl.isEmpty() || !Config.configured(this)) return false;
        try {
            RelayClient.Pointer pointer = RelayClient.fetchRendezvous(
                    pointerUrl, Config.deviceToken(this),
                    Config.pairId(this), Config.rendezvousSeq(this),
                    Config.rendezvousSecret(this));
            boolean changed = !pointer.relayUrl.equals(Config.relayUrl(this));
            Config.applyRendezvous(this, pointer.relayUrl, pointer.pairId, pointer.seq);
            setStatus(changed
                    ? "새 릴레이 주소로 자동 재연결 중 (" + reason + ")"
                    : "랑데부 확인: 주소 그대로 (" + reason + ")");
            return changed;
        } catch (Exception e) {
            setStatus("랑데부 포인터 확인 실패(" + e.getMessage() + ") — 기존 주소로 재시도");
            return false;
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
            int type = ServiceInfo.FOREGROUND_SERVICE_TYPE_SPECIAL_USE;
            // 눈귀손 마이크: 권한이 있을 때만 microphone 타입을 얹는다.
            // 권한 없이 얹으면 Android 14+가 서비스 시작을 거부한다.
            // 권한을 새로 허용한 뒤에는 서비스 재시작 때 타입이 붙는다.
            if (checkSelfPermission(android.Manifest.permission.RECORD_AUDIO)
                    == android.content.pm.PackageManager.PERMISSION_GRANTED) {
                type |= ServiceInfo.FOREGROUND_SERVICE_TYPE_MICROPHONE;
            }
            if (checkSelfPermission(android.Manifest.permission.CAMERA)
                    == android.content.pm.PackageManager.PERMISSION_GRANTED) {
                type |= ServiceInfo.FOREGROUND_SERVICE_TYPE_CAMERA;
            }
            startForeground(NOTIF_ID, n, type);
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
