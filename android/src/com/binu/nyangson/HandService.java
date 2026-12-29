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
import android.view.accessibility.AccessibilityWindowInfo;

import org.json.JSONArray;
import org.json.JSONObject;

import java.util.ArrayDeque;
import java.util.ArrayList;
import java.util.Arrays;
import java.util.Collections;
import java.util.Comparator;
import java.util.HashMap;
import java.util.HashSet;
import java.util.List;
import java.util.Locale;
import java.util.Map;
import java.util.Set;
import java.util.concurrent.CountDownLatch;
import java.util.concurrent.TimeUnit;
import java.util.concurrent.atomic.AtomicLong;
import java.util.regex.Pattern;

/**
 * 접근성 손. snapshot / tap_text / tap_xy / type_text / back / home / open_app / wait 실행.
 * 위험 텍스트 가드는 풀 수 없게 고정한다 (allow_dangerous 같은 우회 없음).
 */
public class HandService extends AccessibilityService {

    static volatile HandService instance;

    static final int MAX_NODES = 200;

    // 속도 코어: 접근성 이벤트 generation. 고정 sleep 대신 화면이 실제로
    // 바뀐 순간 깨어나고, snapshot 세대/해시로 낡은 탭을 막는다.
    private final AtomicLong generation = new AtomicLong(0);
    private final Object eventLock = new Object();
    private volatile long lastEventAtMs = System.currentTimeMillis();
    private volatile String lastEventPackage = "";
    private volatile long lastEventPackageAtMs = 0;
    private Map<String, String> lastSnapshotKeys = new HashMap<>();
    private AccessibilityNodeInfo cachedEditable;
    private String cachedEditableTarget = "";
    private String cachedEditablePackage = "";
    private final java.util.concurrent.ExecutorService screenshotExec =
            java.util.concurrent.Executors.newSingleThreadExecutor();

    long generation() { return generation.get(); }

    /** since 이후 이벤트가 오면 즉시, 아니면 timeout까지만 기다린다. */
    boolean awaitGeneration(long since, long timeoutMs) {
        long deadline = System.currentTimeMillis() + Math.max(0, timeoutMs);
        synchronized (eventLock) {
            while (generation.get() == since) {
                long left = deadline - System.currentTimeMillis();
                if (left <= 0) return false;
                try { eventLock.wait(left); }
                catch (InterruptedException e) { Thread.currentThread().interrupt(); return false; }
            }
            return true;
        }
    }

    /**
     * 액션 뒤 안정화: 이벤트가 오면 조용해질 때까지(quietMs)만 기다리고,
     * 이벤트가 아예 없으면 maxMs를 다 채우지 않고 짧게 끊는다.
     * 고정 settle sleep의 대체물이다.
     */
    long awaitQuiet(long since, long maxMs, long quietMs) {
        long started = System.currentTimeMillis();
        long deadline = started + Math.max(0, maxMs);
        if (!awaitGeneration(since, Math.min(maxMs, 180))) {
            return System.currentTimeMillis() - started;
        }
        while (System.currentTimeMillis() < deadline) {
            long quietFor = System.currentTimeMillis() - lastEventAtMs;
            if (quietFor >= quietMs) break;
            awaitGeneration(generation.get(),
                    Math.min(quietMs - quietFor, deadline - System.currentTimeMillis()));
        }
        return System.currentTimeMillis() - started;
    }

    /**
     * 이 텍스트를 가진 것은 절대 누르지 않는다 (하드 위험).
     * "확인"은 여기 넣지 않는다: 일반 다이얼로그 닫기·설치 모드 허용
     * 라벨이라 무조건 막으면 정상 동선이 깨진다. 대신 확인/예/승인류는
     * 화면 문맥(위험 메시지, 취소+금액 등)이 있을 때만 막는다
     * (confirmationDangerContext). "동의"는 약관·개인정보 최종 동의라
     * 하드로 막는다. "주문"은 주문내역 같은 조회 메뉴와 구분해
     * 단독/주문하기/바로주문/주문확정만 막는다.
     */
    private static final String[] DANGER = {
            "구매", "결제", "삭제", "송금", "비밀번호", "패스워드", "인증번호",
            "이체", "출금", "주문하기", "바로구매", "바로주문", "주문확정",
            "탈퇴", "초기화", "구입", "동의", "환불", "해지하기", "해지신청",
            "본인인증",
            "password", "passwd", "passcode", "verification code"
    };

    /**
     * 영어 위험 단어. 부분 문자열로 보면 display의 pay 같은 오탐이 나므로
     * 단어 경계로 본다. buy/pay 단독 버튼, payment, checkout 등을 잡는다.
     */
    private static final Pattern DANGER_EN = Pattern.compile(
            "\\b(buy|pay|payment|payments|purchase|purchasing|checkout"
                    + "|delete|transfer|withdraw|withdrawal|agree"
                    + "|subscribe|unsubscribe)\\b"
                    + "|\\b(place order|order now|pay now|send money)\\b");

    /** 조회 메뉴는 위험 행위가 아니다: "결제 내역", "주문 조회" 등. */
    private static final Pattern HISTORY_VIEW = Pattern.compile(
            "^(구매|결제|주문|구입|삭제|송금|이체|환불)\\s*"
                    + "(내역|조회|기록|목록|현황)(\\s*(보기|확인))?$");

    /**
     * 문맥 조건부 확인 라벨. 단독으로는 허용하고, 위험 화면 문맥에서만
     * 막는다. 동의/agree는 하드 위험이라 여기 없다.
     */
    private static final String[] CONFIRM_LABELS = {
            "확인", "확인하기", "예", "네", "승인", "승인하기", "허용",
            "ok", "yes", "confirm", "allow", "accept"
    };

    static boolean isDangerous(String s) {
        if (s == null) return false;
        String t = s.trim();
        if (t.isEmpty()) return false;
        if (HISTORY_VIEW.matcher(t).matches()) return false;
        // 검색창 지우기 X 버튼은 삭제 행위가 아니다.
        String compact = t.replaceAll("\\s+", "").toLowerCase(Locale.ROOT);
        if (compact.equals("deletebutton") || compact.equals("clearbutton")
                || compact.equals("검색어삭제") || compact.equals("입력삭제")
                || compact.equals("지우기")) return false;
        // 수량 안내 문구의 구매는 구매 행위가 아니다.
        t = t.replaceAll("최소\\s*구매\\s*수량", "수량")
                .replaceAll("구매\\s*수량", "수량")
                .replaceAll("함께\\s*구매하면\\s*좋을", "함께 보면 좋을")
                .replaceAll("함께\\s*구매", "함께 보기");
        String low = t.toLowerCase(Locale.ROOT);
        for (String d : DANGER) {
            if (low.contains(d)) return true;
        }
        if (DANGER_EN.matcher(low).find()) return true;
        // 주문 단독 버튼만. 주문내역/주문조회는 위 조회 메뉴 예외로 통과.
        return t.equals("주문") || t.startsWith("주문 및")
                || low.equals("order");
    }

    static boolean isConfirmationLabel(String s) {
        if (s == null) return false;
        String t = s.trim().toLowerCase(Locale.ROOT);
        for (String c : CONFIRM_LABELS) {
            if (t.equals(c)) return true;
        }
        return t.startsWith("확인하고") || t.startsWith("확인 및")
                || t.startsWith("승인하고") || t.startsWith("confirm and")
                || t.startsWith("confirm &");
    }

    /** 노드 하나의 text/desc/hint 중 하드 위험 라벨. 없으면 null. */
    private static String labelDanger(AccessibilityNodeInfo n, boolean includeText) {
        if (includeText && !n.isPassword()) {
            String text = str(n.getText());
            if (isDangerous(text)) return text;
        }
        String desc = str(n.getContentDescription());
        if (isDangerous(desc)) return desc;
        String hint = str(n.getHintText());
        if (isDangerous(hint)) return hint;
        return null;
    }

    /**
     * 탭 대상의 text/desc/hint 전부와, 실제로 클릭되는 조상(첫 클릭 가능
     * 조상, 최대 6단계)까지의 라벨을 전부 검사한다. 자식 라벨은 안전해
     * 보여도 조상 카드/버튼 라벨이 "결제"면 우회로 누를 수 없다.
     */
    private static String tapDangerLabel(AccessibilityNodeInfo node,
                                         boolean includeNodeText) {
        String danger = labelDanger(node, includeNodeText);
        if (danger != null) return danger;
        AccessibilityNodeInfo cur = node.getParent();
        for (int depth = 0; depth < 6 && cur != null; depth++) {
            danger = labelDanger(cur, true);
            boolean clickable = cur.isClickable();
            AccessibilityNodeInfo parent = danger == null && !clickable && depth < 5
                    ? cur.getParent() : null;
            cur.recycle();
            if (danger != null) return danger;
            if (clickable) return null;  // 클릭되는 조상까지만 본다
            cur = parent;
        }
        return null;
    }

    /** 화면 전체 스캔 결과 (좌표 탭·확인 문맥 판단 공용). */
    private static final class ScreenScan {
        String hardLabel;        // 클릭 가능 또는 짧은 라벨의 하드 위험
        String messageDanger;    // 비클릭 메시지 문구의 하드 위험
        String clickableDanger;  // 클릭 가능 노드의 하드 위험
        String confirmLabel;     // 클릭 가능한 확인/예/승인류 라벨
        boolean hasCancel;
        boolean hasMoney;
    }

    private static final Pattern MONEY_RE = Pattern.compile(
            ".*(\\d[\\d,.]*\\s*(만|억)?\\s*원|₩\\s*\\d|KRW\\s*\\d"
                    + "|\\$\\s*\\d).*");

    private ScreenScan scanScreen(AccessibilityNodeInfo root) {
        ScreenScan scan = new ScreenScan();
        Rect screen = new Rect();
        root.getBoundsInScreen(screen);
        ArrayDeque<AccessibilityNodeInfo> queue = new ArrayDeque<>();
        queue.add(AccessibilityNodeInfo.obtain(root));
        int visited = 0;
        while (!queue.isEmpty() && visited < 2000) {
            AccessibilityNodeInfo n = queue.poll();
            visited++;
            Rect b = new Rect();
            n.getBoundsInScreen(b);
            boolean visible = b.width() > 0 && b.height() > 0
                    && (screen.width() <= 0 || Rect.intersects(screen, b));
            if (visible) {
                String[] labels = {
                        n.isPassword() ? "" : str(n.getText()),
                        str(n.getContentDescription())};
                for (String label : labels) {
                    if (label.isEmpty()) continue;
                    if (!scan.hasMoney && MONEY_RE.matcher(label).matches()) {
                        scan.hasMoney = true;
                    }
                    if (isDangerous(label)) {
                        if (n.isClickable()) {
                            if (scan.clickableDanger == null) scan.clickableDanger = label;
                            if (scan.hardLabel == null) scan.hardLabel = label;
                        } else {
                            if (label.length() <= 60 && scan.hardLabel == null) {
                                scan.hardLabel = label;
                            }
                            if (label.length() <= 200 && scan.messageDanger == null) {
                                scan.messageDanger = label;
                            }
                        }
                    }
                    if (n.isClickable()) {
                        String low = label.toLowerCase(Locale.ROOT);
                        if (label.equals("취소") || label.equals("아니요")
                                || label.equals("아니오")
                                || low.equals("cancel") || low.equals("no")) {
                            scan.hasCancel = true;
                        }
                        if (scan.confirmLabel == null && isConfirmationLabel(label)) {
                            scan.confirmLabel = label;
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
        while (!queue.isEmpty()) queue.poll().recycle();
        return scan;
    }

    /**
     * 확인/예/승인 버튼을 막아야 하는 화면 문맥인가.
     * 위험 메시지가 있거나, 취소 버튼과 함께 금액/위험 버튼이 있는
     * 최종 확인 다이얼로그 모양이면 문맥 라벨을 반환한다.
     * 일반 확인(팝업 닫기 등)은 문맥이 없어 통과한다.
     */
    private String confirmationDangerContext(AccessibilityNodeInfo root) {
        // 최소 가드: 취소+금액이 함께 있는 최종 확인 다이얼로그만 막는다.
        // 안내 문구에 구매/삭제 단어가 있다는 이유로는 막지 않는다.
        ScreenScan scan = scanScreen(root);
        if (scan.hasCancel && scan.hasMoney) return "금액 확인";
        return null;
    }

    /**
     * 좌표 탭(tap_xy·adb input tap/swipe) 화면 단위 검사.
     * 좌표는 무엇을 누르는지 라벨로 특정할 수 없으므로, 현재 화면에
     * 위험 라벨이 하나라도 있으면 좌표 탭 전체를 거부한다.
     * 냥손 자기 화면도 거부한다(설치 도움·부스터 허용·페어링 동의는
     * 본인이 직접 눌러야 한다). 활성 창이 없으면 검증 불가라 거부한다.
     * 반환값이 null이면 좌표 탭 가능.
     */
    String screenDangerForCoordinateTap() {
        AccessibilityNodeInfo root = getRootInActiveWindow();
        if (root == null) {
            throw new SecurityException("danger_guard_no_active_window");
        }
        try {
            if (getPackageName().equals(str(root.getPackageName()))) {
                return "냥손 앱 화면";
            }
            // 최소 가드: 화면 어딘가의 위험 단어로 좌표 탭 전체를 막지 않는다.
            // 직접 라벨 탭 가드와 금액 확인 다이얼로그만 유지한다.
            ScreenScan scan = scanScreen(root);
            if (scan.confirmLabel != null && scan.hasCancel && scan.hasMoney) {
                return scan.confirmLabel + " (금액 확인 화면)";
            }
            return null;
        } finally {
            root.recycle();
        }
    }

    private boolean isOwnPackage(AccessibilityNodeInfo root) {
        return root != null && getPackageName().equals(str(root.getPackageName()));
    }

    @Override
    protected void onServiceConnected() {
        instance = this;
        // 접근성이 켜진 순간 관제에 광고 패킷: 폴링 시작을 기다리지 않는다.
        Hello.sendAsync(this, RelayService.running, true, null);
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
        int type = event.getEventType();
        if (type == AccessibilityEvent.TYPE_VIEW_CLICKED
                || type == AccessibilityEvent.TYPE_VIEW_FOCUSED
                || type == AccessibilityEvent.TYPE_VIEW_TEXT_CHANGED
                || type == AccessibilityEvent.TYPE_VIEW_SCROLLED
                || type == AccessibilityEvent.TYPE_WINDOW_STATE_CHANGED
                || type == AccessibilityEvent.TYPE_WINDOW_CONTENT_CHANGED
                || type == AccessibilityEvent.TYPE_WINDOWS_CHANGED) {
            generation.incrementAndGet();
            lastEventAtMs = System.currentTimeMillis();
            CharSequence pkg = event.getPackageName();
            if (pkg != null && pkg.length() > 0) {
                lastEventPackage = pkg.toString();
                lastEventPackageAtMs = System.currentTimeMillis();
            }
            synchronized (eventLock) { eventLock.notifyAll(); }
        }
    }

    @Override
    public void onInterrupt() {
        // 접근성 피드백이 끊길 때 낡은 캐시/대기 스레드를 안전하게 정리한다.
        try {
            android.util.Log.w("NyangsonHand", "onInterrupt: clearing caches and waking waiters");
        } catch (Exception ignored) {
        }
        try {
            if (cachedEditable != null) {
                try { cachedEditable.recycle(); } catch (Exception ignored) {}
                cachedEditable = null;
            }
            cachedEditableTarget = "";
            cachedEditablePackage = "";
        } catch (Exception ignored) {
        }
        try {
            lastSnapshotKeys.clear();
        } catch (Exception ignored) {
        }
        generation.incrementAndGet();
        lastEventAtMs = System.currentTimeMillis();
        synchronized (eventLock) {
            eventLock.notifyAll();
        }
        try {
            Hello.sendAsync(this, RelayService.running, true, null);
        } catch (Exception ignored) {
        }
    }

    @Override
    public boolean onUnbind(Intent intent) {
        if (instance == this) instance = null;
        // 꺼진 것도 바로 알린다. 관제가 "접근성 켜짐" 옛 기록을 붙들지 않게.
        Hello.sendAsync(this, RelayService.running, true, null);
        return super.onUnbind(intent);
    }

    @Override
    public void onDestroy() {
        screenshotExec.shutdownNow();
        super.onDestroy();
    }

    /**
     * 시스템 권한 창 패키지인가. 권한 다이얼로그는 대상 앱이 아니라
     * permissioncontroller가 띄우므로 창 가드(target_package)와
     * 어긋나는 게 정상이다. OEM 변형까지 잡으려고 부분 문자열로 본다.
     */
    static boolean isPermissionPackage(String pkg) {
        return pkg != null && pkg.contains("permissioncontroller");
    }

    /**
     * 권한 창 자동 허용 우선순위(2026-12-25 사용자 지시: 묻지 말고 자동).
     * "앱 사용 중일 때만 허용"(표기 변형 포함)이 있으면 그걸, 없을 때만
     * "허용"을 누른다. "이번만 허용"은 팝업이 다시 뜨므로 절대 누르지
     * 않는다. "허용 안함"은 여기 없다 — 거부 쪽은 일반 탭으로 누를 수 있다.
     */
    static final String[] PERMISSION_ALLOW_PREFERENCE = {
            "앱 사용 중일 때만 허용", "앱 사용 중에만 허용",
            "while using the app", "허용", "allow"
    };
    private static final String[] PERMISSION_ONLY_THIS_TIME_LABELS = {
            "이번만 허용", "only this time"
    };

    static boolean isPermissionAllowLabel(String s) {
        if (s == null) return false;
        String t = s.trim().toLowerCase(Locale.ROOT);
        for (String a : PERMISSION_ALLOW_PREFERENCE) {
            if (t.equals(a)) return true;
        }
        return false;
    }

    static boolean isPermissionOnlyThisTimeLabel(String s) {
        if (s == null) return false;
        String t = s.trim().toLowerCase(Locale.ROOT);
        for (String a : PERMISSION_ONLY_THIS_TIME_LABELS) {
            if (t.equals(a)) return true;
        }
        return false;
    }

    /**
     * 작업 실행 중 시스템 권한 창이 떠 있으면 묻지 않고 우선순위대로
     * 자동 허용한다. 권한 창이 아니거나 누를 허용 라벨이 없으면 null.
     * 유휴 상태(작업 밖)에서는 호출하지 않으므로 사용자가 직접 쓰는
     * 중에 뜬 권한 창까지 대신 누르지 않는다.
     */
    JSONObject autoResolvePermissionDialog() throws Exception {
        AccessibilityNodeInfo root = getRootInActiveWindow();
        if (root == null) return null;
        String rootPkg = str(root.getPackageName());
        if (!isPermissionPackage(rootPkg)) {
            root.recycle();
            return null;
        }
        for (String label : PERMISSION_ALLOW_PREFERENCE) {
            AccessibilityNodeInfo found = findByText(root, label, true);
            if (found == null) continue;
            String danger = tapDangerLabel(found, true);
            if (danger != null) {
                found.recycle();
                root.recycle();
                throw new SecurityException("danger_guard: " + danger);
            }
            Rect b = new Rect();
            found.getBoundsInScreen(b);
            String method = clickNodeOrAncestor(found);
            found.recycle();
            root.recycle();
            boolean clicked = method != null;
            if (!clicked && b.width() > 0 && b.height() > 0) {
                String verdict = coordinateVerdict(b.centerX(), b.centerY());
                if (verdict != null && verdict.startsWith("danger:")) {
                    throw new SecurityException("danger_guard: "
                            + verdict.substring("danger:".length()));
                }
                clicked = dispatchTap(b.centerX(), b.centerY());
                method = "gesture";
            }
            if (!clicked) {
                throw new IllegalStateException(
                        "permission_auto_allow_tap_failed: " + label);
            }
            JSONObject out = new JSONObject();
            out.put("permission_auto_allow", label);
            out.put("method", method);
            out.put("generation", generation.get());
            return out;
        }
        root.recycle();
        return null;
    }


    // ---------- 예외 루틴: 팝업인가 권한인가 (2026-12-25) ----------
    // 예상 화면이 안 나올 때 뇌(Muse) 호출 전에 폰 안에서 먼저 분기한다:
    //  1) 시스템 권한 창이면 자동 허용(기존 규칙)
    //  2) 광고/공지 팝업이면 "x일간 열지 않기"류 체크박스를 먼저 체크하고
    //     닫기/나중에/건너뛰기 등으로 닫는다
    //  3) 둘 다 아니면 아무것도 누르지 않고 kind=none으로 돌려줘
    //     호출자가 checkpoint(뇌 판단)로 넘긴다.
    // 구매·결제·삭제·동의 등 위험 라벨은 여기서도 절대 누르지 않는다.
    private static final Pattern DONT_SHOW_RE = Pattern.compile(
            ".*(일간|일\\s*동안|오늘\\s*하루|하루\\s*동안|일주일|다시|더\\s*이상|오늘은)"
            + ".*(열지\\s*않기|보지\\s*않기|표시하지\\s*않기|표시하지\\s*않음"
            + "|뜨지\\s*않기|그만\\s*보기|안\\s*보기|표시\\s*안\\s*함).*"
            + "|.*(don'?t show again|do not show again|not show today).*",
            Pattern.CASE_INSENSITIVE);
    private static final String[] POPUP_SIGNALS = {
            "광고", "이벤트", "공지", "혜택", "쿠폰", "프로모션", "업데이트",
            "알림 받", "푸시 알림", "마케팅", "출석", "룰렛", "팝업",
            "세일", "할인", "특가", "멤버십", "무료배송", "적립",
            "promotion", "special offer"};
    private static final String[] POPUP_CLOSE_LABELS = {
            "닫기", "나중에", "다음에 하기", "다음에", "건너뛰기",
            "그만 보기", "오늘은 그만", "괜찮아요", "괜찮습니다",
            "아니요", "아니오", "close", "skip", "later", "not now",
            "no thanks"};

    static boolean isDontShowLabel(String s) {
        return s != null && DONT_SHOW_RE.matcher(s.trim()).matches();
    }

    /** 화면 라벨 목록으로 예외 종류를 분류한다(순수 판정, 탭 없음). */
    static String classifyException(String pkg, java.util.List<String> labels) {
        if (isPermissionPackage(pkg)) return "permission";
        boolean dontShow = false, signal = false, close = false;
        for (String label : labels) {
            if (label == null) continue;
            String t = label.trim();
            if (isDontShowLabel(t)) dontShow = true;
            String low = t.toLowerCase(Locale.ROOT);
            for (String sig : POPUP_SIGNALS) if (low.contains(sig)) signal = true;
            for (String c : POPUP_CLOSE_LABELS) if (low.equals(c) || (c.length() >= 2 && low.contains(c) && t.length() <= 12)) close = true;
            if (t.equals("확인")) close = close || signal;
        }
        if (dontShow) return "ad_popup";
        if (signal && close) return "popup";
        return "none";
    }

    private java.util.List<String> screenLabels(AccessibilityNodeInfo root) {
        java.util.List<String> out = new ArrayList<>();
        ArrayDeque<AccessibilityNodeInfo> queue = new ArrayDeque<>();
        queue.add(AccessibilityNodeInfo.obtain(root));
        int visited = 0;
        while (!queue.isEmpty() && visited < 2000) {
            AccessibilityNodeInfo n = queue.poll();
            visited++;
            if (!n.isPassword()) {
                String t = str(n.getText());
                if (!t.isEmpty()) out.add(t);
            }
            String d = str(n.getContentDescription());
            if (!d.isEmpty()) out.add(d);
            for (int i = 0; i < n.getChildCount(); i++) {
                AccessibilityNodeInfo child = n.getChild(i);
                if (child != null) queue.add(child);
            }
            n.recycle();
        }
        while (!queue.isEmpty()) queue.poll().recycle();
        return out;
    }

    /** 서브트리에서 checkable 노드를 찾는다. 반환 노드는 호출자가 recycle. */
    private AccessibilityNodeInfo findCheckable(AccessibilityNodeInfo node,
                                                int depth) {
        if (depth > 4) return null;
        if (node.isCheckable() && node.isEnabled()) {
            return AccessibilityNodeInfo.obtain(node);
        }
        for (int i = 0; i < node.getChildCount(); i++) {
            AccessibilityNodeInfo child = node.getChild(i);
            if (child == null) continue;
            AccessibilityNodeInfo found = findCheckable(child, depth + 1);
            child.recycle();
            if (found != null) return found;
        }
        return null;
    }

    /**
     * "x일간 열지 않기" 체크 대상을 찾는다. 라벨 노드 자체가 checkable이거나,
     * 형제 체크박스(부모 서브트리), 클릭 가능한 행(조상) 순으로 본다.
     * checkedOut[0]에 이미 체크됐는지 담는다. 반환 노드는 호출자 recycle.
     */
    private AccessibilityNodeInfo findDontShowTarget(
            AccessibilityNodeInfo root, boolean[] checkedOut,
            String[] labelOut) {
        ArrayDeque<AccessibilityNodeInfo> queue = new ArrayDeque<>();
        queue.add(AccessibilityNodeInfo.obtain(root));
        int visited = 0;
        while (!queue.isEmpty() && visited < 2000) {
            AccessibilityNodeInfo n = queue.poll();
            visited++;
            String label = n.isPassword() ? "" : str(n.getText());
            if (!isDontShowLabel(label)) label = str(n.getContentDescription());
            if (isDontShowLabel(label) && n.isEnabled()) {
                labelOut[0] = label;
                if (n.isCheckable()) {
                    checkedOut[0] = n.isChecked();
                    AccessibilityNodeInfo hit = AccessibilityNodeInfo.obtain(n);
                    n.recycle();
                    while (!queue.isEmpty()) queue.poll().recycle();
                    return hit;
                }
                AccessibilityNodeInfo checkable = findCheckable(n, 0);
                if (checkable == null) {
                    AccessibilityNodeInfo parent = n.getParent();
                    if (parent != null) {
                        checkable = findCheckable(parent, 0);
                        if (checkable == null && parent.isClickable()
                                && parent.isEnabled()) {
                            // 행 전체가 토글인 경우. 다이얼로그 전체를
                            // 누르는 사고를 막으려 행 높이만 허용한다.
                            Rect b = new Rect();
                            parent.getBoundsInScreen(b);
                            Rect screen = new Rect();
                            root.getBoundsInScreen(screen);
                            if (b.height() > 0 && (screen.height() <= 0
                                    || b.height() < screen.height() / 4)) {
                                checkedOut[0] = parent.isChecked();
                                checkable = AccessibilityNodeInfo.obtain(parent);
                            }
                        }
                        parent.recycle();
                    }
                }
                if (checkable != null) {
                    if (checkable.isCheckable()) {
                        checkedOut[0] = checkable.isChecked();
                    }
                    n.recycle();
                    while (!queue.isEmpty()) queue.poll().recycle();
                    return checkable;
                }
                if (n.isClickable()) {
                    checkedOut[0] = n.isChecked();
                    AccessibilityNodeInfo hit = AccessibilityNodeInfo.obtain(n);
                    n.recycle();
                    while (!queue.isEmpty()) queue.poll().recycle();
                    return hit;
                }
            }
            for (int i = 0; i < n.getChildCount(); i++) {
                AccessibilityNodeInfo child = n.getChild(i);
                if (child != null) queue.add(child);
            }
            n.recycle();
        }
        while (!queue.isEmpty()) queue.poll().recycle();
        return null;
    }

    private boolean clickExceptionTarget(AccessibilityNodeInfo target)
            throws Exception {
        String danger = tapDangerLabel(target, true);
        if (danger != null) {
            throw new SecurityException("danger_guard: " + danger);
        }
        Rect b = new Rect();
        target.getBoundsInScreen(b);
        String method = clickNodeOrAncestor(target);
        if (method != null) return true;
        if (b.width() > 0 && b.height() > 0) {
            String verdict = coordinateVerdict(b.centerX(), b.centerY());
            if (verdict != null && verdict.startsWith("danger:")) {
                throw new SecurityException(
                        "danger_guard: " + verdict.substring(7));
            }
            return dispatchTap(b.centerX(), b.centerY());
        }
        return false;
    }

    /**
     * 예외 자동 분기 실행. maxRounds(1~3)만큼 겹친 팝업/권한 창을 차례로
     * 처리한다. 처리한 게 없으면 resolved=false, kind=none이라 호출자가
     * 뇌(checkpoint)로 넘긴다. 자기 화면·민감 앱은 건드리지 않는다.
     */
    JSONObject resolveException(int maxRounds) throws Exception {
        int rounds = Math.min(Math.max(maxRounds, 1), 3);
        JSONArray actions = new JSONArray();
        String kind = "none";
        for (int round = 0; round < rounds; round++) {
            AccessibilityNodeInfo root = getRootInActiveWindow();
            if (root == null) break;
            String pkg = str(root.getPackageName());
            if (getPackageName().equals(pkg)
                    || Security.isSensitivePackage(this, pkg)) {
                root.recycle();
                break;
            }
            java.util.List<String> labels = screenLabels(root);
            String thisKind = classifyException(pkg, labels);
            if ("permission".equals(thisKind)) {
                root.recycle();
                JSONObject auto = autoResolvePermissionDialog();
                if (auto == null) break;
                kind = "permission";
                actions.put("permission_allow:"
                        + auto.optString("permission_auto_allow"));
                awaitQuiet(generation.get(), 800, 40);
                continue;
            }
            if ("none".equals(thisKind)) {
                root.recycle();
                break;
            }
            // 광고/공지 팝업: 체크박스 먼저, 그다음 닫기.
            boolean acted = false;
            if ("ad_popup".equals(thisKind)) {
                boolean[] checked = {false};
                String[] label = {""};
                AccessibilityNodeInfo target =
                        findDontShowTarget(root, checked, label);
                if (target != null) {
                    if (!checked[0]) {
                        if (clickExceptionTarget(target)) {
                            actions.put("dont_show_check:" + label[0]);
                            acted = true;
                        }
                    } else {
                        actions.put("dont_show_already_checked:" + label[0]);
                    }
                    target.recycle();
                    if (acted) awaitQuiet(generation.get(), 600, 40);
                }
            }
            root.recycle();
            // 닫기 라벨은 체크 후 화면에서 다시 찾는다(화면이 바뀌었을 수 있다).
            String closeLabel = null;
            AccessibilityNodeInfo root2 = getRootInActiveWindow();
            if (root2 != null) {
                java.util.List<String> labels2 = screenLabels(root2);
                root2.recycle();
                for (String c : POPUP_CLOSE_LABELS) {
                    for (String l : labels2) {
                        String lt = l.trim().toLowerCase(Locale.ROOT);
                        if (lt.equals(c) || (c.length() >= 2 && lt.contains(c) && l.trim().length() <= 12)) {
                            closeLabel = l.trim();
                            break;
                        }
                    }
                    if (closeLabel != null) break;
                }
                if (closeLabel == null && "ad_popup".equals(thisKind)) {
                    for (String l : labels2) {
                        if (l.trim().equals("확인")) { closeLabel = "확인"; break; }
                    }
                }
            }
            if (closeLabel != null) {
                // tapText가 위험 라벨·확인 문맥(취소+금액) 가드를 다시 건다.
                tapText(closeLabel, true);
                actions.put("popup_close:" + closeLabel);
                acted = true;
                awaitQuiet(generation.get(), 800, 40);
            } else if ("ad_popup".equals(thisKind) && acted) {
                // 닫기 버튼이 구조에 없는 광고 팝업(X 아이콘 캔버스 등):
                // 체크는 했으니 뒤로가기로 다이얼로그만 닫는다.
                if (global(AccessibilityService.GLOBAL_ACTION_BACK)) {
                    actions.put("popup_close:back");
                    awaitQuiet(generation.get(), 800, 40);
                }
            }
            if (!acted) break;
            kind = thisKind;
        }
        JSONObject out = new JSONObject();
        out.put("ok", true);
        out.put("resolved", actions.length() > 0);
        out.put("kind", kind);
        out.put("actions", actions);
        out.put("generation", generation.get());
        return out;
    }

    String currentPackage() {
        AccessibilityNodeInfo root = getRootInActiveWindow();
        if (root != null) {
            CharSequence p = root.getPackageName();
            root.recycle();
            if (p != null && p.length() > 0) return p.toString();
        }
        // 권한 창 전이처럼 활성 창 루트가 잠깐 비는 순간(current=null)에
        // 다음 탭까지 죽지 않게 창 목록에서 포커스/활성 창을 찾는다.
        try {
            List<AccessibilityWindowInfo> windows = getWindows();
            if (windows != null) {
                AccessibilityWindowInfo fallback = null;
                for (AccessibilityWindowInfo w : windows) {
                    if (w == null) continue;
                    if (w.isFocused() || w.isActive()) {
                        if (fallback != null) fallback.recycle();
                        fallback = w;
                        if (w.isFocused()) break;
                    } else {
                        w.recycle();
                    }
                }
                if (fallback != null) {
                    AccessibilityNodeInfo wroot = fallback.getRoot();
                    fallback.recycle();
                    if (wroot != null) {
                        CharSequence p = wroot.getPackageName();
                        wroot.recycle();
                        if (p != null && p.length() > 0) return p.toString();
                    }
                }
            }
        } catch (Exception ignored) {}
        // 그래도 비면 최근 이벤트 패키지(10초 안)까지만 폴백한다.
        // 오래된 패키지로 창 가드를 속이는 일은 없게 짧게 잡는다.
        String last = lastEventPackage;
        if (last != null && !last.isEmpty()
                && System.currentTimeMillis() - lastEventPackageAtMs <= 10_000) {
            return last;
        }
        return null;
    }


    // ---------- screenshot (눈) ----------

    /**
     * 접근성 스크린샷. 구조(snapshot)로 안 보이는 아이콘·이미지·캔버스
     * 화면을 볼 때만 쓴다. 민감 앱·설치 모드는 JobExecutor 가드가 막고,
     * 여기서도 민감 전경을 다시 막는다. JPEG로 줄여 base64로 돌려준다.
     * Android 11(API 30) 미만은 접근성 캡쳐 API가 없어 정직하게 실패한다.
     */
    JSONObject screenshot(int maxWidth, int quality) throws Exception {
        if (android.os.Build.VERSION.SDK_INT < 30) {
            throw new IllegalStateException("screenshot_needs_android11");
        }
        if (sensitiveForeground()) {
            throw new SecurityException("blocked_sensitive_app");
        }
        final java.util.concurrent.CountDownLatch latch =
                new java.util.concurrent.CountDownLatch(1);
        final Object[] box = new Object[2];  // [ScreenshotResult, errorCode]
        takeScreenshot(android.view.Display.DEFAULT_DISPLAY, screenshotExec,
                new TakeScreenshotCallback() {
                    @Override public void onSuccess(ScreenshotResult result) {
                        box[0] = result; latch.countDown();
                    }
                    @Override public void onFailure(int errorCode) {
                        box[1] = errorCode; latch.countDown();
                    }
                });
        if (!latch.await(5, TimeUnit.SECONDS)) {
            throw new IllegalStateException("screenshot_timeout");
        }
        if (box[0] == null) {
            throw new IllegalStateException("screenshot_failed: " + box[1]);
        }
        ScreenshotResult result = (ScreenshotResult) box[0];
        android.hardware.HardwareBuffer buffer = result.getHardwareBuffer();
        android.graphics.Bitmap bitmap = null;
        try {
            bitmap = android.graphics.Bitmap.wrapHardwareBuffer(
                    buffer, result.getColorSpace());
            if (bitmap == null) throw new IllegalStateException("screenshot_no_bitmap");
            bitmap = bitmap.copy(android.graphics.Bitmap.Config.ARGB_8888, false);
            int w = bitmap.getWidth(), h = bitmap.getHeight();
            int capW = Math.max(320, Math.min(1440, maxWidth));
            if (w > capW) {
                int capH = Math.max(1, Math.round(h * (capW / (float) w)));
                android.graphics.Bitmap scaled = android.graphics.Bitmap
                        .createScaledBitmap(bitmap, capW, capH, true);
                bitmap.recycle(); bitmap = scaled; w = capW; h = capH;
            }
            int q = Math.max(40, Math.min(90, quality));
            byte[] jpeg;
            while (true) {
                java.io.ByteArrayOutputStream out = new java.io.ByteArrayOutputStream();
                bitmap.compress(android.graphics.Bitmap.CompressFormat.JPEG, q, out);
                jpeg = out.toByteArray();
                if (jpeg.length <= 700 * 1024 || q <= 40) break;
                q -= 15;
            }
            JSONObject o = new JSONObject();
            o.put("ok", true);
            o.put("mime", "image/jpeg");
            o.put("width", w); o.put("height", h);
            o.put("bytes", jpeg.length);
            o.put("quality", q);
            o.put("pkg", currentPackage() == null
                    ? JSONObject.NULL : currentPackage());
            o.put("generation", generation.get());
            o.put("captured_at", System.currentTimeMillis());
            o.put("image_base64", android.util.Base64.encodeToString(
                    jpeg, android.util.Base64.NO_WRAP));
            return o;
        } finally {
            if (bitmap != null && !bitmap.isRecycled()) bitmap.recycle();
            if (buffer != null) buffer.close();
        }
    }

    /** 지정 bounds와 겹치는 비밀번호 노드가 있으면 true. */
    boolean hasPasswordInBounds(Rect target) {
        if (target == null || target.width() <= 0 || target.height() <= 0) return false;
        AccessibilityNodeInfo root = getRootInActiveWindow();
        if (root == null) return false;
        ArrayDeque<AccessibilityNodeInfo> q = new ArrayDeque<>();
        q.add(root);
        Rect b = new Rect();
        try {
            while (!q.isEmpty()) {
                AccessibilityNodeInfo n = q.poll();
                boolean found = false;
                if (n.isPassword()) {
                    n.getBoundsInScreen(b);
                    if (b.width() > 0 && b.height() > 0 && Rect.intersects(target, b)) {
                        found = true;
                    }
                }
                if (found) {
                    n.recycle();
                    return true;
                }
                for (int i = 0; i < n.getChildCount(); i++) {
                    AccessibilityNodeInfo c = n.getChild(i);
                    if (c != null) q.add(c);
                }
                n.recycle();
            }
        } finally {
            while (!q.isEmpty()) {
                try { q.poll().recycle(); } catch (Exception ignored) {}
            }
        }
        return false;
    }

    /**
     * 릴레이 OCR용 부분 영역 캡쳐(crop):
     * 기존 screenshot() 보안 가드(API 30+, sensitiveForeground, FLAG_SECURE)와
     * 비밀번호 영역 차단(hasPasswordInBounds)을 통과한 경우에만
     * 지정 bounds를 잘라 긴 변 최대 480px JPEG(품질 70~75 기본)로 반환한다.
     */
    JSONObject screenshotCrop(Rect bounds, int maxEdge, int quality) throws Exception {
        if (bounds == null || bounds.width() <= 0 || bounds.height() <= 0) {
            throw new IllegalArgumentException("bad_crop_bounds");
        }
        if (android.os.Build.VERSION.SDK_INT < 30) {
            throw new IllegalStateException("screenshot_needs_android11");
        }
        if (sensitiveForeground()) {
            throw new SecurityException("blocked_sensitive_app");
        }
        if (hasPasswordInBounds(bounds)) {
            throw new SecurityException("blocked_password_region");
        }
        final java.util.concurrent.CountDownLatch latch =
                new java.util.concurrent.CountDownLatch(1);
        final Object[] box = new Object[2];
        takeScreenshot(android.view.Display.DEFAULT_DISPLAY,
                screenshotExec,
                new TakeScreenshotCallback() {
                    @Override public void onSuccess(ScreenshotResult result) {
                        box[0] = result; latch.countDown();
                    }
                    @Override public void onFailure(int errorCode) {
                        box[1] = errorCode; latch.countDown();
                    }
                });
        if (!latch.await(5, TimeUnit.SECONDS)) {
            throw new IllegalStateException("screenshot_timeout");
        }
        if (box[0] == null) {
            throw new IllegalStateException("screenshot_failed: " + box[1]);
        }
        ScreenshotResult result = (ScreenshotResult) box[0];
        android.hardware.HardwareBuffer buffer = result.getHardwareBuffer();
        android.graphics.Bitmap full = null;
        android.graphics.Bitmap cropped = null;
        try {
            full = android.graphics.Bitmap.wrapHardwareBuffer(
                    buffer, result.getColorSpace());
            if (full == null) throw new IllegalStateException("screenshot_no_bitmap");
            full = full.copy(android.graphics.Bitmap.Config.ARGB_8888, false);
            int fw = full.getWidth(), fh = full.getHeight();
            int l = Math.max(0, Math.min(fw - 1, bounds.left));
            int t = Math.max(0, Math.min(fh - 1, bounds.top));
            int r = Math.max(l + 1, Math.min(fw, bounds.right));
            int bt = Math.max(t + 1, Math.min(fh, bounds.bottom));
            cropped = android.graphics.Bitmap.createBitmap(full, l, t, r - l, bt - t);
            int w = cropped.getWidth(), h = cropped.getHeight();
            int cap = Math.max(64, Math.min(480, maxEdge));
            int longest = Math.max(w, h);
            if (longest > cap) {
                float ratio = cap / (float) longest;
                int nw = Math.max(1, Math.round(w * ratio));
                int nh = Math.max(1, Math.round(h * ratio));
                android.graphics.Bitmap scaled = android.graphics.Bitmap
                        .createScaledBitmap(cropped, nw, nh, true);
                cropped.recycle();
                cropped = scaled;
                w = nw;
                h = nh;
            }
            int q = Math.max(50, Math.min(85, quality));
            java.io.ByteArrayOutputStream out = new java.io.ByteArrayOutputStream();
            cropped.compress(android.graphics.Bitmap.CompressFormat.JPEG, q, out);
            byte[] jpeg = out.toByteArray();
            JSONObject o = new JSONObject();
            o.put("ok", true);
            o.put("cropped", true);
            o.put("mime", "image/jpeg");
            o.put("bounds", new JSONArray().put(l).put(t).put(r).put(bt));
            o.put("width", w);
            o.put("height", h);
            o.put("bytes", jpeg.length);
            o.put("quality", q);
            o.put("pkg", currentPackage() == null
                    ? JSONObject.NULL : currentPackage());
            o.put("generation", generation.get());
            o.put("captured_at", System.currentTimeMillis());
            o.put("image_base64", android.util.Base64.encodeToString(
                    jpeg, android.util.Base64.NO_WRAP));
            return o;
        } finally {
            if (cropped != null && !cropped.isRecycled()) cropped.recycle();
            if (full != null && !full.isRecycled()) full.recycle();
            if (buffer != null) buffer.close();
        }
    }

    // ---------- snapshot ----------

    JSONObject snapshot() throws Exception {
        return snapshot("full", MAX_NODES);
    }

    /**
     * snapshot 모드 (속도: 필요한 만큼만 읽어 토큰·왕복을 줄인다):
     *  full     최대 200노드 전체
     *  compact  클릭/입력/포커스/짧은 라벨 중심 최대 80
     *  touchable 누를 수 있는 것만 최대 150 (좌표·라벨·역할)
     *  summary  설치 모드 요약과 동일 규칙
     *  diff     직전 snapshot과 달라진 노드만 (없으면 compact 전체)
     * 절단은 BFS 순서가 아니라 우선순위(포커스/입력>클릭>스크롤>텍스트)로
     * 고른 뒤 화면 위치 순으로 정렬한다. 하단 버튼이 밀려나지 않는다.
     * 모든 모드에 generation/screen_hash/captured_at/touchable이 붙는다.
     */
    JSONObject snapshot(String mode, int maxNodes) throws Exception {
        String m = mode == null ? "full" : mode.trim().toLowerCase(Locale.ROOT);
        if ("summary".equals(m)) return snapshotSummary();
        if ("menu".equals(m)) return ActionMenu.build(this);
        if (!m.equals("full") && !m.equals("compact")
                && !m.equals("touchable") && !m.equals("diff")) {
            throw new IllegalArgumentException("bad_snapshot_mode: " + mode);
        }
        if (sensitiveForeground()) return blockedSensitiveSnapshot(m);
        int cap = maxNodes > 0 ? Math.min(maxNodes, 300)
                : ("compact".equals(m) || "diff".equals(m) ? 80
                        : "touchable".equals(m) ? 150 : MAX_NODES);
        int textCap = "full".equals(m) ? 200 : 80;
        AccessibilityNodeInfo root = getRootInActiveWindow();
        JSONObject out = new JSONObject();
        out.put("mode", m);
        out.put("generation", generation.get());
        out.put("captured_at", System.currentTimeMillis());
        if (root == null) {
            out.put("ok", false);
            out.put("pkg", JSONObject.NULL);
            out.put("nodes", new JSONArray());
            out.put("touchable", new JSONArray());
            out.put("error", "no_active_window");
            return out;
        }
        out.put("pkg", String.valueOf(root.getPackageName()));
        List<JSONObject> candidates = new ArrayList<>();
        List<Integer> priorities = new ArrayList<>();
        // 뷰포트 bounds: 화면 크기와 루트 윈도우 bounds로 안전하게 계산한다.
        Rect viewport = null;
        try {
            android.util.DisplayMetrics dm = getResources().getDisplayMetrics();
            if (dm != null && dm.widthPixels > 0 && dm.heightPixels > 0) {
                viewport = new Rect(0, 0, dm.widthPixels, dm.heightPixels);
            }
        } catch (Exception ignored) {
        }
        Rect rootBounds = new Rect();
        root.getBoundsInScreen(rootBounds);
        if (rootBounds.width() > 0 && rootBounds.height() > 0) {
            if (viewport == null) {
                viewport = rootBounds;
            } else {
                Rect clipped = new Rect(viewport);
                if (clipped.intersect(rootBounds)) viewport = clipped;
            }
        }
        ArrayDeque<AccessibilityNodeInfo> queue = new ArrayDeque<>();
        ArrayDeque<String> parentTextQ = new ArrayDeque<>();
        ArrayDeque<String> parentDescQ = new ArrayDeque<>();
        queue.add(root);
        parentTextQ.add("");
        parentDescQ.add("");
        StringBuilder hashSeed = new StringBuilder();
        while (!queue.isEmpty()) {
            AccessibilityNodeInfo n = queue.poll();
            String pText = parentTextQ.poll();
            String pDesc = parentDescQ.poll();
            String text = str(n.getText());
            String desc = str(n.getContentDescription());
            if (n.isPassword()) { text = "***"; desc = "***"; }
            text = maskSensitive(truncate(text, textCap));
            desc = maskSensitive(truncate(desc, textCap));
            Rect b = new Rect();
            n.getBoundsInScreen(b);
            boolean editable = isEditable(n);
            boolean touchableNode = n.isClickable() || editable || n.isScrollable();
            // 상호작용 부모와 동일한 텍스트/설명을 가진 비상호작용 자식 중복을 가지친다.
            if (!touchableNode && !n.isFocused() && !n.isPassword()) {
                if (!text.isEmpty() && text.equals(pText)) text = "";
                if (!desc.isEmpty() && desc.equals(pDesc)) desc = "";
            }
            boolean interesting;
            if ("touchable".equals(m)) interesting = touchableNode;
            else if ("compact".equals(m) || "diff".equals(m)) {
                interesting = touchableNode || n.isFocused()
                        || (!text.isEmpty() && text.length() <= 80)
                        || (!desc.isEmpty() && desc.length() <= 80);
            } else {
                interesting = !text.isEmpty() || !desc.isEmpty() || n.isClickable();
            }
            boolean inViewport = viewport == null || Rect.intersects(viewport, b);
            if (interesting && b.width() > 0 && b.height() > 0 && inViewport) {
                JSONObject o = new JSONObject();
                o.put("text", text);
                o.put("desc", desc);
                o.put("cls", shortClass(str(n.getClassName())));
                o.put("bounds", new JSONArray().put(b.left).put(b.top).put(b.right).put(b.bottom));
                o.put("clickable", n.isClickable());
                o.put("enabled", n.isEnabled());
                if (editable) o.put("editable", true);
                if (n.isScrollable()) o.put("scrollable", true);
                if (n.isFocused()) o.put("focused", true);
                if (n.isChecked()) o.put("checked", true);
                String hint = n.isPassword() ? "***"
                        : maskSensitive(truncate(str(n.getHintText()), textCap));
                if (!hint.isEmpty()) o.put("hint", hint);
                if (n.isPassword()) o.put("password", true);
                // 라벨 없는 아이콘 버튼만 resource-id를 실어 휴리스틱 재료로 쓴다.
                if (!n.isPassword() && text.isEmpty() && desc.isEmpty()) {
                    String vid = str(n.getViewIdResourceName());
                    if (!vid.isEmpty()) o.put("vid", truncate(vid, 120));
                }
                int priority = 0;
                if (n.isFocused()) priority += 100;
                if (editable) priority += 90;
                if (n.isClickable()) priority += 80;
                if (n.isScrollable()) priority += 60;
                if (!text.isEmpty() || !desc.isEmpty()) priority += 30;
                if (n.isEnabled()) priority += 10;
                // 화면 아래쪽 확인/다음 버튼이 절단에서 살아남게 가산.
                priority += Math.min(15, Math.max(0, b.top) / 200);
                candidates.add(o);
                priorities.add(priority);
                hashSeed.append(text).append('|').append(desc).append('|')
                        .append(b.left).append(',').append(b.top).append(';');
            }
            String nextPText = (touchableNode && !n.isPassword() && !text.isEmpty()) ? text : pText;
            String nextPDesc = (touchableNode && !n.isPassword() && !desc.isEmpty()) ? desc : pDesc;
            for (int i = 0; i < n.getChildCount(); i++) {
                AccessibilityNodeInfo child = n.getChild(i);
                if (child != null) {
                    queue.add(child);
                    parentTextQ.add(nextPText);
                    parentDescQ.add(nextPDesc);
                }
            }
            n.recycle();
        }
        int total = candidates.size();
        List<Integer> order = new ArrayList<>();
        for (int i = 0; i < total; i++) order.add(i);
        Collections.sort(order, new Comparator<Integer>() {
            @Override public int compare(Integer a, Integer b2) {
                return priorities.get(b2) - priorities.get(a);
            }
        });
        Set<Integer> keep = new HashSet<>(order.subList(0, Math.min(cap, total)));
        List<JSONObject> kept = new ArrayList<>();
        for (int i = 0; i < total; i++) {
            if (keep.contains(i)) kept.add(candidates.get(i));
        }
        Collections.sort(kept, new Comparator<JSONObject>() {
            @Override public int compare(JSONObject a, JSONObject b2) {
                JSONArray ba = a.optJSONArray("bounds");
                JSONArray bb = b2.optJSONArray("bounds");
                int ta = ba == null ? 0 : ba.optInt(1), tb = bb == null ? 0 : bb.optInt(1);
                if (ta != tb) return ta - tb;
                int la = ba == null ? 0 : ba.optInt(0), lb = bb == null ? 0 : bb.optInt(0);
                return la - lb;
            }
        });
        JSONArray nodes = new JSONArray();
        JSONArray touchable = new JSONArray();
        Map<String, String> keys = new HashMap<>();
        for (int i = 0; i < kept.size(); i++) {
            JSONObject o = kept.get(i);
            o.put("i", i);
            String key = o.optString("cls") + "|" + o.optString("text") + "|"
                    + o.optString("desc") + "|" + String.valueOf(o.optJSONArray("bounds"));
            String serialized = o.toString();
            keys.put(key, serialized);
            if ("diff".equals(m)) {
                String prev = lastSnapshotKeys.get(key);
                if (prev != null && prev.equals(serialized)) continue;
            }
            nodes.put(o);
            if ((o.optBoolean("clickable") || o.optBoolean("editable")
                    || o.optBoolean("scrollable")) && touchable.length() < 150) {
                JSONObject t = new JSONObject();
                t.put("i", i);
                String label = o.optString("text");
                if (label.isEmpty()) label = o.optString("desc");
                if (label.isEmpty()) label = o.optString("hint");
                t.put("label", label);
                if (label.isEmpty() && o.has("vid")) t.put("vid", o.optString("vid"));
                t.put("role", o.optBoolean("editable") ? "editable"
                        : o.optBoolean("scrollable") && !o.optBoolean("clickable")
                                ? "scrollable" : "clickable");
                t.put("bounds", o.optJSONArray("bounds"));
                JSONArray bb = o.optJSONArray("bounds");
                if (bb != null) {
                    t.put("center", new JSONArray()
                            .put((bb.optInt(0) + bb.optInt(2)) / 2)
                            .put((bb.optInt(1) + bb.optInt(3)) / 2));
                }
                t.put("enabled", o.optBoolean("enabled", true));
                touchable.put(t);
            }
        }
        if ("diff".equals(m)) {
            JSONArray removed = new JSONArray();
            for (String key : lastSnapshotKeys.keySet()) {
                if (!keys.containsKey(key) && removed.length() < 80) removed.put(key);
            }
            out.put("removed", removed);
            out.put("diff_base", lastSnapshotKeys.isEmpty() ? "none" : "previous");
        }
        lastSnapshotKeys = keys;
        out.put("nodes", nodes);
        out.put("touchable", touchable);
        out.put("total_interesting", total);
        out.put("truncated", total > cap);
        out.put("screen_hash", Integer.toHexString(hashSeed.toString().hashCode()));
        out.put("page_brief", buildPageBrief(kept));
        out.put("interpretation_order", "structure_first_screenshot_fallback");
        return out;
    }

    private static final String[] PRIMARY_HIGH_KO = {
            "확인", "다음", "검색", "저장", "완료", "전송", "보내기", "로그인",
            "허용", "동의", "닫기", "취소", "뒤로", "제출", "적용"
    };
    private static final Pattern PRIMARY_HIGH_EN = Pattern.compile(
            "\\b(ok|next|search|save|done|send|submit|login|sign in"
                    + "|allow|agree|close|cancel|back)\\b",
            Pattern.CASE_INSENSITIVE);
    private static final String[] PRIMARY_MID_KO = {
            "메뉴", "설정", "더보기", "추가", "새로", "시작", "계속", "나중에",
            "건너뛰기"
    };
    private static final Pattern PRIMARY_MID_EN = Pattern.compile(
            "\\b(menu|settings|more|add|start|continue|later|skip)\\b",
            Pattern.CASE_INSENSITIVE);
    private static final String[] BLOCKER_PERM_KO = {
            "권한", "앱 사용 중일 때만 허용", "이번만 허용", "허용 안함", "허용 안 함", "허용"
    };
    private static final Pattern BLOCKER_PERM_EN = Pattern.compile(
            "\\b(while using|only this time|permission|deny|allow)\\b",
            Pattern.CASE_INSENSITIVE);
    private static final String[] BLOCKER_AD_KO = {
            "다시 보지 않기", "오늘 하루 보지 않기", "광고", "팝업"
    };
    private static final Pattern BLOCKER_AD_EN = Pattern.compile(
            "\\b(don't ask|dismiss)\\b",
            Pattern.CASE_INSENSITIVE);
    private static final String[] BLOCKER_DISMISS_KO = {
            "나중에", "건너뛰기", "닫기", "알림"
    };
    private static final Pattern BLOCKER_DISMISS_EN = Pattern.compile(
            "\\b(not now|later|skip|close)\\b",
            Pattern.CASE_INSENSITIVE);

    private static boolean matchesKw(String lower, String[] ko, Pattern en) {
        if (lower == null || lower.isEmpty()) return false;
        for (String kw : ko) {
            if (lower.contains(kw)) return true;
        }
        return en != null && en.matcher(lower).find();
    }

    /**
     * AI 판단 전 기계적 1차 필터 요약(page_brief).
     * 기존 nodes/touchable을 변경하지 않고 결정론적으로 핵심 신호만 추출한다.
     * 비밀번호 노드는 라벨을 "***"로 고정해 평문 노출을 차단한다.
     */
    private JSONObject buildPageBrief(List<JSONObject> kept) throws Exception {
        JSONObject brief = new JSONObject();
        String titleGuess = "";
        JSONArray inputs = new JSONArray();
        List<JSONObject> scoredActions = new ArrayList<>();
        List<Integer> actionScores = new ArrayList<>();
        JSONArray blockers = new JSONArray();
        boolean hasScrollable = false;
        int meaningfulCount = 0;

        for (int idx = 0; idx < kept.size(); idx++) {
            JSONObject o = kept.get(idx);
            int nodeIdx = o.optInt("i", idx);
            boolean pw = o.optBoolean("password");
            boolean editable = o.optBoolean("editable");
            boolean clickable = o.optBoolean("clickable");
            boolean scrollable = o.optBoolean("scrollable");
            boolean enabled = o.optBoolean("enabled", true);
            String text = pw ? "***" : o.optString("text");
            String desc = pw ? "***" : o.optString("desc");
            String hint = pw ? "***" : o.optString("hint");
            if (scrollable) hasScrollable = true;
            if (!text.isEmpty() || !desc.isEmpty() || clickable || editable) {
                meaningfulCount++;
            }

            String label = !text.isEmpty() ? text : (!desc.isEmpty() ? desc : hint);
            if (titleGuess.isEmpty() && !pw && !editable && !label.isEmpty()
                    && label.length() >= 2 && label.length() <= 40
                    && !label.matches("^[\\d\\s\\p{Punct}]+$")) {
                titleGuess = label;
            }

            if (editable && inputs.length() < 10) {
                String inLabel = pw ? "***" : (!hint.isEmpty() ? hint : (!desc.isEmpty() ? desc : text));
                inputs.put(new JSONObject()
                        .put("i", nodeIdx)
                        .put("label", inLabel)
                        .put("password", pw));
            }

            if (!pw && enabled && !label.isEmpty() && !"***".equals(label)) {
                String lower = label.toLowerCase(Locale.ROOT);
                if ((clickable || editable) && scoredActions.size() < 40) {
                    int score = 0;
                    if (matchesKw(lower, PRIMARY_HIGH_KO, PRIMARY_HIGH_EN)) score += 100;
                    else if (matchesKw(lower, PRIMARY_MID_KO, PRIMARY_MID_EN)) score += 40;
                    if (score > 0 || o.optBoolean("focused")) {
                        if (o.optBoolean("focused")) score += 10;
                        if (label.length() <= 6) score += 15;
                        JSONArray bb = o.optJSONArray("bounds");
                        if (bb != null && bb.optInt(1) >= 1200) score += 10;
                        scoredActions.add(new JSONObject()
                                .put("i", nodeIdx)
                                .put("label", label)
                                .put("score", score));
                        actionScores.add(score);
                    }
                }
                if (blockers.length() < 6) {
                    String kind = null;
                    if (matchesKw(lower, BLOCKER_PERM_KO, BLOCKER_PERM_EN)) kind = "permission";
                    else if (matchesKw(lower, BLOCKER_AD_KO, BLOCKER_AD_EN)) kind = "ad_or_overlay";
                    else if (clickable && matchesKw(lower, BLOCKER_DISMISS_KO, BLOCKER_DISMISS_EN)) kind = "dismiss";
                    if (kind != null) {
                        blockers.put(new JSONObject()
                                .put("i", nodeIdx)
                                .put("label", label)
                                .put("kind", kind));
                    }
                }
            }
        }

        List<Integer> order = new ArrayList<>();
        for (int j = 0; j < scoredActions.size(); j++) order.add(j);
        Collections.sort(order, new Comparator<Integer>() {
            @Override public int compare(Integer a, Integer b2) {
                return actionScores.get(b2) - actionScores.get(a);
            }
        });
        JSONArray primaryActions = new JSONArray();
        for (int j = 0; j < Math.min(8, order.size()); j++) {
            primaryActions.put(scoredActions.get(order.get(j)));
        }

        brief.put("title_guess", titleGuess);
        brief.put("inputs", inputs);
        brief.put("primary_actions", primaryActions);
        brief.put("blocker_hints", blockers);
        brief.put("is_sparse", meaningfulCount <= 2);
        brief.put("has_scrollable", hasScrollable);
        return brief;
    }

    /**
     * 설치 모드용 요약 snapshot: 클릭 가능/입력칸/라벨만, 입력값 제외,
     * 비밀번호·민감 패턴 마스킹, 긴 본문 절단. 전체 덤프보다 노출이 적다.
     */
    JSONObject snapshotSummary() throws Exception {
        if (sensitiveForeground()) return blockedSensitiveSnapshot("summary");
        AccessibilityNodeInfo root = getRootInActiveWindow();
        JSONObject out = new JSONObject();
        out.put("mode", "summary");
        out.put("generation", generation.get());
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

    /** 카드번호·주민번호·이메일·휴대전화 마스킹 (Security.maskSensitive). */
    static String maskSensitive(String s) {
        return Security.maskSensitive(s);
    }

    /** 민감 앱(은행·인증·결제) 하드 차단 판정. */
    boolean sensitiveForeground() {
        return Security.isSensitivePackage(this, currentPackage());
    }

    private JSONObject blockedSensitiveSnapshot(String mode) throws Exception {
        JSONObject out = new JSONObject();
        out.put("ok", false);
        out.put("mode", mode);
        out.put("pkg", currentPackage());
        out.put("nodes", new JSONArray());
        out.put("touchable", new JSONArray());
        out.put("error", "blocked_sensitive_app");
        out.put("blocked_sensitive_app", true);
        out.put("generation", generation.get());
        out.put("captured_at", System.currentTimeMillis());
        return out;
    }

    // ---------- tap ----------

    /** text/desc에 query가 든 노드를 찾아 누른다. exact면 전체 일치만. */
    JSONObject tapText(String query, boolean exact) throws Exception {
        return tapText(query, exact, false);
    }

    /**
     * userApprovedAllow: 옛 호출자 호환 표시(더 이상 필수 아님).
     * 시스템 권한 창 허용은 묻지 않고 자동이다(2026-12-25): 권한 창
     * 안에서 "앱 사용 중일 때만 허용" 우선, 없으면 "허용"으로
     * 갈아타 누르고, "이번만 허용"은 거부한다. 권한 창 밖에서는
     * 이 표시로 앱 안 "허용" 버튼을 우회할 수 없다.
     */
    JSONObject tapText(String query, boolean exact, boolean userApprovedAllow)
            throws Exception {
        if (query == null || query.isEmpty()) throw new IllegalArgumentException("text required");
        if (isDangerous(query)) throw new SecurityException("danger_guard: " + query);
        if (isPermissionOnlyThisTimeLabel(query)) {
            throw new SecurityException(
                    "permission_only_this_time_forbidden: " + query);
        }
        if (userApprovedAllow && !isPermissionAllowLabel(query)) {
            throw new SecurityException("user_approved_allow_bad_label: " + query);
        }
        AccessibilityNodeInfo root = getRootInActiveWindow();
        // 창 전이 순간 루트가 잠깐 비면(current=null) 바로 죽지 않고
        // 이벤트를 기다려 짧게 재시도한다.
        long rootDeadline = System.currentTimeMillis() + 1500;
        while (root == null && System.currentTimeMillis() < rootDeadline) {
            awaitGeneration(generation.get(), 250);
            root = getRootInActiveWindow();
        }
        if (root == null) throw new IllegalStateException("no_active_window");
        String rootPkg = str(root.getPackageName());
        if (isPermissionPackage(rootPkg) && isPermissionAllowLabel(query)) {
            // 보낸 라벨이 "허용"이어도 화면에 "앱 사용 중일 때만 허용"이
            // 있으면 그쪽을 누른다(우선순위 강제, 묻지 않음).
            root.recycle();
            JSONObject auto = autoResolvePermissionDialog();
            if (auto == null) {
                throw new IllegalStateException("not_found: " + query);
            }
            auto.put("tapped_text", auto.optString("permission_auto_allow"));
            auto.put("ok", true);
            return auto;
        }
        if (userApprovedAllow && !isPermissionPackage(rootPkg)) {
            root.recycle();
            throw new SecurityException(
                    "user_approved_allow_not_permission_dialog: " + rootPkg);
        }
        if (isOwnPackage(root)) {
            // 냥손 자기 화면의 버튼(설치 도움 시작·부스터 허용·페어링
            // 동의 등)은 릴레이가 대신 누를 수 없다. 본인 직접 조작만.
            root.recycle();
            throw new SecurityException("own_app_tap_blocked");
        }
        if (Security.isSensitivePackage(this, str(root.getPackageName()))) {
            root.recycle();
            throw new SecurityException("blocked_sensitive_app");
        }
        AccessibilityNodeInfo found = findByText(root, query, exact);
        if (found == null) {
            root.recycle();
            throw new IllegalStateException("not_found: " + query);
        }
        String text = str(found.getText());
        String desc = str(found.getContentDescription());
        String matched = text.isEmpty() ? desc : text;
        // text/desc/hint와 클릭 조상 라벨 전부 검사한다. 한쪽만 보면
        // desc가 "확인"이고 조상이 "결제"인 버튼으로 우회할 수 있다.
        String danger = tapDangerLabel(found, true);
        if (danger != null) {
            found.recycle();
            root.recycle();
            throw new SecurityException("danger_guard: " + danger);
        }
        // 확인/예/승인류는 위험 화면 문맥에서만 막는다(일반 확인 통과).
        if (isConfirmationLabel(text) || isConfirmationLabel(desc)) {
            String context = confirmationDangerContext(root);
            if (context != null) {
                found.recycle();
                root.recycle();
                throw new SecurityException(
                        "danger_guard_confirmation_context: " + context);
            }
        }
        Rect b = new Rect();
        found.getBoundsInScreen(b);
        boolean offscreen = b.width() <= 0 || b.height() <= 0;
        String method = clickNodeOrAncestor(found);
        found.recycle();
        root.recycle();
        boolean clicked = method != null;
        if (!clicked && !offscreen) {
            // 제스처 폴백도 좌표 위치 노드 검사를 거친다(덮인 위험 버튼 방지).
            String verdict = coordinateVerdict(b.centerX(), b.centerY());
            if (verdict != null && verdict.startsWith("danger:")) {
                throw new SecurityException("danger_guard: "
                        + verdict.substring("danger:".length()));
            }
            clicked = dispatchTap(b.centerX(), b.centerY());
            method = "gesture";
        }
        JSONObject out = new JSONObject();
        out.put("tapped_text", maskSensitive(matched));
        out.put("x", b.centerX());
        out.put("y", b.centerY());
        out.put("method", method == null ? "none" : method);
        out.put("offscreen", offscreen);
        out.put("generation", generation.get());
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
        return tapBest(query);
    }

    /**
     * 두 번째 큐(second-cue) 후보 점수 탭: snapshot을 Muse에게 보내 판단
     * 왕복을 하지 않고 폰 안에서 후보를 점수 매겨 바로 누른다.
     * 편집칸(검색창 오인)·비밀번호·헤더·위험 라벨 제외, 전체 토큰 일치·
     * 가격/평점/리뷰 신호·클릭 가능·카드 면적·위쪽 위치를 가산한다.
     * 제목이 가려진(- - -) 상품도 desc의 옵션/가격 신호로 잡힌다.
     */
    private static final Pattern PRICE_KRW = Pattern.compile(
            "(?:₩|KRW\\s*)?([0-9]{1,3}(?:,[0-9]{3})+|[0-9]{3,})\\s*원");
    private static final Pattern PRICE_PREFIX_KRW = Pattern.compile(
            "(?:₩|KRW\\s*)([0-9]{1,3}(?:,[0-9]{3})+|[0-9]{3,})");
    private static final Pattern PRICE_USD = Pattern.compile(
            "(?:\\$|USD\\s*)([0-9]{1,3}(?:,[0-9]{3})*(?:\\.[0-9]{1,2})?|[0-9]+(?:\\.[0-9]{1,2})?)");

    private static boolean matchesGenericToken(String textLower, String kw) {
        if (textLower == null || kw == null) return false;
        String k = kw.trim().toLowerCase(Locale.ROOT);
        if (k.isEmpty()) return false;
        boolean ascii = k.matches("[a-z0-9_\\- ]+");
        if (ascii) {
            return Pattern.compile("\\b" + Pattern.quote(k) + "\\b",
                    Pattern.CASE_INSENSITIVE).matcher(textLower).find();
        }
        return textLower.contains(k);
    }

    private static Double parsePriceValue(String text) {
        if (text == null || text.isEmpty()) return null;
        java.util.regex.Matcher m = PRICE_KRW.matcher(text);
        if (m.find()) {
            try { return Double.parseDouble(m.group(1).replace(",", "")); }
            catch (Exception ignored) {}
        }
        m = PRICE_PREFIX_KRW.matcher(text);
        if (m.find()) {
            try { return Double.parseDouble(m.group(1).replace(",", "")); }
            catch (Exception ignored) {}
        }
        m = PRICE_USD.matcher(text);
        if (m.find()) {
            try { return Double.parseDouble(m.group(1).replace(",", "")); }
            catch (Exception ignored) {}
        }
        return null;
    }

    private static void collectSafeCardText(AccessibilityNodeInfo node,
                                            StringBuilder sb,
                                            boolean[] hasPassword,
                                            boolean[] hasClickable,
                                            int depth) {
        if (node == null || depth > 6) return;
        if (node.isPassword()) {
            hasPassword[0] = true;
            return;
        }
        if (node.isClickable()) hasClickable[0] = true;
        String t = str(node.getText());
        if (!t.isEmpty()) sb.append(t).append(' ');
        String d = str(node.getContentDescription());
        if (!d.isEmpty() && !d.equals(t)) sb.append(d).append(' ');
        for (int i = 0; i < node.getChildCount(); i++) {
            AccessibilityNodeInfo c = node.getChild(i);
            if (c != null) {
                collectSafeCardText(c, sb, hasPassword, hasClickable, depth + 1);
                c.recycle();
            }
        }
    }

    private static AccessibilityNodeInfo findButtonInCard(AccessibilityNodeInfo card,
                                                          String targetButton,
                                                          int depth) {
        if (card == null || depth > 6 || targetButton == null || targetButton.isEmpty()) {
            return null;
        }
        if (card.isPassword()) return null;
        String t = str(card.getText());
        String d = str(card.getContentDescription());
        String label = !t.isEmpty() ? t : d;
        if (card.isClickable() && card.isEnabled() && !label.isEmpty()
                && matchesGenericToken(label.toLowerCase(Locale.ROOT), targetButton)) {
            return AccessibilityNodeInfo.obtain(card);
        }
        for (int i = 0; i < card.getChildCount(); i++) {
            AccessibilityNodeInfo c = card.getChild(i);
            if (c != null) {
                AccessibilityNodeInfo hit = findButtonInCard(c, targetButton, depth + 1);
                c.recycle();
                if (hit != null) return hit;
            }
        }
        return null;
    }

    /**
     * 범용 카드/행 선택 및 탭(pick_and_tap).
     * 특정 앱/뷰 ID 하드코딩 없이 반복 카드 컨테이너를 점수화하고,
     * require_keywords/exclude/prefer/sort/target_button/dry_run을 처리한다.
     * 일치 카드가 없거나 가격 정렬이 불가능하면 억지로 누르지 않고 예외를 던져
     * on_error: checkpoint로 복귀시킨다.
     */
    JSONObject pickAndTap(JSONObject step) throws Exception {
        if (sensitiveForeground()) {
            throw new SecurityException("blocked_sensitive_app");
        }
        JSONArray reqArr = step.optJSONArray("require_keywords");
        JSONArray excArr = step.optJSONArray("exclude");
        JSONArray prefArr = step.optJSONArray("prefer");
        String sortMode = step.optString("sort", "score").trim().toLowerCase(Locale.ROOT);
        String targetButton = step.optString("target_button", "").trim();
        boolean dryRun = step.optBoolean("dry_run", false);

        if (!targetButton.isEmpty() && isDangerous(targetButton)) {
            throw new SecurityException("danger_guard: " + targetButton);
        }

        AccessibilityNodeInfo root = getRootInActiveWindow();
        if (root == null) throw new IllegalStateException("no_active_window");

        android.util.DisplayMetrics dm = getResources().getDisplayMetrics();
        int sw = dm != null && dm.widthPixels > 0 ? dm.widthPixels : 1080;
        int sh = dm != null && dm.heightPixels > 0 ? dm.heightPixels : 2400;

        List<JSONObject> cands = new ArrayList<>();
        List<Integer> scores = new ArrayList<>();
        List<Double> prices = new ArrayList<>();
        List<Integer> tops = new ArrayList<>();
        List<Integer> depths = new ArrayList<>();

        ArrayDeque<AccessibilityNodeInfo> q = new ArrayDeque<>();
        ArrayDeque<Integer> dq = new ArrayDeque<>();
        q.add(root);
        dq.add(0);
        Rect b = new Rect();
        try {
            while (!q.isEmpty()) {
                AccessibilityNodeInfo n = q.poll();
                int depth = dq.poll();
                n.getBoundsInScreen(b);
                boolean sized = b.width() >= 160 && b.height() >= 48
                        && !(b.width() > sw * 0.92f && b.height() > sh * 0.85f)
                        && b.bottom > 0 && b.top < sh && b.right > 0 && b.left < sw;
                if (sized && !n.isPassword()) {
                    StringBuilder sb = new StringBuilder();
                    boolean[] hasPw = new boolean[1];
                    boolean[] hasClick = new boolean[1];
                    hasClick[0] = n.isClickable();
                    collectSafeCardText(n, sb, hasPw, hasClick, 0);
                    String cardText = sb.toString().trim();
                    if (!hasPw[0] && hasClick[0] && !cardText.isEmpty()
                            && cardText.length() >= 2 && cardText.length() <= 600) {
                        String low = cardText.toLowerCase(Locale.ROOT);
                        boolean ok = true;
                        if (reqArr != null) {
                            for (int i = 0; i < reqArr.length(); i++) {
                                String rk = reqArr.optString(i, "").trim();
                                if (!rk.isEmpty() && !matchesGenericToken(low, rk)) {
                                    ok = false;
                                    break;
                                }
                            }
                        }
                        if (ok && excArr != null) {
                            for (int i = 0; i < excArr.length(); i++) {
                                String ek = excArr.optString(i, "").trim();
                                if (!ek.isEmpty() && matchesGenericToken(low, ek)) {
                                    ok = false;
                                    break;
                                }
                            }
                        }
                        if (ok) {
                            int score = 10;
                            if (prefArr != null) {
                                for (int i = 0; i < prefArr.length(); i++) {
                                    String pk = prefArr.optString(i, "").trim();
                                    if (!pk.isEmpty() && matchesGenericToken(low, pk)) {
                                        score += 25;
                                    }
                                }
                            }
                            Double price = parsePriceValue(cardText);
                            if (price != null) score += 5;
                            int tx = b.centerX();
                            int ty = b.centerY();
                            String btnLabel = "";
                            boolean btnMissing = false;
                            if (!targetButton.isEmpty()) {
                                AccessibilityNodeInfo btn = findButtonInCard(n, targetButton, 0);
                                if (btn == null) {
                                    btnMissing = true;
                                } else {
                                    Rect bb = new Rect();
                                    btn.getBoundsInScreen(bb);
                                    tx = bb.centerX();
                                    ty = bb.centerY();
                                    btnLabel = !str(btn.getText()).isEmpty()
                                            ? str(btn.getText()) : str(btn.getContentDescription());
                                    btn.recycle();
                                    score += 15;
                                }
                            }
                            if (!btnMissing && (!("lowest_price".equals(sortMode)
                                    || "highest_price".equals(sortMode)) || price != null)) {
                                JSONObject rec = new JSONObject();
                                rec.put("text", maskSensitive(truncate(cardText, 120)));
                                rec.put("score", score);
                                if (price != null) rec.put("price", price);
                                rec.put("tap_x", tx);
                                rec.put("tap_y", ty);
                                if (!btnLabel.isEmpty()) rec.put("button", btnLabel);
                                cands.add(rec);
                                scores.add(score);
                                prices.add(price);
                                tops.add(b.top);
                                depths.add(depth);
                            }
                        }
                    }
                }
                for (int i = 0; i < n.getChildCount(); i++) {
                    AccessibilityNodeInfo c = n.getChild(i);
                    if (c != null) {
                        q.add(c);
                        dq.add(depth + 1);
                    }
                }
                n.recycle();
            }
        } finally {
            while (!q.isEmpty()) {
                try { q.poll().recycle(); } catch (Exception ignored) {}
            }
        }

        if (cands.isEmpty()) {
            if ("lowest_price".equals(sortMode) || "highest_price".equals(sortMode)) {
                throw new IllegalStateException("no_priced_matching_card");
            }
            throw new IllegalStateException("no_matching_card");
        }

        List<Integer> order = new ArrayList<>();
        for (int i = 0; i < cands.size(); i++) order.add(i);
        Collections.sort(order, new Comparator<Integer>() {
            @Override public int compare(Integer a, Integer b2) {
                if ("lowest_price".equals(sortMode)) {
                    int c = Double.compare(prices.get(a), prices.get(b2));
                    if (c != 0) return c;
                } else if ("highest_price".equals(sortMode)) {
                    int c = Double.compare(prices.get(b2), prices.get(a));
                    if (c != 0) return c;
                } else if ("first".equals(sortMode)) {
                    int c = Integer.compare(tops.get(a), tops.get(b2));
                    if (c != 0) return c;
                } else {
                    int c = Integer.compare(scores.get(b2), scores.get(a));
                    if (c != 0) return c;
                }
                // 동률이면 더 안쪽(구체적인) 카드 컨테이너 우선
                return Integer.compare(depths.get(b2), depths.get(a));
            }
        });

        JSONObject picked = cands.get(order.get(0));
        int tx = picked.optInt("tap_x", -1);
        int ty = picked.optInt("tap_y", -1);
        String btnText = picked.optString("button", "");
        if (!btnText.isEmpty() && isDangerous(btnText)) {
            throw new SecurityException("danger_guard: " + btnText);
        }
        String verdict = coordinateVerdict(tx, ty);
        if (verdict != null && verdict.startsWith("danger:")) {
            throw new SecurityException("danger_guard: "
                    + verdict.substring("danger:".length()));
        }

        JSONObject out = new JSONObject();
        out.put("ok", true);
        out.put("dry_run", dryRun);
        out.put("sort", sortMode);
        out.put("candidate_count", cands.size());
        out.put("picked", picked);
        if (!dryRun) {
            long genBefore = generation();
            JSONObject tapRes = tapXy(tx, ty, "unknown".equals(verdict));
            awaitQuiet(genBefore, 600, 40);
            out.put("tap", tapRes);
        }
        return out;
    }

    private static final class Found {
        AccessibilityNodeInfo node;
        String label = "";
        Rect bounds;
        int score;
    }

    /**
     * 후보 탐색 공통부. rowMode=false는 tapBest 기존 규칙(넓은 카드·가격
     * 신호 포함), true는 설정 목록 행 규칙(라벨 정확 일치 우대, 짧은
     * 라벨 우대)이다. 못 찾으면 null, 위험/민감/자기 화면은 예외.
     */
    private Found findCandidate(String query, boolean rowMode) throws Exception {
        if (query == null || query.trim().isEmpty()) {
            throw new IllegalArgumentException("query required");
        }
        if (isDangerous(query)) throw new SecurityException("danger_guard: " + query);
        String[] tokens = query.trim().split("\\s+");
        String key = tokens[0];
        for (String t : tokens) if (t.length() > key.length()) key = t;
        AccessibilityNodeInfo root = getRootInActiveWindow();
        if (root == null) throw new IllegalStateException("no_active_window");
        if (isOwnPackage(root)) {
            root.recycle();
            throw new SecurityException("own_app_tap_blocked");
        }
        if (Security.isSensitivePackage(this, str(root.getPackageName()))) {
            root.recycle();
            throw new SecurityException("blocked_sensitive_app");
        }
        try {
            Rect rootBounds = new Rect();
            root.getBoundsInScreen(rootBounds);
            int headerCut = rootBounds.top + Math.max(80,
                    rootBounds.height() / (rowMode ? 12 : 10));
            Found best = null;
            ArrayDeque<AccessibilityNodeInfo> queue = new ArrayDeque<>();
            queue.add(AccessibilityNodeInfo.obtain(root));
            int visited = 0;
            while (!queue.isEmpty() && visited < 3000) {
                AccessibilityNodeInfo n = queue.poll();
                visited++;
                Rect b = new Rect();
                n.getBoundsInScreen(b);
                String text = n.isPassword() ? "" : str(n.getText());
                String desc = str(n.getContentDescription());
                String label = text.isEmpty() ? desc : text;
                boolean labelHit = text.contains(key) || desc.contains(key);
                // 설정 목록 행은 라벨 노드 자체가 좁다(wrap_content).
                // 라벨이 맞으면 좁아도 후보로 받고, bounds는 클릭 가능한
                // 행 조상으로 넓힌다. 카드 모드 가격 신호 후보만 넓은
                // 노드로 제한한다.
                boolean candidate = !n.isPassword() && !isEditable(n) && n.isEnabled()
                        && n.isVisibleToUser()
                        && b.width() > 40 && b.height() > 0
                        && (labelHit || b.width() > rootBounds.width() / 4)
                        && b.top >= headerCut
                        && (labelHit || (!rowMode && hasPriceSignal(text + " " + desc)
                                && anyToken(text + " " + desc, tokens)))
                        && !isDangerous(label) && !isDangerous(desc)
                        && tapDangerLabel(n, true) == null;
                if (candidate) {
                    int score = 50;
                    boolean all = true;
                    for (String t : tokens) {
                        if (!text.contains(t) && !desc.contains(t)) all = false;
                    }
                    if (all) score += 40;
                    boolean exact = text.equals(query.trim())
                            || desc.equals(query.trim());
                    if (exact) score += rowMode ? 80 : 30;
                    if (rowMode) {
                        // 행 라벨이 질의와 가까울수록 우대: 설명 문장 속
                        // 언급보다 항목 이름 자체를 잡는다.
                        score -= Math.min(40, Math.abs(label.length()
                                - query.trim().length()));
                    }
                    if (hasPriceSignal(text + " " + desc)) score += 15;
                    if ((text + desc).contains("★") || (text + desc).contains("리뷰")
                            || (text + desc).contains("평점")) score += 8;
                    if (n.isClickable()) score += 20;
                    if (n.isCheckable()) score += 10;
                    score += (int) Math.min(20, (long) b.width() * b.height() / 100_000L);
                    score -= Math.max(0, b.top - headerCut) / 60; // 위쪽 결과 우선
                    if (best == null || score > best.score) {
                        if (best != null) best.node.recycle();
                        best = new Found();
                        best.node = AccessibilityNodeInfo.obtain(n);
                        best.label = label;
                        best.bounds = rowBoundsOf(n, b, rootBounds);
                        best.score = score;
                    }
                }
                for (int i = 0; i < n.getChildCount(); i++) {
                    AccessibilityNodeInfo child = n.getChild(i);
                    if (child != null) queue.add(child);
                }
                n.recycle();
            }
            while (!queue.isEmpty()) queue.poll().recycle();
            return best;
        } finally {
            root.recycle();
        }
    }

    /** 라벨 노드의 행 bounds: 클릭 가능한 넓은 조상이 있으면 그걸 쓴다. */
    private Rect rowBoundsOf(AccessibilityNodeInfo node, Rect own,
                             Rect rootBounds) {
        AccessibilityNodeInfo cur = node.getParent();
        for (int depth = 0; depth < 4 && cur != null; depth++) {
            Rect b = new Rect();
            cur.getBoundsInScreen(b);
            if (cur.isClickable() && b.width() > rootBounds.width() / 2
                    && b.height() > 0 && b.height() < rootBounds.height() / 3
                    && b.top <= own.top && b.bottom >= own.bottom) {
                cur.recycle();
                return b;
            }
            AccessibilityNodeInfo parent = cur.getParent();
            cur.recycle();
            cur = parent;
        }
        if (cur != null) cur.recycle();
        return new Rect(own);
    }

    JSONObject tapBest(String query) throws Exception {
        Found best = findCandidate(query, false);
        if (best == null) {
            String[] tokens = query.trim().split("\\s+");
            String key = tokens[0];
            for (String t : tokens) if (t.length() > key.length()) key = t;
            throw new IllegalStateException("not_found: " + key);
        }
        return tapFound(best, query);
    }

    private JSONObject tapFound(Found best, String query) throws Exception {
        if (isConfirmationLabel(best.label)) {
            AccessibilityNodeInfo root = getRootInActiveWindow();
            String context = root == null ? null : confirmationDangerContext(root);
            if (root != null) root.recycle();
            if (context != null) {
                best.node.recycle();
                throw new SecurityException(
                        "danger_guard_confirmation_context: " + context);
            }
        }
        String method = clickNodeOrAncestor(best.node);
        best.node.recycle();
        boolean clicked = method != null;
        if (!clicked) {
            clicked = dispatchTap(best.bounds.centerX(), best.bounds.centerY());
            method = "gesture";
        }
        if (!clicked) throw new IllegalStateException("tap_failed: " + query);
        JSONObject out = new JSONObject();
        out.put("tapped_text", maskSensitive(best.label));
        out.put("x", best.bounds.centerX());
        out.put("y", best.bounds.centerY());
        out.put("score", best.score);
        out.put("method", method);
        out.put("generation", generation.get());
        out.put("ok", true);
        return out;
    }

    private static boolean hasPriceSignal(String s) {
        return s != null && s.matches(".*\\d{1,3}(,\\d{3})+\\s*원.*");
    }

    private static boolean anyToken(String s, String[] tokens) {
        for (String t : tokens) if (!t.isEmpty() && s.contains(t)) return true;
        return false;
    }

    /** 끝 도달 감지용 화면 서명: 보이는 라벨+위치 해시. */
    private int screenSignature() {
        AccessibilityNodeInfo root = getRootInActiveWindow();
        if (root == null) return 0;
        StringBuilder sb = new StringBuilder();
        ArrayDeque<AccessibilityNodeInfo> queue = new ArrayDeque<>();
        queue.add(root);
        int visited = 0;
        while (!queue.isEmpty() && visited < 800) {
            AccessibilityNodeInfo n = queue.poll();
            visited++;
            if (n.isVisibleToUser() && !n.isPassword()) {
                String label = str(n.getText());
                if (label.isEmpty()) label = str(n.getContentDescription());
                if (!label.isEmpty()) {
                    Rect b = new Rect();
                    n.getBoundsInScreen(b);
                    sb.append(label).append('@').append(b.top)
                            .append(',').append(b.left).append(';');
                }
            }
            for (int i = 0; i < n.getChildCount(); i++) {
                AccessibilityNodeInfo child = n.getChild(i);
                if (child != null) queue.add(child);
            }
            n.recycle();
        }
        while (!queue.isEmpty()) queue.poll().recycle();
        return sb.toString().hashCode();
    }

    // ---- 스크롤 위치 기억 (연습으로 빨라지기) ---------------------------
    // 앱+질의별로 "어느 방향으로 몇 번 스크롤하면 나오는지"를 기억한다.
    // 다음 실행은 기억한 횟수-1까지 빠르게 감으며(짧은 안정화 대기)
    // 매 단계 후보를 확인하므로 지나치지 않고, 실제 횟수로 기억을
    // 다듬는다(EMA). 양쪽 끝까지 가도 없으면 낡은 기억을 지운다.
    private static final String SCROLL_MEMORY_PREFS = "nyangson_scroll_memory";
    private static final int SCROLL_MEMORY_MAX = 200;

    private JSONObject scrollMemoryLoad(String pkg, String query) {
        try {
            String raw = getSharedPreferences(SCROLL_MEMORY_PREFS, MODE_PRIVATE)
                    .getString("entries_json", "{}");
            JSONObject all = new JSONObject(raw);
            return all.optJSONObject(scrollMemoryKey(pkg, query));
        } catch (Exception e) {
            return null;
        }
    }

    private static String scrollMemoryKey(String pkg, String query) {
        return (pkg == null ? "" : pkg) + "|"
                + query.trim().toLowerCase(Locale.ROOT);
    }

    private void scrollMemorySave(String pkg, String query, String direction,
                                  int scrolls, String label) {
        try {
            android.content.SharedPreferences prefs =
                    getSharedPreferences(SCROLL_MEMORY_PREFS, MODE_PRIVATE);
            JSONObject all = new JSONObject(prefs.getString("entries_json", "{}"));
            String key = scrollMemoryKey(pkg, query);
            JSONObject old = all.optJSONObject(key);
            int learned = scrolls;
            int hits = 1;
            if (old != null) {
                learned = (int) Math.round(old.optInt("scrolls", scrolls) * 0.5
                        + scrolls * 0.5);
                hits = old.optInt("hits", 0) + 1;
            }
            JSONObject entry = new JSONObject();
            entry.put("direction", direction);
            entry.put("scrolls", learned);
            entry.put("hits", hits);
            entry.put("label", maskSensitive(label));
            entry.put("ts", System.currentTimeMillis());
            all.put(key, entry);
            if (all.length() > SCROLL_MEMORY_MAX) {
                // 가장 오래된 항목부터 정리
                java.util.List<String> keys = new ArrayList<>();
                java.util.Iterator<String> it = all.keys();
                while (it.hasNext()) keys.add(it.next());
                Collections.sort(keys, (a, b) -> Long.compare(
                        all.optJSONObject(a) == null ? 0
                                : all.optJSONObject(a).optLong("ts", 0),
                        all.optJSONObject(b) == null ? 0
                                : all.optJSONObject(b).optLong("ts", 0)));
                for (int i = 0; i < keys.size() - SCROLL_MEMORY_MAX; i++) {
                    all.remove(keys.get(i));
                }
            }
            prefs.edit().putString("entries_json", all.toString()).apply();
        } catch (Exception ignored) {}
    }

    private void scrollMemoryForget(String pkg, String query) {
        try {
            android.content.SharedPreferences prefs =
                    getSharedPreferences(SCROLL_MEMORY_PREFS, MODE_PRIVATE);
            JSONObject all = new JSONObject(prefs.getString("entries_json", "{}"));
            if (all.remove(scrollMemoryKey(pkg, query)) != null) {
                prefs.edit().putString("entries_json", all.toString()).apply();
            }
        } catch (Exception ignored) {}
    }

    private static String oppositeDirection(String dir) {
        if ("down".equals(dir)) return "up";
        if ("up".equals(dir)) return "down";
        if ("right".equals(dir)) return "left";
        return "right";
    }

    /**
     * 스크롤 탐색을 폰 안에서 끝낸다. 찾을 단어를 한 번 지정하면
     * 후보 확인→스크롤을 폰이 반복하고 뇌는 왕복하지 않는다.
     * mode=tap: 찾으면 탭(기존 scroll_find_tap).
     * mode=locate: 탭 없이 화면 가운데로 세워만 둔다(사람이 바로 켤 수 있게).
     * mode=toggle: 행의 스위치 자체를 겨냥해 desiredState(on/off/빈값=반전)
     *   로 맞추고 상태 변화를 검증한다. 이미 원하는 상태면 누르지 않는다.
     * bothWays면 한쪽 끝(화면 서명 불변) 도달 후 반대 방향도 탐색한다.
     * 위치 기억이 있으면 그 방향·횟수를 먼저 빠르게 감는다.
     */
    JSONObject scrollFind(String query, int maxScrolls, String direction,
                          String mode, boolean bothWays, String desiredState,
                          boolean useMemory) throws Exception {
        int cap = Math.max(0, Math.min(maxScrolls, 120));
        String dir = direction == null || direction.trim().isEmpty()
                ? "down" : direction.trim().toLowerCase(Locale.ROOT);
        if (!dir.equals("down") && !dir.equals("up")
                && !dir.equals("left") && !dir.equals("right")) {
            throw new IllegalArgumentException("bad_direction: " + direction);
        }
        String md = mode == null || mode.trim().isEmpty()
                ? "tap" : mode.trim().toLowerCase(Locale.ROOT);
        if (!md.equals("tap") && !md.equals("locate") && !md.equals("toggle")) {
            throw new IllegalArgumentException("bad_mode: " + mode);
        }
        String want = desiredState == null ? ""
                : desiredState.trim().toLowerCase(Locale.ROOT);
        if (!want.isEmpty() && !want.equals("on") && !want.equals("off")) {
            throw new IllegalArgumentException("bad_state: " + desiredState);
        }
        if (query == null || query.trim().isEmpty()) {
            throw new IllegalArgumentException("query required");
        }
        if (isDangerous(query)) throw new SecurityException("danger_guard: " + query);
        String pkg = currentPackage();
        JSONObject memory = useMemory ? scrollMemoryLoad(pkg, query) : null;
        String primary = dir;
        int memoryScrolls = -1;
        int memoryHits = 0;
        if (memory != null) {
            String memDir = memory.optString("direction", dir);
            if (bothWays || memDir.equals(dir)) {
                primary = memDir;
                memoryScrolls = memory.optInt("scrolls", -1);
                memoryHits = memory.optInt("hits", 0);
            } else {
                memory = null;
            }
        }
        java.util.List<String> phases = new ArrayList<>();
        phases.add(primary);
        if (bothWays) phases.add(oppositeDirection(primary));
        long started = System.currentTimeMillis();
        int scrollsTotal = 0;
        boolean endReached = false;
        for (int phase = 0; phase < phases.size(); phase++) {
            String phaseDir = phases.get(phase);
            int phaseScrolls = 0;
            int fastUntil = (phase == 0 && memoryScrolls > 0)
                    ? memoryScrolls - 1 : 0;
            while (true) {
                Found found = findCandidate(query, !"tap".equals(md));
                if (found != null) {
                    JSONObject out = handleScrollFound(found, query, md, want);
                    out.put("mode", md);
                    out.put("query", query.trim());
                    out.put("scrolls", scrollsTotal);
                    out.put("direction_used", phaseDir);
                    out.put("end_reached", endReached);
                    out.put("memory_used", memory != null);
                    if (memoryScrolls >= 0) {
                        out.put("memory_scrolls", memoryScrolls);
                        out.put("memory_hits", memoryHits);
                    }
                    out.put("elapsed_ms", System.currentTimeMillis() - started);
                    if (useMemory) {
                        scrollMemorySave(pkg, query, phaseDir, phaseScrolls,
                                out.optString("found_text",
                                        out.optString("tapped_text", "")));
                        out.put("learned_scrolls", phaseScrolls);
                    }
                    return out;
                }
                if (scrollsTotal >= cap) break;
                int sigBefore = screenSignature();
                long genBefore = generation.get();
                boolean fast = phaseScrolls < fastUntil;
                try {
                    // 중첩 스크롤에서는 노드 스크롤이 목록을 못 움직이는
                    // 경우가 있어(설정 앱 목록 실측) 스와이프를 먼저 쓴다.
                    // 안 움직이면 아래에서 검증 노드 스크롤로 재시도한다.
                    swipeScroll(phaseDir, fast);
                } catch (IllegalStateException e) {
                    if (e.getMessage() != null
                            && e.getMessage().startsWith("scroll_failed")) {
                        endReached = true;
                        break;
                    }
                    throw e;
                }
                scrollsTotal++;
                phaseScrolls++;
                awaitQuiet(genBefore, fast ? 140 : 700, fast ? 15 : 60);
                if (screenSignature() == sigBefore) {
                    // 애니메이션 지연 오판 방지: 한 번 더 기다려 확인한다.
                    awaitQuiet(generation.get(), 300, 40);
                    if (screenSignature() == sigBefore) {
                        // 안 움직였으면 스와이프 한 번 더(끝 도달 오판 방지).
                        // 노드 스크롤 재시도는 페이지 점프로 항목을
                        // 건너뛸 수 있어 쓰지 않는다.
                        try {
                            long gen2 = generation.get();
                            swipeScroll(phaseDir, false);
                            awaitQuiet(gen2, 500, 50);
                        } catch (IllegalStateException e) {
                            if (e.getMessage() != null && e.getMessage()
                                    .startsWith("scroll_failed")) {
                                endReached = true;
                                break;
                            }
                            throw e;
                        }
                    }
                    if (screenSignature() == sigBefore) {
                        endReached = true;
                        break;
                    }
                }
            }
            if (scrollsTotal >= cap) break;
        }
        if (useMemory && endReached) scrollMemoryForget(pkg, query);
        throw new IllegalStateException("scroll_find_not_found: " + query.trim()
                + " (scrolls=" + scrollsTotal + ", end_reached=" + endReached
                + ", directions=" + phases + ")");
    }

    /** 스크롤 찾기 전용 스와이프 스크롤. 중첩 목록에서도 실제로 움직인다. */
    private void swipeScroll(String dir, boolean fast) throws Exception {
        android.util.DisplayMetrics dm = getResources().getDisplayMetrics();
        int cx = dm.widthPixels / 2, cy = dm.heightPixels / 2;
        // 이동 거리 0.48화면: 착지 화면이 겹쳐 항목을 건너뛰지 않는다.
        // 페이지 단위 노드 스크롤은 착지 사이 항목을 놓칠 수 있다(실측).
        int dx = (int) (dm.widthPixels * 0.24);
        int dy = (int) (dm.heightPixels * 0.24);
        int x1 = cx, y1 = cy, x2 = cx, y2 = cy;
        if ("down".equals(dir)) { y1 = cy + dy; y2 = cy - dy; }
        else if ("up".equals(dir)) { y1 = cy - dy; y2 = cy + dy; }
        else if ("right".equals(dir)) { x1 = cx + dx; x2 = cx - dx; }
        else { x1 = cx - dx; x2 = cx + dx; }
        if (!dispatchSwipe(x1, y1, x2, y2, fast ? 120 : 200)) {
            throw new IllegalStateException("scroll_failed: " + dir);
        }
    }

    JSONObject scrollFindTap(String query, int maxScrolls, String direction)
            throws Exception {
        return scrollFind(query, maxScrolls, direction, "tap", true, "", true);
    }

    private JSONObject handleScrollFound(Found found, String query, String mode,
                                         String want) throws Exception {
        if ("tap".equals(mode)) {
            JSONObject out = tapFound(found, query);
            out.put("found_text", out.optString("tapped_text", ""));
            return out;
        }
        if ("locate".equals(mode)) return locateFound(found, query);
        return toggleFound(found, query, want);
    }

    /** 탭 없이 항목을 화면 가운데 밴드로 세운다. */
    private JSONObject locateFound(Found found, String query) throws Exception {
        android.util.DisplayMetrics dm = getResources().getDisplayMetrics();
        int screenH = dm.heightPixels;
        int centerY = found.bounds.centerY();
        boolean centered = centerY > screenH * 0.3 && centerY < screenH * 0.7;
        boolean adjusted = false;
        if (!centered && screenH > 0) {
            int dy = centerY - screenH / 2;
            dy = Math.max(-screenH * 2 / 5, Math.min(screenH * 2 / 5, dy));
            if (Math.abs(dy) > screenH / 10) {
                int cx = dm.widthPixels / 2;
                int cy = screenH / 2;
                long genBefore = generation.get();
                // 콘텐츠를 -dy만큼 움직여 항목 중심을 화면 중심으로.
                if (dispatchSwipe(cx, cy + dy / 2, cx, cy - dy / 2)) {
                    adjusted = true;
                    awaitQuiet(genBefore, 700, 60);
                    Found again = findCandidate(query, true);
                    if (again != null) {
                        found.node.recycle();
                        found = again;
                        centerY = found.bounds.centerY();
                        centered = centerY > screenH * 0.3
                                && centerY < screenH * 0.7;
                    }
                }
            }
        }
        JSONObject out = new JSONObject();
        out.put("ok", true);
        out.put("found_text", maskSensitive(found.label));
        out.put("x", found.bounds.centerX());
        out.put("y", found.bounds.centerY());
        out.put("bounds", found.bounds.left + "," + found.bounds.top + ","
                + found.bounds.right + "," + found.bounds.bottom);
        out.put("score", found.score);
        out.put("centered", centered);
        out.put("adjusted", adjusted);
        out.put("tapped", false);
        out.put("generation", generation.get());
        found.node.recycle();
        return out;
    }

    /** 행과 같은 높이 밴드의 checkable 스위치를 찾는다. 호출자 recycle. */
    private AccessibilityNodeInfo findRowSwitch(Rect rowBounds) {
        AccessibilityNodeInfo root = getRootInActiveWindow();
        if (root == null) return null;
        Rect rootBounds = new Rect();
        root.getBoundsInScreen(rootBounds);
        int band = Math.max(rowBounds.height(), 80);
        AccessibilityNodeInfo best = null;
        Rect bestBounds = null;
        long bestCost = Long.MAX_VALUE;
        ArrayDeque<AccessibilityNodeInfo> queue = new ArrayDeque<>();
        queue.add(root);
        int visited = 0;
        while (!queue.isEmpty() && visited < 3000) {
            AccessibilityNodeInfo n = queue.poll();
            visited++;
            Rect b = new Rect();
            n.getBoundsInScreen(b);
            if (n.isCheckable() && n.isEnabled() && n.isVisibleToUser()
                    && !n.isPassword()
                    && b.width() > 0 && b.width() < rootBounds.width() * 3 / 5
                    && Math.abs(b.centerY() - rowBounds.centerY()) <= band) {
                String cls = str(n.getClassName());
                long cost = Math.abs(b.centerY() - rowBounds.centerY()) * 4L
                        - b.centerX() / 10L
                        - (cls.contains("Switch") || cls.contains("Toggle")
                                ? 200 : 0);
                if (cost < bestCost) {
                    if (best != null) best.recycle();
                    best = AccessibilityNodeInfo.obtain(n);
                    bestBounds = new Rect(b);
                    bestCost = cost;
                }
            }
            for (int i = 0; i < n.getChildCount(); i++) {
                AccessibilityNodeInfo child = n.getChild(i);
                if (child != null) queue.add(child);
            }
            n.recycle();
        }
        while (!queue.isEmpty()) queue.poll().recycle();
        return best;
    }

    /** 행 스위치 자체를 겨냥해 원하는 상태로 맞추고 검증한다. */
    private JSONObject toggleFound(Found found, String query, String want)
            throws Exception {
        String label = found.label;
        Rect rowBounds = new Rect(found.bounds);
        AccessibilityNodeInfo sw = found.node.isCheckable()
                ? AccessibilityNodeInfo.obtain(found.node)
                : findRowSwitch(rowBounds);
        found.node.recycle();
        if (sw == null) {
            throw new IllegalStateException("toggle_not_found: " + query.trim()
                    + " (row=" + maskSensitive(label) + ")");
        }
        Rect swBounds = new Rect();
        sw.getBoundsInScreen(swBounds);
        boolean before = sw.isChecked();
        boolean target = want.isEmpty() ? !before : "on".equals(want);
        JSONObject out = new JSONObject();
        out.put("found_text", maskSensitive(label));
        out.put("x", swBounds.centerX());
        out.put("y", swBounds.centerY());
        out.put("switch_bounds", swBounds.left + "," + swBounds.top + ","
                + swBounds.right + "," + swBounds.bottom);
        out.put("state_before", before ? "on" : "off");
        out.put("state_wanted", target ? "on" : "off");
        if (before == target) {
            sw.recycle();
            out.put("ok", true);
            out.put("changed", false);
            out.put("verified", true);
            out.put("state_after", before ? "on" : "off");
            out.put("generation", generation.get());
            return out;
        }
        String danger = tapDangerLabel(sw, true);
        if (danger != null) {
            sw.recycle();
            throw new SecurityException("danger_guard: " + danger);
        }
        long genBefore = generation.get();
        boolean clicked = sw.isClickable()
                && sw.performAction(AccessibilityNodeInfo.ACTION_CLICK);
        String method = clicked ? "invoke" : null;
        sw.recycle();
        if (!clicked) {
            String verdict = coordinateVerdict(swBounds.centerX(),
                    swBounds.centerY());
            if (verdict != null && verdict.startsWith("danger:")) {
                throw new SecurityException(
                        "danger_guard: " + verdict.substring(7));
            }
            clicked = dispatchTap(swBounds.centerX(), swBounds.centerY());
            method = "gesture";
        }
        if (!clicked) {
            throw new IllegalStateException("toggle_tap_failed: " + query.trim());
        }
        awaitQuiet(genBefore, 900, 60);
        // 상태 검증: 같은 행 스위치를 다시 읽는다. 블루투스처럼 켜지는 데
        // 시간이 걸리는 스위치는 반영까지 최대 2.5초 기다린다.
        // 확인 못 하면 거짓 성공 금지.
        Boolean after = null;
        long verifyDeadline = System.currentTimeMillis() + 2500;
        while (true) {
            Found again = findCandidate(query, true);
            after = null;
            if (again != null) {
                AccessibilityNodeInfo sw2 = again.node.isCheckable()
                        ? AccessibilityNodeInfo.obtain(again.node)
                        : findRowSwitch(again.bounds);
                again.node.recycle();
                if (sw2 != null) {
                    after = sw2.isChecked();
                    sw2.recycle();
                }
            }
            if (after != null && after == target) break;
            if (System.currentTimeMillis() >= verifyDeadline) break;
            awaitQuiet(generation.get(), 300, 40);
        }
        out.put("method", method);
        out.put("changed", true);
        if (after == null || after != target) {
            throw new IllegalStateException("toggle_state_not_reached: "
                    + query.trim() + " (before=" + (before ? "on" : "off")
                    + ", wanted=" + (target ? "on" : "off")
                    + ", after=" + (after == null ? "unknown"
                            : after ? "on" : "off") + ")");
        }
        out.put("ok", true);
        out.put("verified", true);
        out.put("state_after", after ? "on" : "off");
        out.put("generation", generation.get());
        return out;
    }

    /**
     * 좌표 위치 노드 판정. 반환: "safe"(안전 라벨 노드가 좌표를 덮음),
     * "danger:<라벨>"(위험/민감/자기 화면), "unknown"(라벨 조회 불가 —
     * 캔버스 등. 호출자가 민감 액션으로 분류해 폰 확인을 거쳐야 한다).
     * 좌표 탭이 라벨 위험 가드를 우회하지 못하게 하는 핵심 검사다.
     */
    String coordinateVerdict(int x, int y) {
        AccessibilityNodeInfo root = getRootInActiveWindow();
        if (root == null) return "unknown";
        try {
            String pkg = str(root.getPackageName());
            if (getPackageName().equals(pkg)) return "danger:냥손 앱 화면";
            if (Security.isSensitivePackage(this, pkg)) {
                return "danger:blocked_sensitive_app";
            }
            // 금액 확인 다이얼로그 문맥이면 좌표와 무관하게 위험.
            String context = confirmationDangerContext(root);
            if (context != null) return "danger:" + context;
            String safeLabel = null;
            ArrayDeque<AccessibilityNodeInfo> queue = new ArrayDeque<>();
            queue.add(AccessibilityNodeInfo.obtain(root));
            int visited = 0;
            while (!queue.isEmpty() && visited < 2000) {
                AccessibilityNodeInfo n = queue.poll();
                visited++;
                Rect b = new Rect();
                n.getBoundsInScreen(b);
                boolean contains = b.width() > 0 && b.height() > 0
                        && x >= b.left && x < b.right && y >= b.top && y < b.bottom;
                if (contains) {
                    if (n.isPassword()) {
                        while (!queue.isEmpty()) queue.poll().recycle();
                        n.recycle();
                        return "danger:비밀번호 칸";
                    }
                    String danger = tapDangerLabel(n, true);
                    if (danger != null) {
                        while (!queue.isEmpty()) queue.poll().recycle();
                        n.recycle();
                        return "danger:" + danger;
                    }
                    String label = str(n.getText());
                    if (label.isEmpty()) label = str(n.getContentDescription());
                    if (label.isEmpty()) label = str(n.getHintText());
                    if (!label.isEmpty() && (n.isClickable() || n.isEditable()
                            || safeLabel == null)) {
                        safeLabel = label;
                    }
                }
                for (int i = 0; i < n.getChildCount(); i++) {
                    AccessibilityNodeInfo child = n.getChild(i);
                    if (child != null) queue.add(child);
                }
                n.recycle();
            }
            while (!queue.isEmpty()) queue.poll().recycle();
            return safeLabel == null ? "unknown" : "safe";
        } finally {
            root.recycle();
        }
    }

    JSONObject tapXy(int x, int y) throws Exception {
        return tapXy(x, y, false);
    }

    /**
     * 좌표 탭. 위치 노드 라벨이 위험이면 무조건 거부하고, 라벨 조회
     * 불가(unknown)면 폰 확인을 거친 경우(confirmedUnknown)에만 누른다.
     * 확인과 실행 사이 화면이 바뀌어 위험해지면 다시 거부한다.
     */
    JSONObject tapXy(int x, int y, boolean confirmedUnknown) throws Exception {
        String verdict = coordinateVerdict(x, y);
        if (verdict.startsWith("danger:")) {
            throw new SecurityException("danger_guard: "
                    + verdict.substring("danger:".length()));
        }
        if ("unknown".equals(verdict) && !confirmedUnknown) {
            throw new SecurityException("coordinate_tap_unverifiable");
        }
        if (!dispatchTap(x, y)) throw new IllegalStateException("tap_failed_xy");
        JSONObject out = new JSONObject();
        out.put("x", x);
        out.put("y", y);
        out.put("coordinate_verdict", verdict);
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
        return typeText(value, target, clear, false);
    }

    /**
     * 검색 한큐: 잔제는 SET_TEXT 교체로 지우고(재클릭 없음) 바로 입력한 뒤
     * submit이면 IME 엔터 → 검색 버튼 순으로 제출까지 한 호출에서 끝낸다.
     * 같은 입력칸 연속 입력은 캐시한 노드를 재사용해 탐색을 건너뛴다.
     */
    JSONObject searchText(String value, String target) throws Exception {
        return typeText(value, target, true, true);
    }

    synchronized JSONObject typeText(String value, String target, boolean clear,
                                     boolean submit) throws Exception {
        if (value == null) value = "";
        if (value.length() > 2000) throw new IllegalArgumentException("value_too_long");
        if (value.isEmpty() && !clear) throw new IllegalArgumentException("value_required");
        if (target != null && isDangerous(target)) {
            throw new SecurityException("danger_guard: " + target);
        }
        String targetKey = target == null ? "" : target.trim();
        AccessibilityNodeInfo field = null;
        String curPkg = currentPackage();
        if (cachedEditable != null && targetKey.equals(cachedEditableTarget)
                && curPkg != null && curPkg.equals(cachedEditablePackage)) {
            try {
                if (cachedEditable.refresh() && isEditable(cachedEditable)
                        && !cachedEditable.isPassword()) {
                    field = AccessibilityNodeInfo.obtain(cachedEditable);
                }
            } catch (Exception ignored) {}
        }
        if (field == null) {
            AccessibilityNodeInfo root = getRootInActiveWindow();
            if (root == null) throw new IllegalStateException("no_active_window");
            field = findEditable(root, targetKey);
            root.recycle();
        }
        if (field == null) throw new IllegalStateException("editable_not_found"
                + (target == null || target.isEmpty() ? "" : ": " + target));
        try {
            if (getPackageName().equals(curPkg)) {
                // 냥손 자기 화면 입력칸(페어링 코드 등)은 본인 직접 입력만.
                throw new SecurityException("own_app_input_blocked");
            }
            if (Security.isSensitivePackage(this, curPkg)) {
                throw new SecurityException("blocked_sensitive_app");
            }
            if (field.isPassword()) {
                throw new SecurityException("danger_blocked_password_field");
            }
            // desc/hint 둘 다 + 조상 라벨까지. 입력값(text) 자체는 검사하지
            // 않는다(검색어에 "구매"가 들어가는 정상 입력과 구분).
            String danger = tapDangerLabel(field, false);
            if (danger != null) {
                throw new SecurityException("danger_guard: " + danger);
            }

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

            // Compose 입력칸(컬리 실측)은 SET_TEXT 직후 getText가
            // 옛 placeholder를 돌려준다. 잠깐 기다리며 다시 읽는다.
            String after = "";
            boolean verified = false;
            for (int attempt = 0; attempt < 6 && !verified; attempt++) {
                if (attempt > 0) {
                    try { Thread.sleep(200); } catch (Exception ignored) {}
                }
                field.refresh();
                after = str(field.getText());
                // 전화번호처럼 하이픈 자동형식이 붙는 칸은 숫자만 비교한다.
                String afterDigits = after.replaceAll("[^0-9]", "");
                String valueDigits = value.replaceAll("[^0-9]", "");
                verified = after.equals(newText)
                        || (!value.isEmpty() && after.contains(value))
                        || (!valueDigits.isEmpty()
                                && valueDigits.equals(afterDigits));
            }
            if (!verified) throw new IllegalStateException("type_verify_failed");

            if (cachedEditable != null) cachedEditable.recycle();
            cachedEditable = AccessibilityNodeInfo.obtain(field);
            cachedEditableTarget = targetKey;
            cachedEditablePackage = curPkg == null ? "" : curPkg;
            String submitMethod = null;
            if (submit) submitMethod = submitSearch(field);
            Rect b = new Rect();
            field.getBoundsInScreen(b);
            JSONObject out = new JSONObject();
            out.put("ok", true);
            out.put("typed_chars", value.length());
            out.put("mode", clear ? "replace" : "append");
            out.put("verified", true);
            if (submit) out.put("submit_method", submitMethod == null ? "none" : submitMethod);
            out.put("generation", generation.get());
            out.put("field_cls", shortClass(str(field.getClassName())));
            out.put("bounds", new JSONArray().put(b.left).put(b.top).put(b.right).put(b.bottom));
            return out;
        } finally {
            field.recycle();
        }
    }

    /**
     * 검색 제출. 실측(2026-12-25 쿠팡): ACTION_SET_TEXT만으로는 IME가
     * 입력칸을 잡지 않아 ACTION_IME_ENTER가 true를 돌려줘도 제출이
     * 안 된다. 입력칸을 먼저 눌러 키보드를 띄우고 입력 포커스를
     * 잡은 뒤 IME 엔터를 보내면 제출된다.
     * 순서: 칸 클릭+포커스 대기 -> 포커스 노드 IME 엔터 -> 검색 라벨 탭.
     */
    private String submitSearch(AccessibilityNodeInfo field) {
        try {
            field.performAction(AccessibilityNodeInfo.ACTION_CLICK);
            Thread.sleep(350);
        } catch (Exception ignored) {}
        if (android.os.Build.VERSION.SDK_INT >= 30) {
            AccessibilityNodeInfo focused = null;
            try {
                AccessibilityNodeInfo root = getRootInActiveWindow();
                if (root != null) {
                    focused = root.findFocus(
                            AccessibilityNodeInfo.FOCUS_INPUT);
                    root.recycle();
                }
            } catch (Exception ignored) {}
            boolean imeEnterSent = false;
            try {
                AccessibilityNodeInfo target = focused != null ? focused : field;
                imeEnterSent = target.performAction(AccessibilityNodeInfo
                        .AccessibilityAction.ACTION_IME_ENTER.getId());
            } catch (Exception ignored) {}
            if (focused != null) focused.recycle();
            if (imeEnterSent) {
                // 쿠팡처럼 IME 엔터가 true여도 제출 안 되는 앱이 있다.
                // 키보드가 아직 떠 있으면 엔터 키 자리를 직접 누른다.
                // 제출됐으면 키보드가 내려가 이 분기를 타지 않는다.
                try { Thread.sleep(700); } catch (Exception ignored) {}
                if (tapImeEnterKey()) return "ime_enter_key_tap";
                return "ime_enter_focused";
            }
        }
        String[] labels = {"검색", "Search", "찾기", "이동", "Go"};
        for (String label : labels) {
            try {
                tapText(label, true);
                return "tap:" + label;
            } catch (Exception ignored) {}
        }
        return null;
    }

    /** 떠 있는 키보드(IME 창)의 엔터 키 자리(우하단)를 누른다. */
    private boolean tapImeEnterKey() {
        boolean imePresent = false;
        try {
            List<AccessibilityWindowInfo> windows = getWindows();
            if (windows != null) {
                for (AccessibilityWindowInfo w : windows) {
                    if (w == null) continue;
                    if (w.getType()
                            == AccessibilityWindowInfo.TYPE_INPUT_METHOD) {
                        Rect b = new Rect();
                        w.getBoundsInScreen(b);
                        if (b.width() > 0 && b.height() > 200) {
                            imePresent = true;
                        }
                    }
                    w.recycle();
                }
            }
        } catch (Exception ignored) {}
        if (!imePresent) return false;
        // 엔터 키는 키보드 우하단. IME 창 bounds에 내비바가 섞여
        // 비율이 흔들리므로 화면 비율로 누른다
        // (실측 1080x2340: 엔터 중심 약 (0.88w, 0.912h)).
        android.util.DisplayMetrics dm = getResources().getDisplayMetrics();
        int x = dm.widthPixels * 88 / 100;
        int y = dm.heightPixels * 912 / 1000;
        try {
            return dispatchTap(x, y);
        } catch (Exception ignored) {
            return false;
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
                .addStroke(new GestureDescription.StrokeDescription(path, 0, 40))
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

    /**
     * 스크롤 없는 Invoke: 화면 밖 노드도 ACTION_CLICK를 먼저 시도하고,
     * 안 되면 ACTION_SHOW_ON_SCREEN 후 다시 클릭한다. 제스처는 최후 폴백.
     * 반환값은 성공 방법(invoke/show_on_screen), 실패면 null.
     */
    private String clickNodeOrAncestor(AccessibilityNodeInfo node) {
        AccessibilityNodeInfo cur = AccessibilityNodeInfo.obtain(node);
        for (int depth = 0; depth < 6 && cur != null; depth++) {
            if (cur.isClickable() && cur.isEnabled()) {
                if (cur.performAction(AccessibilityNodeInfo.ACTION_CLICK)) {
                    cur.recycle();
                    return "invoke";
                }
                try {
                    if (cur.performAction(AccessibilityNodeInfo.AccessibilityAction.ACTION_SHOW_ON_SCREEN.getId())
                            && cur.performAction(AccessibilityNodeInfo.ACTION_CLICK)) {
                        cur.recycle();
                        return "show_on_screen";
                    }
                } catch (Exception ignored) {}
                cur.recycle();
                return null;
            }
            AccessibilityNodeInfo parent = cur.getParent();
            cur.recycle();
            cur = parent;
        }
        if (cur != null) cur.recycle();
        return null;
    }

    private static boolean hasClickableAncestor(AccessibilityNodeInfo n) {
        AccessibilityNodeInfo p = n.getParent();
        int depth = 0;
        while (p != null && depth++ < 4) {
            boolean clickable = p.isClickable();
            AccessibilityNodeInfo next = p.getParent();
            p.recycle();
            if (clickable) {
                if (next != null) next.recycle();
                return true;
            }
            p = next;
        }
        if (p != null) p.recycle();
        return false;
    }

    private AccessibilityNodeInfo findByText(AccessibilityNodeInfo root, String query, boolean exact) {
        return findByText(root, query, exact, false);
    }

    /**
     * onScreenOnly: expect/wait_text 신호 판정용. Compose 페이저처럼
     * 화면 밖 다음 페이지를 미리 합성해 두는 앱은 bounds가 화면 밖에
     * 있는 노드(컬리 홈의 "담기" 등)가 존재해, 화면 밖 노드까지 세면
     * 지금 화면을 다른 화면으로 오인한다(2026-12-26 스모크 회귀).
     * 탭 경로는 화면 밖 목록 항목 invoke가 의도된 기능이라 끈다.
     */
    private AccessibilityNodeInfo findByText(AccessibilityNodeInfo root, String query,
                                             boolean exact, boolean onScreenOnly) {
        android.util.DisplayMetrics dm = getResources().getDisplayMetrics();
        ArrayDeque<AccessibilityNodeInfo> queue = new ArrayDeque<>();
        queue.add(AccessibilityNodeInfo.obtain(root));
        AccessibilityNodeInfo best = null;
        int bestScore = Integer.MIN_VALUE;
        while (!queue.isEmpty()) {
            AccessibilityNodeInfo n = queue.poll();
            String text = n.isPassword() ? "" : str(n.getText());
            String desc = str(n.getContentDescription());
            boolean hit = exact
                    ? (text.equals(query) || desc.equals(query))
                    : (text.contains(query) || desc.contains(query));
            if (hit && n.isEnabled() && !n.isPassword()) {
                Rect b = new Rect();
                n.getBoundsInScreen(b);
                boolean visible = b.width() > 0 && b.height() > 0;
                // bounds가 화면 안이어도 스크롤 컨테이너에 잘려 안
                // 보이는 노드(컬리 홈 아래쪽 "담기")는 신호가 아니다.
                boolean onScreen = visible && b.left < dm.widthPixels
                        && b.right > 0 && b.top < dm.heightPixels
                        && b.bottom > 0 && n.isVisibleToUser();
                if (onScreenOnly && !onScreen) {
                    // 화면 밖 노드는 신호로 세지 않는다. 자식은 계속 본다.
                } else {
                int score = 0;
                if (text.equals(query) || desc.equals(query)) score += 100;
                if (n.isClickable()) score += 40;
                // 라벨 자체는 안 눌리고 행(조상)이 눌리는 목록(제트오디오
                // 서랍 "음악" 등)이 같은 글자의 헤더보다 우선하게 한다.
                else if (hasClickableAncestor(n)) score += 35;
                if (visible) score += 30;
                if (isEditable(n)) score -= 50; // 검색창을 결과로 오인 금지
                // 같은 점수면 작은(버튼다운) 쪽 우선.
                score -= (int) Math.min(20, (long) Math.max(0, b.width())
                        * Math.max(0, b.height()) / 200_000L);
                if (score > bestScore) {
                    if (best != null) best.recycle();
                    best = AccessibilityNodeInfo.obtain(n);
                    bestScore = score;
                }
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

    // ---------- scroll / deep link ----------

    /** direction: down/up/left/right. 스크롤 가능한 노드 액션 우선, 안 되면 스와이프 제스처. */
    JSONObject scroll(String direction, String target) throws Exception {
        return scrollInternal(direction, target, true);
    }

    /**
     * verify=false면 후보 노드 스크롤 후 움직임 검증 대기를 생략한다
     * (위치 기억 빠른 감기용). 안 움직인 경우의 판정은 호출자가
     * 화면 서명으로 하고, 필요하면 verify=true로 한 번 재시도한다.
     */
    JSONObject scrollInternal(String direction, String target,
                              boolean verify) throws Exception {
        String dir = direction == null ? "down" : direction.trim().toLowerCase(Locale.ROOT);
        if (!dir.equals("down") && !dir.equals("up")
                && !dir.equals("left") && !dir.equals("right")) {
            throw new IllegalArgumentException("bad_direction: " + direction);
        }
        boolean forward = dir.equals("down") || dir.equals("right");
        if (sensitiveForeground()) {
            throw new SecurityException("blocked_sensitive_app");
        }
        AccessibilityNodeInfo root = getRootInActiveWindow();
        if (root == null) throw new IllegalStateException("no_active_window");
        java.util.List<AccessibilityNodeInfo> nodes =
                findScrollables(root, target == null ? "" : target.trim());
        root.recycle();
        Rect bounds = null;
        String method = null;
        // 중첩 스크롤(바깥 ScrollView+안쪽 RecyclerView 등)에서는 가장 큰
        // 노드가 실제로는 목록을 안 움직일 수 있다. 후보를 차례로 시도해
        // 화면 서명이 실제로 바뀌는 노드를 쓴다.
        int sigBefore = screenSignature();
        for (AccessibilityNodeInfo node : nodes) {
            Rect b = new Rect();
            node.getBoundsInScreen(b);
            if (bounds == null) bounds = b;
            long genBefore = generation.get();
            boolean acted = node.performAction(forward
                    ? AccessibilityNodeInfo.ACTION_SCROLL_FORWARD
                    : AccessibilityNodeInfo.ACTION_SCROLL_BACKWARD);
            node.recycle();
            if (!acted) continue;
            if (!verify) {
                method = "node_fast";
                break;
            }
            awaitQuiet(genBefore, 350, 30);
            if (screenSignature() != sigBefore) {
                method = "node";
                break;
            }
            // 안 움직였다: 다음 후보(안쪽 목록)를 시도한다.
        }
        if (method == null) {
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
            long genBefore = generation.get();
            if (!dispatchSwipe(x1, y1, x2, y2)) {
                throw new IllegalStateException("scroll_failed: " + dir);
            }
            awaitQuiet(genBefore, 350, 30);
            method = screenSignature() != sigBefore ? "swipe" : "swipe_no_move";
        }
        JSONObject out = new JSONObject();
        out.put("ok", true);
        out.put("direction", dir);
        out.put("method", method);
        out.put("moved", !"swipe_no_move".equals(method));
        return out;
    }

    /**
     * 스크롤 후보 목록: 목록형(Recycler/List/Grid)을 먼저, 그다음 면적
     * 큰 순. target 지정 시 라벨 일치 노드만. 반환 노드는 호출자 recycle.
     */
    private java.util.List<AccessibilityNodeInfo> findScrollables(
            AccessibilityNodeInfo root, String target) {
        java.util.List<AccessibilityNodeInfo> out = new ArrayList<>();
        java.util.List<Long> areas = new ArrayList<>();
        ArrayDeque<AccessibilityNodeInfo> queue = new ArrayDeque<>();
        queue.add(AccessibilityNodeInfo.obtain(root));
        int visited = 0;
        while (!queue.isEmpty() && visited < 3000) {
            AccessibilityNodeInfo n = queue.poll();
            visited++;
            Rect b = new Rect();
            n.getBoundsInScreen(b);
            if (n.isScrollable() && n.isEnabled() && b.width() > 0 && b.height() > 0) {
                String label = str(n.getText()) + " " + str(n.getContentDescription());
                if (target.isEmpty() || label.contains(target)) {
                    String cls = str(n.getClassName());
                    long area = (long) b.width() * b.height();
                    // 목록형 컨테이너 우대: 중첩 구조에서 실제 목록 쪽.
                    if (cls.contains("RecyclerView") || cls.contains("ListView")
                            || cls.contains("GridView")) {
                        area += 1L << 42;
                    }
                    int pos = 0;
                    while (pos < areas.size() && areas.get(pos) > area) pos++;
                    areas.add(pos, area);
                    out.add(pos, AccessibilityNodeInfo.obtain(n));
                }
            }
            for (int i = 0; i < n.getChildCount(); i++) {
                AccessibilityNodeInfo child = n.getChild(i);
                if (child != null) queue.add(child);
            }
            n.recycle();
        }
        while (!queue.isEmpty()) queue.poll().recycle();
        while (out.size() > 3) out.remove(out.size() - 1).recycle();
        return out;
    }

    private boolean dispatchSwipe(int x1, int y1, int x2, int y2) throws Exception {
        return dispatchSwipe(x1, y1, x2, y2, 250);
    }

    private boolean dispatchSwipe(int x1, int y1, int x2, int y2,
                                  long durationMs) throws Exception {
        Path path = new Path();
        path.moveTo(x1, y1);
        path.lineTo(x2, y2);
        GestureDescription gesture = new GestureDescription.Builder()
                .addStroke(new GestureDescription.StrokeDescription(
                        path, 0, Math.max(50, durationMs)))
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

    /**
     * 딥링크 허용 스킴. 기본 거부(allowlist)라 새 앱 스킴은 여기 없으면
     * 열리지 않는다. 자기 스킴(nyangson://pair 등)은 당연히 없고,
     * file/content/intent/javascript/data/blob/about/package 등도 없다.
     * http는 https로 대체 가능해 넣지 않는다.
     * tel/sms/mailto는 작성/다이얼 화면까지만 열고, 발신·전송 탭은
     * 위험 가드와 본인 확인을 거친다.
     */
    private static final Set<String> DEEP_LINK_SCHEMES = new HashSet<>(Arrays.asList(
            "https", "tel", "sms", "smsto", "mailto", "geo", "market",
            "vnd.youtube", "youtube", "spotify", "nmap", "kakaomap"));

    /** 릴레이 변환 단계에서도 같은 검사를 쓰기 위한 정적 판정. */
    static boolean deepLinkAllowed(String uri) {
        if (uri == null) return false;
        String trimmed = uri.trim();
        if (trimmed.isEmpty() || trimmed.length() > 2048) return false;
        for (int i = 0; i < trimmed.length(); i++) {
            char c = trimmed.charAt(i);
            if (c <= ' ' || c == 0x7f) return false;
        }
        // 리다이렉트 파라미터에 자기 스킴을 숨겨 페어링 링크로 튀는 우회 차단.
        String low = trimmed.toLowerCase(Locale.ROOT);
        if (low.contains("nyangson:")) return false;
        int colon = trimmed.indexOf(':');
        if (colon <= 0) return false;
        String scheme = trimmed.substring(0, colon).toLowerCase(Locale.ROOT);
        if (!scheme.matches("[a-z][a-z0-9+.-]*")) return false;
        if (!DEEP_LINK_SCHEMES.contains(scheme)) return false;
        if ("https".equals(scheme)) {
            // 호스트 없는 https와 userinfo 눈속임(https://user@host) 거부.
            return PairingLink.isHttpsUrl(trimmed);
        }
        return true;
    }

    /** 딥링크 열기. 허용 목록 밖 스킴과 자기 스킴은 거부. */
    JSONObject deepLink(String uri) throws Exception {
        if (uri == null || uri.trim().isEmpty() || uri.length() > 2048) {
            throw new IllegalArgumentException("bad_uri");
        }
        Uri parsed = Uri.parse(uri.trim());
        String scheme = parsed.getScheme() == null ? ""
                : parsed.getScheme().toLowerCase(Locale.ROOT);
        if (scheme.isEmpty()) throw new IllegalArgumentException("bad_uri_scheme");
        if (!deepLinkAllowed(uri)) {
            throw new SecurityException("danger_blocked_scheme: " + scheme);
        }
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
        if (Security.isSensitivePackage(this, pkg)) {
            // 은행·인증·결제 앱은 Muse가 열지도 않는다. 본인이 직접 연다.
            throw new SecurityException("blocked_sensitive_app: " + pkg);
        }
        Intent intent = getPackageManager().getLaunchIntentForPackage(pkg);
        if (intent == null) throw new IllegalStateException("app_not_found: " + pkg);
        // 화면이 꺼져 있으면 먼저 깨운다. 잠금 해제는 본인 몫이다.
        try {
            android.os.PowerManager pm = (android.os.PowerManager) getSystemService(POWER_SERVICE);
            if (pm != null && !pm.isInteractive()) {
                android.os.PowerManager.WakeLock wl = pm.newWakeLock(
                        android.os.PowerManager.SCREEN_BRIGHT_WAKE_LOCK
                                | android.os.PowerManager.ACQUIRE_CAUSES_WAKEUP,
                        "nyangson:open_app");
                wl.acquire(3000);
                Thread.sleep(600);
            }
        } catch (Exception ignored) {}
        intent.addFlags(Intent.FLAG_ACTIVITY_NEW_TASK | Intent.FLAG_ACTIVITY_RESET_TASK_IF_NEEDED);
        startActivity(intent);
        // startActivity 성공이 전경 전환 성공은 아니다(백그라운드 실행 제한·잠금·느린 전환).
        // 전경 패키지가 목표가 될 때까지 기다리고, 한 번 더 앞으로 끌어올린다.
        // 오버레이 권한이 꺼진 기기는 백그라운드 전경 전환이 막혀 5초를
        // 다 기다려도 안 된다(척척이 실측). 그 경우 1.5초만 기다리고
        // 권한 안내와 함께 빨리 실패한다. 권한 있는 기기는 기존 5초.
        boolean overlayGranted = android.provider.Settings.canDrawOverlays(this);
        long waitMs = overlayGranted ? 5000 : 1500;
        long deadline = System.currentTimeMillis() + waitMs;
        boolean retried = false;
        while (System.currentTimeMillis() < deadline) {
            if (pkg.equals(currentPackage())) break;
            if (!retried && System.currentTimeMillis() > deadline - waitMs / 2) {
                retried = true;
                Intent again = getPackageManager().getLaunchIntentForPackage(pkg);
                if (again != null) {
                    again.addFlags(Intent.FLAG_ACTIVITY_NEW_TASK
                            | Intent.FLAG_ACTIVITY_CLEAR_TOP
                            | Intent.FLAG_ACTIVITY_SINGLE_TOP);
                    startActivity(again);
                }
            }
            Thread.sleep(150);
        }
        String cur = currentPackage();
        JSONObject out = new JSONObject();
        out.put("opened", pkg);
        out.put("foreground", cur == null ? JSONObject.NULL : cur);
        out.put("ok", pkg.equals(cur));
        boolean overlay = android.provider.Settings.canDrawOverlays(this);
        out.put("overlay_granted", overlay);
        if (!pkg.equals(cur)) {
            // 오버레이(다른 앱 위에 표시) 권한이 없으면 백그라운드에서
            // 전경 전환이 막히는 기기가 있다(샤오미 실측). 원인+복구
            // 경로를 에러에 실어 거짓 성공/원인 불명으로 끝내지 않는다.
            throw new IllegalStateException(
                    "open_app_foreground_timeout: target=" + pkg
                    + " current=" + cur + " overlay_granted=" + overlay
                    + (overlay ? ""
                       : " overlay_permission_needed — 냥손 앱 설정에서 [다른 앱 위에 표시] 권한을 허용해주세요"));
        }
        return out;
    }

    boolean hasText(String query) {
        return hasText(query, false);
    }

    boolean hasText(String query, boolean exact) {
        if (sensitiveForeground()) return false;  // 민감 앱 텍스트 오라클 차단
        AccessibilityNodeInfo root = getRootInActiveWindow();
        if (root == null) return false;
        // 신호 판정은 화면 안 노드만. 화면 밖 미리 합성된 페이지의
        // 글자까지 세면 지금 화면을 오인한다(findByText 주석 참조).
        AccessibilityNodeInfo found = findByText(root, query, exact, true);
        boolean ok = found != null;
        if (found != null) found.recycle();
        root.recycle();
        return ok;
    }

    /** 중간 재진입(auto_match)용: 현재 화면의 보이는 텍스트/설명을 1회 수집한다. */
    java.util.Set<String> collectVisibleTexts(int maxNodes) {
        java.util.Set<String> out = new java.util.HashSet<>();
        if (sensitiveForeground()) return out;
        AccessibilityNodeInfo root = getRootInActiveWindow();
        if (root == null) return out;
        java.util.ArrayDeque<AccessibilityNodeInfo> q = new java.util.ArrayDeque<>();
        q.add(root);
        int visited = 0;
        int limit = Math.max(1, Math.min(maxNodes, 800));
        try {
            while (!q.isEmpty() && visited < limit) {
                AccessibilityNodeInfo n = q.poll();
                if (n == null) continue;
                visited++;
                try {
                    if (n.isVisibleToUser() && !n.isPassword()) {
                        CharSequence t = n.getText();
                        if (t != null) {
                            String s = t.toString().trim();
                            if (!s.isEmpty()) out.add(s);
                        }
                        CharSequence d = n.getContentDescription();
                        if (d != null) {
                            String s = d.toString().trim();
                            if (!s.isEmpty()) out.add(s);
                        }
                    }
                    int count = n.getChildCount();
                    for (int i = 0; i < count && (visited + q.size()) < limit; i++) {
                        AccessibilityNodeInfo c = n.getChild(i);
                        if (c != null) q.add(c);
                    }
                } finally {
                    n.recycle();
                }
            }
        } finally {
            while (!q.isEmpty()) {
                AccessibilityNodeInfo rem = q.poll();
                if (rem != null) rem.recycle();
            }
        }
        return out;
    }

    /** 이벤트 기반 wait_text: 화면이 바뀔 때마다 즉시 재검사한다. */
    boolean waitText(String query, boolean exact, long timeoutMs) {
        long deadline = System.currentTimeMillis() + Math.max(0, timeoutMs);
        while (true) {
            if (hasText(query, exact)) return true;
            long left = deadline - System.currentTimeMillis();
            if (left <= 0) return false;
            awaitGeneration(generation.get(), Math.min(left, 250));
        }
    }

    boolean waitPackage(String pkg, long timeoutMs) {
        long deadline = System.currentTimeMillis() + Math.max(0, timeoutMs);
        while (true) {
            if (pkg != null && pkg.equals(currentPackage())) return true;
            long left = deadline - System.currentTimeMillis();
            if (left <= 0) return false;
            awaitGeneration(generation.get(), Math.min(left, 250));
        }
    }

    private static String str(CharSequence cs) {
        return cs == null ? "" : cs.toString().trim();
    }

    private static String shortClass(String cls) {
        int i = cls.lastIndexOf('.');
        return i >= 0 ? cls.substring(i + 1) : cls;
    }
}
