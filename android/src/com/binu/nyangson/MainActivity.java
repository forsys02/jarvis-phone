package com.binu.nyangson;

import android.app.Activity;
import android.app.AlertDialog;
import android.content.ClipData;
import android.content.ClipboardManager;
import android.content.Context;
import android.content.ComponentName;
import android.content.Intent;
import android.net.Uri;
import android.os.Build;
import android.os.Bundle;
import android.os.Handler;
import android.graphics.Color;
import android.graphics.Typeface;
import android.graphics.drawable.GradientDrawable;
import android.os.Looper;
import android.os.PowerManager;
import android.provider.Settings;
import android.text.InputType;
import android.text.method.PasswordTransformationMethod;
import android.view.Gravity;
import android.view.View;
import android.view.ViewGroup;
import android.widget.Button;
import android.widget.EditText;
import android.widget.LinearLayout;
import android.widget.ScrollView;
import android.widget.Switch;
import android.widget.TextView;
import android.widget.Toast;

import org.json.JSONObject;

import java.io.File;
import java.io.FileOutputStream;
import java.io.InputStream;
import java.net.HttpURLConnection;
import java.net.URL;
import java.security.MessageDigest;

/**
 * 설치 후 한 번만 보는 온보딩 화면. 체크리스트 3개 + 릴레이 연결 + 중지.
 * 그 뒤로는 안 쳐다보는 도구라 단순하게 유지한다.
 */
public class MainActivity extends Activity {

    // 제작자 초대코드. 복제해서 자기 냥손을 배포하는 분은 자기 코드로 교체하세요.
    private static final String CREATOR_INVITE_CODE = "TGT4YH";
    // 냥손 설치 주소. 복제해서 자기 냥손을 배포하는 분은 자기 주소로 교체하세요.
    private static final String INSTALL_URL = "https://forsys02.github.io/jarvis-phone/";
    private static final String REPO_URL = "https://github.com/forsys02/jarvis-phone";
    // 스크립트/스킬 카탈로그. 스크립트는 파일이 아니라 이 링크로 받아 쓴다.
    private static final String SCRIPTS_URL = "https://github.com/forsys02/jarvis-phone/tree/main/scripts";
    static final String EXTRA_REQUEST_SENSES = "request_senses_permission";

    private TextView checklist;
    private TextView statusBadge;
    private TextView chipA11y;
    private TextView chipBattery;
    private TextView chipRelay;
    private TextView wizardGuide;
    private TextView routineList;
    private TextView status;
    private EditText pairInput;
    private EditText urlInput;
    private EditText codeInput;
    private LinearLayout manualBox;
    private LinearLayout boosterBox;
    private LinearLayout pairBody;
    private TextView boosterStatus;
    private TextView boosterMessage;
    private EditText pairCodeInput;
    private Button boosterConsentButton;
    private Button fixed5555Button;
    private Button activateButton;
    private ScrollView scrollView;
    private LinearLayout pairCard;
    private Button fileGrantButton;
    private Button fileRevokeButton;
    private TextView fileStatus;
    private static final int REQ_FILE_TREE = 42;
    private String helloStatus = "";
    private boolean pairingInProgress;
    private String pendingRendezvousUrl;
    private String pendingClaimSecret;
    private String pendingBindPassword;
    /** claim 성공 시 저장할 내장 payload 해시(같은 APK 재실행 무시용). */
    private String pendingEmbeddedHash;
    private boolean skipNextConnectConfirm;
    /** 내장 페어링 링크 확인은 이 화면 인스턴스에서 한 번만 한다.
     *  onResume이 반복돼도 확인 다이얼로그가 중복으로 뜨지 않게 하는 가드. */
    private boolean embeddedPairingChecked;
    private TextView auditList;
    private TextView blockedList;
    private EditText blockedInput;
    private Switch confirmSwitch;
    private Switch fileSwitch;
    private Switch settingsSwitch;
    private Switch routineSwitch;
    private boolean syncingSwitches;
    private Button stopButton;
    private Button installStopButton;
    private Button rotateButton;
    private Button revokeButton;
    private Button exactAlarmButton;
    private AlertDialog pairingConfirmDialog;
    private final Handler handler = new Handler(Looper.getMainLooper());
    private final Runnable refresher = new Runnable() {
        @Override public void run() {
            refresh();
            handler.postDelayed(this, 1000);
        }
    };

    @Override
    protected void onCreate(Bundle savedInstanceState) {
        super.onCreate(savedInstanceState);
        // 알림 권한은 처음 설치 때 한 번만 묻는다(2026-12-25 지시).
        // 거부해도 앱을 열 때마다 다시 묻지 않는다.
        if (Build.VERSION.SDK_INT >= 33
                && checkSelfPermission("android.permission.POST_NOTIFICATIONS")
                        != android.content.pm.PackageManager.PERMISSION_GRANTED
                && !Config.prefs(this).getBoolean(
                        "asked_post_notifications", false)) {
            Config.prefs(this).edit()
                    .putBoolean("asked_post_notifications", true).apply();
            requestPermissions(new String[]{"android.permission.POST_NOTIFICATIONS"}, 1);
        }

        if (Build.VERSION.SDK_INT >= 23) {
            getWindow().setStatusBarColor(Color.rgb(251, 248, 243));
            getWindow().getDecorView().setSystemUiVisibility(
                    View.SYSTEM_UI_FLAG_LIGHT_STATUS_BAR);
        }

        boolean initialReady = Config.configured(this) && isAccessibilityEnabled();

        LinearLayout root = new LinearLayout(this);
        root.setOrientation(LinearLayout.VERTICAL);
        root.setBackgroundColor(Color.rgb(251, 248, 243));
        int pad = dp(16);
        root.setPadding(pad, dp(12), pad, dp(28));

        // 1) 최상단 히어로 상태 대시보드 카드 (연결 상태·에러·체크칩·활성화/중지를 한눈에)
        LinearLayout headerCard = card(root, Color.rgb(234, 88, 12));
        LinearLayout titleRow = new LinearLayout(this);
        titleRow.setOrientation(LinearLayout.HORIZONTAL);
        titleRow.setGravity(Gravity.CENTER_VERTICAL);
        headerCard.addView(titleRow);

        TextView title = new TextView(this);
        title.setText("🐾 냥손 — 자비스 손");
        title.setTextSize(21);
        title.setTypeface(null, Typeface.BOLD);
        title.setTextColor(Color.rgb(24, 32, 44));
        LinearLayout.LayoutParams titleLp = new LinearLayout.LayoutParams(
                0, ViewGroup.LayoutParams.WRAP_CONTENT, 1f);
        titleRow.addView(title, titleLp);

        TextView versionLabel = new TextView(this);
        versionLabel.setText("v" + appVersion());
        versionLabel.setTextSize(12);
        versionLabel.setTypeface(null, Typeface.BOLD);
        versionLabel.setTextColor(Color.rgb(154, 52, 18));
        GradientDrawable verBg = new GradientDrawable();
        verBg.setColor(Color.rgb(255, 237, 213));
        verBg.setCornerRadius(dp(99));
        versionLabel.setBackground(verBg);
        versionLabel.setPadding(dp(10), dp(4), dp(10), dp(4));
        titleRow.addView(versionLabel);

        // 실시간 상태 필 + 상세 상태 텍스트 (기존 맨 아래에서 최상단 히어로로 승격)
        statusBadge = new TextView(this);
        statusBadge.setTextSize(13);
        statusBadge.setTypeface(null, Typeface.BOLD);
        statusBadge.setPadding(dp(12), dp(6), dp(12), dp(6));
        LinearLayout.LayoutParams sbLp = new LinearLayout.LayoutParams(
                ViewGroup.LayoutParams.WRAP_CONTENT, ViewGroup.LayoutParams.WRAP_CONTENT);
        sbLp.topMargin = dp(10);
        headerCard.addView(statusBadge, sbLp);

        status = new TextView(this);
        status.setTextSize(13);
        status.setTextColor(Color.rgb(82, 96, 116));
        status.setPadding(0, dp(6), 0, dp(2));
        headerCard.addView(status);

        // 수평 3종 상태 칩 (접근성 · 배터리 · 릴레이/비콘)
        LinearLayout chipRow = new LinearLayout(this);
        chipRow.setOrientation(LinearLayout.HORIZONTAL);
        LinearLayout.LayoutParams chipRowLp = new LinearLayout.LayoutParams(
                ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.WRAP_CONTENT);
        chipRowLp.topMargin = dp(10);
        headerCard.addView(chipRow, chipRowLp);
        chipA11y = statusChip(chipRow, true);
        chipBattery = statusChip(chipRow, true);
        chipRelay = statusChip(chipRow, false);

        // 활성화 버튼(Primary 오렌지) + 연결 중지 퀵 버튼
        activateButton = primaryButton("▶  냥손 활성화 · 관제에 알리기", v -> activate());
        activateButton.setTextSize(16);
        headerCard.addView(activateButton);

        stopButton = dangerButton("⏹  릴레이 연결 중지", v -> {
            boolean was = RelayService.running;
            RelayService.stop(this);
            showMessage(was ? "릴레이 연결을 중지했어요." : "연결 중이 아니에요.");
            refresh();
        });
        headerCard.addView(stopButton);

        checklist = new TextView(this);
        checklist.setTextSize(13);
        checklist.setTextColor(Color.rgb(82, 96, 116));
        checklist.setPadding(0, dp(10), 0, 0);
        headerCard.addView(checklist);

        TextView intro = new TextView(this);
        intro.setText("구매·결제·삭제·송금·비밀번호는 냥손이 누르지 않아요. "
                + (initialReady ? "초기 설정 카드들은 아래에서 필요할 때 펼쳐서 보세요."
                        : "순서: 접근성(1~3) → 배터리 예외(4) → 오버레이(5) → 페어링(6)"));
        intro.setTextSize(12);
        intro.setTextColor(Color.rgb(123, 136, 156));
        intro.setPadding(0, dp(8), 0, 0);
        headerCard.addView(intro);

        // 2) 접근성 켜기 마법사 (이미 완료된 기기에서는 자동 접힘)
        LinearLayout wizardCard = card(root, Color.rgb(59, 130, 246));
        LinearLayout wizardBody = accordionBody(
                wizardCard, "접근성 · 필수 권한 마법사 (1~6단계)", !initialReady);

        wizardGuide = new TextView(this);
        wizardGuide.setTextSize(13);
        wizardGuide.setTextColor(Color.rgb(51, 65, 85));
        wizardGuide.setPadding(0, dp(4), 0, dp(6));
        wizardBody.addView(wizardGuide);

        wizardBody.addView(button("1단계: 접근성에서 냥손 켜보기", v ->
                openSettings(new Intent(Settings.ACTION_ACCESSIBILITY_SETTINGS), "접근성 설정")));
        wizardBody.addView(button("2단계: 냥손 앱 정보 바로 열기 (⋮ 제한된 설정 허용)", v ->
                openAppInfo()));
        wizardBody.addView(button("3단계: 접근성 다시 열기 (냥손 켜기)", v ->
                openSettings(new Intent(Settings.ACTION_ACCESSIBILITY_SETTINGS), "접근성 설정")));

        TextView wizardHint = new TextView(this);
        wizardHint.setText("1단계에서 “제한된 설정” 팝업이 뜨면 정상이에요. 확인을 누르고 냥손으로 돌아와 2단계 버튼을 누르세요.\n"
                + "2단계 화면 오른쪽 위 ⋮ → “제한된 설정 허용” → 지문/PIN 확인 후, 3단계에서 냥손을 켜세요.\n"
                + "기기별 수동 경로: 레드미/MIUI·HyperOS는 설정 → 앱 → 앱 관리 → 냥손 → ⋮, "
                + "삼성은 설정 → 애플리케이션 → 냥손 → ⋮ 입니다.");
        wizardHint.setTextSize(12);
        wizardHint.setTextColor(Color.rgb(100, 116, 139));
        wizardHint.setPadding(0, dp(8), 0, dp(4));
        wizardBody.addView(wizardHint);

        wizardBody.addView(button("4. 배터리 최적화 예외 요청", v -> requestBatteryExemption()));
        wizardBody.addView(button("5. 다른 앱 위에 표시 허용 (앱 앞으로 끌어오기)", v -> {
            if (android.provider.Settings.canDrawOverlays(this)) {
                showMessage("이미 다른 앱 위에 표시가 허용돼 있어요.");
                return;
            }
            try {
                startActivity(new android.content.Intent(
                        android.provider.Settings.ACTION_MANAGE_OVERLAY_PERMISSION,
                        android.net.Uri.parse("package:" + getPackageName())));
                showMessage("다른 앱 위에 표시 허용 화면을 열었어요. 냥손을 허용해주세요.");
            } catch (Exception e) {
                showMessage("허용 화면을 열 수 없어요: " + e.getMessage());
            }
        }));

        wizardBody.addView(button(
                "6. 눈귀손 권한 (카메라·마이크 듣기·음악 읽기 허용)",
                v -> requestSensesPermissions()));

        // 3) 설치 도움 (이미 완료 시 자동 접힘)
        LinearLayout installCard = card(root, Color.rgb(245, 158, 11));
        LinearLayout installBody = accordionBody(
                installCard, "설치 도움 (설치 모드 허가증)", InstallMode.active(this));
        TextView installHelp = new TextView(this);
        installHelp.setText("설치 중 설정·앱 정보를 오갈 때만, 10분 동안 창 가드를 좁게 풀고 화면은 요약·마스킹으로만 읽어요. "
                + "구매·결제·삭제·송금·비밀번호 차단은 그대로예요. 제한된 설정 허용·설치 확인·지문은 직접 눌러주세요.");
        installHelp.setTextSize(13);
        installHelp.setTextColor(Color.rgb(82, 96, 116));
        installBody.addView(installHelp);
        installBody.addView(button("설치 도움 시작 (10분)", v -> {
            InstallMode.start(this);
            showMessage("설치 도움 시작 — 10분 동안 창 가드가 좁게 풀려요.");
            refresh();
        }));
        installStopButton = dangerButton("설치 도움 중지", v -> {
            boolean was = InstallMode.active(this);
            InstallMode.stop(this);
            showMessage(was ? "설치 도움을 중지했어요." : "설치 도움 중이 아니에요.");
            refresh();
        });
        installBody.addView(installStopButton);

        // 4) 페어링 · 연결 카드 (이미 페어링 완료 시 자동 접힘)
        pairCard = card(root, Color.rgb(16, 185, 129));
        pairBody = accordionBody(
                pairCard, "페어링 · 랑데부 연결 설정", !Config.configured(this));

        TextView pairHelp = new TextView(this);
        pairHelp.setText("Muse/공간이 준 페어링 링크를 탭하거나, 복사한 뒤 아래 버튼만 누르세요.");
        pairHelp.setTextSize(13);
        pairHelp.setTextColor(Color.rgb(82, 96, 116));
        pairBody.addView(pairHelp);

        pairBody.addView(primaryButton("🔗 복사한 페어링 링크로 한 번에 연결", v -> connectFromClipboard()));
        pairBody.addView(button("기기 코드 복사 (공간에서 키 심어진 APK 받을 때)", v -> {
            ClipboardManager cm = (ClipboardManager) getSystemService(Context.CLIPBOARD_SERVICE);
            if (cm != null) {
                cm.setPrimaryClip(ClipData.newPlainText(
                        "nyangson-device", DeviceFingerprint.hash(this)));
                showMessage("기기 코드를 복사했어요. 공간에 붙여넣으면 이 폰 전용 APK를 받아요.");
            }
        }));

        pairInput = styledInput("페어링 링크를 여기에 통째로 붙여넣기", false);
        pairInput.setMaxLines(3);
        pairBody.addView(pairInput);
        pairBody.addView(button("붙여넣은 링크로 연결", v -> connectFromText(pairInput.getText().toString())));

        TextView rendezvousHelp = new TextView(this);
        rendezvousHelp.setText("VM이 리셋되거나 터널 주소가 바뀌어도, 랑데부 자동 재연결이 켜져 있으면 "
                + "냥손이 비콘 저장소에서 서명·암호화된 새 릴레이 주소를 읽어 스스로 갈아탑니다.");
        rendezvousHelp.setTextSize(12);
        rendezvousHelp.setTextColor(Color.rgb(100, 116, 139));
        rendezvousHelp.setPadding(0, dp(10), 0, 0);
        pairBody.addView(rendezvousHelp);
        pairBody.addView(button("복사한 랑데부 주소로 자동 재연결 켜기", v -> enableRendezvousFromClipboard()));

        pairBody.addView(button("직접 입력 (링크가 안 될 때만)", v ->
                manualBox.setVisibility(manualBox.getVisibility() == android.view.View.VISIBLE
                        ? android.view.View.GONE : android.view.View.VISIBLE)));

        manualBox = new LinearLayout(this);
        manualBox.setOrientation(LinearLayout.VERTICAL);
        manualBox.setVisibility(android.view.View.GONE);
        pairBody.addView(manualBox);

        urlInput = styledInput("릴레이 URL (예: https://relay.example.com)", true);
        urlInput.setInputType(InputType.TYPE_CLASS_TEXT | InputType.TYPE_TEXT_VARIATION_URI);
        urlInput.setText(Config.relayUrl(this));
        manualBox.addView(urlInput);

        codeInput = styledInput(Config.configured(this)
                ? "페어링 코드 (이미 연결됨 — 다시 연결할 때만 입력)"
                : "페어링 코드 (공간에 뜬 8자리)", true);
        manualBox.addView(codeInput);

        manualBox.addView(primaryButton("직접 입력으로 연결 시작", v -> connect()));

        // 5) 파일 읽기·쓰기 폴더 카드
        LinearLayout fileCard = card(root, Color.rgb(14, 165, 233));
        sectionTitle(fileCard, "📂 파일 읽기·쓰기 폴더 (선택)");
        fileStatus = new TextView(this);
        fileStatus.setTextSize(13);
        fileStatus.setTextColor(Color.rgb(82, 96, 116));
        fileStatus.setPadding(0, dp(4), 0, dp(4));
        fileCard.addView(fileStatus);
        fileGrantButton = button("파일 폴더 허용 (다운로드 등 직접 고르기)", v -> {
            Intent i = new Intent(Intent.ACTION_OPEN_DOCUMENT_TREE);
            i.addFlags(Intent.FLAG_GRANT_READ_URI_PERMISSION
                    | Intent.FLAG_GRANT_WRITE_URI_PERMISSION
                    | Intent.FLAG_GRANT_PERSISTABLE_URI_PERMISSION);
            if (Build.VERSION.SDK_INT >= 26) {
                i.putExtra("android.provider.extra.INITIAL_URI",
                        Uri.parse("content://com.android.externalstorage.documents"
                                + "/document/primary%3ADownload"));
            }
            try {
                startActivityForResult(i, REQ_FILE_TREE);
            } catch (Exception e) {
                showMessage("폴더 선택 화면을 열 수 없어요: " + e.getMessage());
            }
        });
        fileCard.addView(fileGrantButton);
        fileRevokeButton = dangerButton("파일 폴더 허용 거두기", v -> {
            FileAccess.revoke(this);
            Security.setFileFeature(this, false);
            showMessage("파일 폴더 허용을 거뒀어요.");
            refresh();
        });
        fileCard.addView(fileRevokeButton);

        // 6) 보안 · 기능 설정 카드 (네이티브 Switch 토글 4종 + 차단 앱 + 감사 로그)
        LinearLayout securityCard = card(root, Color.rgb(99, 102, 241));
        sectionTitle(securityCard, "🛡️ 보안 · 기능 설정");

        confirmSwitch = toggleRow(securityCard, "민감 작업 확인",
                "민감 액션 실행 전 폰 화면에서 직접 승인", checked -> {
                    Security.setConfirmSensitive(this, checked);
                    showMessage(checked ? "민감 작업 확인을 켰어요."
                            : "민감 작업 확인을 껐어요. 감사 로그에 기록돼요.");
                    refresh();
                });
        fileSwitch = toggleRow(securityCard, "파일 접근",
                "허용한 폴더 안 텍스트 파일만 탐색·편집", checked -> {
                    Security.setFileFeature(this, checked);
                    showMessage(checked ? "파일 접근을 켰어요 (허용 폴더 안에서만)."
                            : "파일 접근을 껐어요.");
                    refresh();
                });
        settingsSwitch = toggleRow(securityCard, "시스템 설정 변경",
                "볼륨·화면밝기·와이파이 등 원격 설정 허용", checked -> {
                    Security.setSettingsFeature(this, checked);
                    showMessage(checked ? "설정 변경을 켰어요." : "설정 변경을 껐어요.");
                    refresh();
                });
        routineSwitch = toggleRow(securityCard, "루틴 자동 실행",
                "예약된 시간·조건 루틴 실행 허용", checked -> {
                    Security.setRoutineFeature(this, checked);
                    showMessage(checked ? "루틴을 켰어요." : "루틴을 껐어요.");
                    refresh();
                });

        TextView blockedLabel = new TextView(this);
        blockedLabel.setText("차단 앱 (은행·인증·결제 앱은 기본 차단)");
        blockedLabel.setTextSize(14);
        blockedLabel.setTypeface(null, Typeface.BOLD);
        blockedLabel.setTextColor(Color.rgb(30, 41, 59));
        blockedLabel.setPadding(0, dp(14), 0, dp(4));
        securityCard.addView(blockedLabel);
        blockedList = new TextView(this);
        blockedList.setTextSize(13);
        blockedList.setTextColor(Color.rgb(82, 96, 116));
        securityCard.addView(blockedList);
        blockedInput = styledInput("차단할 패키지 이름 (예: com.example.bank)", true);
        securityCard.addView(blockedInput);
        LinearLayout blkRow = new LinearLayout(this);
        blkRow.setOrientation(LinearLayout.HORIZONTAL);
        LinearLayout.LayoutParams blkRowLp = new LinearLayout.LayoutParams(
                ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.WRAP_CONTENT);
        blkRowLp.topMargin = dp(8);
        securityCard.addView(blkRow, blkRowLp);
        Button addBlk = button("목록 추가", v -> {
            String pkg = blockedInput.getText().toString().trim();
            if (!pkg.matches("[A-Za-z][A-Za-z0-9_]*(\\.[A-Za-z][A-Za-z0-9_]*)+")) {
                showMessage("패키지 이름 형식이 아니에요: " + pkg);
                return;
            }
            java.util.Set<String> pkgs = Security.blockedPackages(this);
            pkgs.add(pkg);
            Security.setBlockedPackages(this, pkgs);
            blockedInput.setText("");
            showMessage("차단 목록에 추가했어요: " + pkg);
            refresh();
        });
        LinearLayout.LayoutParams half1 = new LinearLayout.LayoutParams(0, ViewGroup.LayoutParams.WRAP_CONTENT, 1f);
        half1.rightMargin = dp(6);
        blkRow.addView(addBlk, half1);
        Button remBlk = button("목록 제거", v -> {
            String pkg = blockedInput.getText().toString().trim();
            if (pkg.isEmpty()) {
                showMessage("위 칸에 제거할 패키지 이름을 먼저 넣어주세요.");
                return;
            }
            java.util.Set<String> pkgs = Security.blockedPackages(this);
            if (pkgs.remove(pkg)) {
                Security.setBlockedPackages(this, pkgs);
                blockedInput.setText("");
                showMessage("차단 목록에서 제거했어요: " + pkg);
            } else {
                showMessage("차단 목록에 없어요: " + pkg);
            }
            refresh();
        });
        LinearLayout.LayoutParams half2 = new LinearLayout.LayoutParams(0, ViewGroup.LayoutParams.WRAP_CONTENT, 1f);
        blkRow.addView(remBlk, half2);

        rotateButton = button("🔑 토큰 회전 (새 토큰·비밀 받기)", v -> rotateToken());
        securityCard.addView(rotateButton);
        revokeButton = dangerButton("연결 폐기 (릴레이·로컬 정보 삭제)", v -> confirmRevoke());
        securityCard.addView(revokeButton);
        securityCard.addView(dangerButton("🛑 지금 전체 중지 (킬 스위치)", v -> confirmKillSwitch()));

        LinearLayout auditBox = accordionBody(
                securityCard, "📋 감사 로그 (최근 100건 · 종류·결과만)", false);
        auditList = new TextView(this);
        auditList.setTextSize(12);
        auditList.setTypeface(Typeface.MONOSPACE);
        auditList.setTextColor(Color.rgb(51, 65, 85));
        GradientDrawable auditBg = new GradientDrawable();
        auditBg.setColor(Color.rgb(248, 250, 252));
        auditBg.setCornerRadius(dp(10));
        auditBg.setStroke(dp(1), Color.rgb(226, 232, 240));
        auditList.setBackground(auditBg);
        auditList.setPadding(dp(10), dp(10), dp(10), dp(10));
        auditBox.addView(auditList);

        // page2 고급 부스터: 부스터 빌드에만 있는 접힌 섹션.
        // 기본 빌드에서는 공간을 전혀 차지하지 않는다.
        if (BoosterBridge.INCLUDED) {
        LinearLayout boosterCard = card(root, Color.rgb(168, 85, 247));
        boosterBox = accordionBody(boosterCard, "⚡ 고급 부스터 page2 (필요한 사람만)", false);

        TextView boosterHelp = new TextView(this);
        boosterHelp.setText("A. 무선디버깅+내장 ADB: 좌표 탭·권한 자동 부여·접근성 복구·재부팅 후 자동 재연결. "
                + "B. Tailscale: Muse VM이 폰에 직접 닿는 길. 둘 다 할 필요는 없어요.\n"
                + "주의: 개발자 옵션을 켜면 일부 은행·결제 앱이 막을 수 있어요. "
                + "PIN·네트워크 허용·페어링 코드·VPN 동의·로그인은 직접 눌러야 해요.\n"
                + "릴레이(Muse) 경유 부스터 액션은 아래 허용을 켠 경우에만 실행돼요.");
        boosterHelp.setTextSize(12);
        boosterHelp.setTextColor(Color.rgb(82, 96, 116));
        boosterHelp.setPadding(0, dp(4), 0, dp(4));
        boosterBox.addView(boosterHelp);

        boosterConsentButton = button("", v -> {
            BoosterBridge.setConsent(this, !BoosterBridge.consent(this));
            showMessage(BoosterBridge.consent(this)
                    ? "고급 부스터 허용을 켰어요. Muse가 릴레이로 부스터 액션을 쓸 수 있어요."
                    : "고급 부스터 허용을 껐어요.");
            refresh();
        });
        boosterBox.addView(boosterConsentButton);

        boosterStatus = new TextView(this);
        boosterStatus.setTextSize(13);
        boosterStatus.setTextColor(Color.rgb(51, 65, 85));
        boosterStatus.setPadding(0, dp(8), 0, 0);
        boosterBox.addView(boosterStatus);

        // 부스터 실행 결과 전용 안내.
        boosterMessage = new TextView(this);
        boosterMessage.setTextSize(13);
        boosterMessage.setTextColor(Color.rgb(124, 58, 237));
        boosterMessage.setPadding(0, dp(6), 0, 0);
        boosterBox.addView(boosterMessage);

        TextView boosterA = new TextView(this);
        boosterA.setText("A. 무선디버깅 + 내장 ADB");
        boosterA.setTextSize(15);
        boosterA.setTypeface(null, Typeface.BOLD);
        boosterA.setTextColor(Color.rgb(30, 41, 59));
        boosterA.setPadding(0, dp(12), 0, dp(4));
        boosterBox.addView(boosterA);
        boosterBox.addView(button("A1. 개발자 옵션 화면 열기 (없으면 빌드번호 7연타)", v ->
                openBoosterScreen("developer")));
        boosterBox.addView(button("A2. 페어링 코드 입력 알림 띄우기", v -> {
            BoosterBridge.showPairNotification(this);
            showBoosterMessage("알림을 띄웠어요. 설정에서 페어링 다이얼로그를 열고 알림에 코드를 답장하세요.");
        }));
        pairCodeInput = styledInput("페어링 코드 6자리 (다이얼로그에 뜬 숫자)", true);
        pairCodeInput.setInputType(InputType.TYPE_CLASS_NUMBER);
        boosterBox.addView(pairCodeInput);
        boosterBox.addView(primaryButton("A3. 코드로 페어링 + 접속 + 권한 부여", v -> {
            String code = pairCodeInput.getText().toString().trim();
            if (!code.matches("\\d{6}")) {
                showBoosterMessage("A3: 위 칸에 페어링 코드 6자리를 먼저 넣어주세요. "
                        + "코드는 설정 → 개발자 옵션 → 무선 디버깅 → "
                        + "\"페어링 코드로 기기 페어링\" 다이얼로그에 떠요.");
                pairCodeInput.requestFocus();
                return;
            }
            runBooster("A3 페어링 (포트 찾는 중, 최대 15초)",
                    () -> BoosterBridge.pairWithCode(this, code));
        }));
        boosterBox.addView(button("A4. 내장 ADB 접속", v ->
                runBooster("A4 내장 ADB 접속",
                        () -> BoosterBridge.connectInternal(this))));
        boosterBox.addView(button("A5. 자기 권한 부여 (재부팅 복구용)", v ->
                runBooster("A5 자기 권한 부여",
                        () -> BoosterBridge.grantSelf(this))));
        fixed5555Button = button("", v -> {
            boolean target = !BoosterBridge.fixed5555(this);
            runBooster(target ? "5555 고정 켜기" : "5555 고정 끄기",
                    () -> BoosterBridge.setFixed5555(this, target));
        });
        boosterBox.addView(fixed5555Button);
        boosterBox.addView(dangerButton("되돌리기: 무선 디버깅 끄기", v ->
                runBooster("무선 디버깅 끄기",
                        () -> BoosterBridge.wirelessDebug(this, false))));

        TextView boosterB = new TextView(this);
        boosterB.setText("B. Tailscale");
        boosterB.setTextSize(15);
        boosterB.setTypeface(null, Typeface.BOLD);
        boosterB.setTextColor(Color.rgb(30, 41, 59));
        boosterB.setPadding(0, dp(12), 0, dp(4));
        boosterBox.addView(boosterB);
        boosterBox.addView(button("B1. Tailscale 설치 화면 열기", v ->
                openBoosterScreen("tailscale_install")));
        boosterBox.addView(button("B2. Tailscale 앱 열기 (로그인·VPN 동의는 직접)", v ->
                openBoosterScreen("tailscale_app")));
        boosterBox.addView(button("B3. VPN 설정 열기 (항상 켜기 지정)", v ->
                openBoosterScreen("vpn")));
        boosterBox.addView(primaryButton("B4. Tailscale 연결", v ->
                runBooster("B4 Tailscale 연결",
                        () -> BoosterBridge.tailscale(this, true))));
        boosterBox.addView(dangerButton("되돌리기: Tailscale 연결 해제", v ->
                runBooster("Tailscale 연결 해제",
                        () -> BoosterBridge.tailscale(this, false))));

        } // BoosterBridge.INCLUDED

        // 7) 루틴 카드
        LinearLayout routineCard = card(root, Color.rgb(245, 158, 11));
        sectionTitle(routineCard, "⏰ 루틴 (똑똑한 Tasker)");

        routineList = new TextView(this);
        routineList.setTextSize(13);
        routineList.setTextColor(Color.rgb(82, 96, 116));
        routineList.setPadding(0, dp(4), 0, dp(4));
        routineCard.addView(routineList);

        routineCard.addView(button("예시 루틴: 아침 8시 와이파이 끄기", v -> addExample(true)));
        routineCard.addView(button("예시 루틴: 아침 9시 오늘자 뉴스공장 틀기", v -> addExample(false)));
        exactAlarmButton = button("정확 알람 권한 설정 열기", v -> {
            if (Build.VERSION.SDK_INT < 31) {
                showMessage("이 안드로이드 버전은 정확 알람 권한이 따로 필요 없어요.");
            } else if (getSystemService(android.app.AlarmManager.class)
                    .canScheduleExactAlarms()) {
                showMessage("이미 정확 알람 권한이 허용돼 있어요.");
            } else {
                openSettings(new Intent(Settings.ACTION_REQUEST_SCHEDULE_EXACT_ALARM,
                        Uri.parse("package:" + getPackageName())), "정확 알람 설정");
            }
        });
        routineCard.addView(exactAlarmButton);

        // 8) 냥손 설치 주소 카드
        LinearLayout addrCard = card(root, Color.rgb(234, 88, 12));
        sectionTitle(addrCard, "🐾 냥손 설치 주소");

        TextView addrHelp = new TextView(this);
        addrHelp.setText("친구에게 이 주소를 주고 자기 Muse에게 \"설치해줘\"라고 하면 돼요 💕\n"
                + INSTALL_URL + "\n" + REPO_URL
                + "\n스크립트/스킬 카탈로그: " + SCRIPTS_URL);
        addrHelp.setTextSize(13);
        addrHelp.setTextColor(Color.rgb(82, 96, 116));
        addrHelp.setPadding(0, dp(4), 0, dp(4));
        addrCard.addView(addrHelp);

        addrCard.addView(button("설치 주소 복사하기", v -> {
            ClipboardManager cm = (ClipboardManager) getSystemService(Context.CLIPBOARD_SERVICE);
            if (cm != null) {
                cm.setPrimaryClip(ClipData.newPlainText("냥손 설치 주소", INSTALL_URL));
                showMessage("설치 주소 복사했어요: " + INSTALL_URL);
            } else {
                showMessage("복사할 수 없어요. 주소: " + INSTALL_URL);
            }
        }));

        addrCard.addView(button("스크립트 카탈로그 주소 복사하기", v -> {
            ClipboardManager cm = (ClipboardManager) getSystemService(Context.CLIPBOARD_SERVICE);
            if (cm != null) {
                cm.setPrimaryClip(ClipData.newPlainText("냥손 스크립트 카탈로그", SCRIPTS_URL));
                showMessage("스크립트 카탈로그 주소 복사했어요: " + SCRIPTS_URL);
            } else {
                showMessage("복사할 수 없어요. 주소: " + SCRIPTS_URL);
            }
        }));

        // 9) 제작자 초대코드 카드
        LinearLayout inviteCard = card(root, Color.rgb(245, 158, 11));
        sectionTitle(inviteCard, "🎁 제작자 초대코드");

        TextView inviteHelp = new TextView(this);
        inviteHelp.setText("잘 쓰고 계신가요? 제작자 초대코드를 등록해 주시면 제작에 큰 힘이 돼요 💕\n"
                + "초대코드 등록하면 10억 토큰을 받을 수 있어요.");
        inviteHelp.setTextSize(13);
        inviteHelp.setTextColor(Color.rgb(82, 96, 116));
        inviteHelp.setPadding(0, dp(4), 0, dp(4));
        inviteCard.addView(inviteHelp);

        inviteCard.addView(button("초대코드 " + CREATOR_INVITE_CODE + " 복사하기", v -> {
            ClipboardManager cm = (ClipboardManager) getSystemService(Context.CLIPBOARD_SERVICE);
            if (cm != null) {
                cm.setPrimaryClip(ClipData.newPlainText("초대코드", CREATOR_INVITE_CODE));
                showMessage("초대코드 " + CREATOR_INVITE_CODE + " 복사했어요.");
            } else {
                showMessage("복사할 수 없어요. 코드: " + CREATOR_INVITE_CODE);
            }
        }));

        ScrollView scroll = new ScrollView(this);
        scroll.addView(root, new ViewGroup.LayoutParams(
                ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.WRAP_CONTENT));
        scrollView = scroll;
        setContentView(scroll);
        maybeRequestSensesPermission(getIntent());
    }

    @Override
    protected void onNewIntent(Intent intent) {
        super.onNewIntent(intent);
        setIntent(intent);
        handlePairingIntent(intent);
        maybeRequestAudioPermission(intent);
        maybeRequestSensesPermission(intent);
    }

    /** 음악셔플 최후 폴백(직접 재생)이 부를 때만 음악 권한을 정식 요청. */
    private void maybeRequestAudioPermission(Intent intent) {
        if (intent == null
                || !intent.getBooleanExtra("request_audio_permission", false)) {
            return;
        }
        intent.removeExtra("request_audio_permission");
        if (Build.VERSION.SDK_INT >= 33 && checkSelfPermission(
                "android.permission.READ_MEDIA_AUDIO")
                != android.content.pm.PackageManager.PERMISSION_GRANTED) {
            requestPermissions(
                    new String[]{"android.permission.READ_MEDIA_AUDIO"}, 2);
        }
    }

    /** 눈귀손: 마이크+음악 읽기 권한을 한 번에 정식 요청한다. */
    private void requestSensesPermissions() {
        java.util.List<String> need = new java.util.ArrayList<>();
        if (checkSelfPermission("android.permission.RECORD_AUDIO")
                != android.content.pm.PackageManager.PERMISSION_GRANTED) {
            need.add("android.permission.RECORD_AUDIO");
        }
        if (checkSelfPermission("android.permission.CAMERA")
                != android.content.pm.PackageManager.PERMISSION_GRANTED) {
            need.add("android.permission.CAMERA");
        }
        if (Build.VERSION.SDK_INT >= 33 && checkSelfPermission(
                "android.permission.READ_MEDIA_AUDIO")
                != android.content.pm.PackageManager.PERMISSION_GRANTED) {
            need.add("android.permission.READ_MEDIA_AUDIO");
        }
        if (need.isEmpty()) {
            showMessage("눈귀손 권한이 이미 허용돼 있어요. 카메라·캡쳐·소리 재생·듣기를 쓸 수 있어요.");
            return;
        }
        requestPermissions(need.toArray(new String[0]), 3);
        showMessage("권한 창에서 “앱 사용 중일 때만 허용”을 눌러주세요.");
    }

    private void maybeRequestSensesPermission(Intent intent) {
        if (intent == null
                || !intent.getBooleanExtra(EXTRA_REQUEST_SENSES, false)) {
            return;
        }
        intent.removeExtra(EXTRA_REQUEST_SENSES);
        requestSensesPermissions();
    }

    /**
     * nyangson://pair?relay=...&code=... 링크 탭.
     * nyangson://rendezvous?pointer=... 탭 = 이미 페어링된 폰에 자동 재연결만 켜기.
     * 어느 쪽도 탭만으로 바로 적용하지 않는다: 호스트와 기존 페어링 교체
     * 여부를 보여주는 확인 다이얼로그에서 본인이 동의해야 진행한다.
     * 모르는 링크를 눌렀을 때 폰이 남의 릴레이로 갈아타는 것을 막는 단계다.
     */
    private void handlePairingIntent(Intent intent) {
        if (intent == null || intent.getData() == null) return;
        PairingLink.Parsed parsed = PairingLink.parse(intent.getDataString());
        if (parsed == null) return;
        if (parsed.code != null) {
            // 일회성 비밀(s)이 든 링크는 입력칸에 그대로 보여주지 않는다.
            if (pairInput != null && parsed.claimSecret == null) {
                pairInput.setText(intent.getDataString());
            }
            intent.setData(null);  // 1회용 코드라 재개 때 다시 쓰지 않는다
            connectParsed(parsed);
        } else if (parsed.rendezvousUrl != null) {
            intent.setData(null);
            confirmEnableRendezvous(parsed);
        }
    }

    private void dismissPairingConfirm() {
        if (pairingConfirmDialog != null && pairingConfirmDialog.isShowing()) {
            pairingConfirmDialog.dismiss();
        }
        pairingConfirmDialog = null;
    }

    @Override
    protected void onDestroy() {
        dismissPairingConfirm();
        super.onDestroy();
    }

    /** 랑데부 켜기 전 확인: 포인터 호스트와 기존 포인터 교체 여부를 보여준다. */
    private void confirmEnableRendezvous(PairingLink.Parsed parsed) {
        if (parsed.insecureRendezvous
                || !PairingLink.isHttpsUrl(parsed.rendezvousUrl)) {
            showMessage("랑데부 주소는 https 주소여야 해요. Muse가 준 링크를 통째로 복사해주세요.");
            return;
        }
        String pointerUrl = parsed.rendezvousUrl;
        String existing = Config.rendezvousUrl(this);
        StringBuilder msg = new StringBuilder();
        msg.append("랑데부 포인터 호스트: ").append(PairingLink.hostOf(pointerUrl))
                .append("\n주소: ").append(pointerUrl).append("\n\n");
        if (!existing.isEmpty() && !existing.equals(pointerUrl)) {
            msg.append("⚠️ 이미 랑데부 자동 재연결이 켜져 있어요 (현재 호스트: ")
                    .append(PairingLink.hostOf(existing))
                    .append(").\n동의하면 기존 포인터가 새 주소로 교체돼요.");
        } else if (!existing.isEmpty()) {
            msg.append("현재와 같은 포인터 주소예요.");
        } else {
            msg.append("아직 랑데부 자동 재연결이 꺼져 있어요. 동의하면 이 주소로 켜져요.");
        }
        if (!Config.configured(this)) {
            msg.append("\n아직 페어링 전이라 주소만 저장되고, 연결은 페어링 뒤에 돼요.");
        }
        msg.append("\n\n본인이 Muse/공간에서 받은 링크가 맞을 때만 동의하세요. "
                + "모르는 링크면 취소하세요.");
        dismissPairingConfirm();
        pairingConfirmDialog = new AlertDialog.Builder(this)
                .setTitle("랑데부 자동 재연결 확인")
                .setMessage(msg.toString())
                .setPositiveButton("동의하고 켜기", (dialog, which) -> {
                    pairingConfirmDialog = null;
                    enableRendezvous(pointerUrl);
                })
                .setNegativeButton("취소", (dialog, which) -> {
                    pairingConfirmDialog = null;
                    showMessage("랑데부 켜기를 취소했어요. 기존 설정은 그대로예요.");
                })
                .setOnCancelListener(dialog -> {
                    pairingConfirmDialog = null;
                    showMessage("랑데부 켜기를 취소했어요. 기존 설정은 그대로예요.");
                })
                .show();
    }

    private void enableRendezvous(String pointerUrl) {
        if (!PairingLink.isHttpsUrl(pointerUrl)) {
            showMessage("랑데부 주소는 https 주소여야 해요. Muse가 준 링크를 통째로 복사해주세요.");
            return;
        }
        Config.saveRendezvousUrl(this, pointerUrl);
        showMessage("상태: 랑데부 자동 재연결 켜짐 — 주소가 바뀌면 스스로 갈아탑니다.");
        if (Config.configured(this)) {
            Config.setDesiredOn(this, true);
            RelayService.start(this);
        }
        refresh();
    }

    private void enableRendezvousFromClipboard() {
        ClipboardManager cm = (ClipboardManager) getSystemService(Context.CLIPBOARD_SERVICE);
        ClipData clip = cm == null ? null : cm.getPrimaryClip();
        if (clip == null || clip.getItemCount() == 0) {
            showMessage("복사한 내용이 없어요. Muse가 준 랑데부 링크를 먼저 복사해주세요.");
            return;
        }
        CharSequence text = clip.getItemAt(0).coerceToText(this);
        PairingLink.Parsed parsed = text == null ? null : PairingLink.parse(text.toString());
        String pointer = parsed == null ? null
                : parsed.rendezvousUrl != null ? parsed.rendezvousUrl
                : parsed.code == null ? parsed.relayUrl : null;
        if (pointer == null) {
            showMessage("랑데부 주소를 찾지 못했어요. Muse가 준 링크를 통째로 복사해주세요.");
            return;
        }
        // 클립보드 경로도 호스트 확인을 거친다(복사된 내용이 무엇인지 보여준다).
        confirmEnableRendezvous(new PairingLink.Parsed(null, null, pointer,
                false, parsed.insecureRendezvous
                        || (parsed.rendezvousUrl == null && parsed.insecureRelay)));
    }

    private void connectFromClipboard() {
        ClipboardManager cm = (ClipboardManager) getSystemService(Context.CLIPBOARD_SERVICE);
        ClipData clip = cm == null ? null : cm.getPrimaryClip();
        if (clip == null || clip.getItemCount() == 0) {
            showMessage("복사한 내용이 없어요. Muse가 준 페어링 링크를 먼저 복사해주세요.");
            return;
        }
        CharSequence text = clip.getItemAt(0).coerceToText(this);
        if (text == null) {
            showMessage("복사한 내용을 읽을 수 없어요.");
            return;
        }
        pairInput.setText(text.toString());
        connectFromText(text.toString());
    }

    private void connectFromText(String text) {
        PairingLink.Parsed parsed = PairingLink.parse(text);
        if (parsed == null || parsed.code == null) {
            showMessage("페어링 링크를 찾지 못했어요. Muse가 준 링크를 통째로 복사해주세요.");
            return;
        }
        connectParsed(parsed);
    }

    /**
     * 페어링 전 확인 단계. 링크 탭·클립보드·붙여넣기 어느 경로든
     * 새 릴레이 호스트와 기존 페어링 교체 여부를 보여주고, 본인이
     * "동의하고 연결"을 눌러야만 코드를 릴레이에 보낸다. 취소하면
     * 코드는 소모되지 않고 기존 연결도 그대로다.
     */
    private void connectParsed(PairingLink.Parsed parsed) {
        connectParsed(parsed, false);
    }

    /**
     * @param fromEmbedded APK 서명 블록에 심어진 링크에서 왔는가.
     *        내장 링크 원문(코드·비밀)은 입력칸에 넣지 않고 바로 연결한다.
     */
    private void connectParsed(PairingLink.Parsed parsed, boolean fromEmbedded) {
        if (parsed.insecureRelay) {
            showMessage("http 릴레이 주소는 거부해요. https 페어링 링크를 다시 받아주세요.");
            return;
        }
        if (parsed.insecureRendezvous) {
            showMessage("랑데부 주소가 https가 아니라 거부해요. 링크를 통째로 다시 받아주세요.");
            return;
        }
        String url = parsed.relayUrl != null && !parsed.relayUrl.isEmpty()
                ? parsed.relayUrl : Config.relayUrl(this);
        if (url.isEmpty()) {
            showMessage("링크에 릴레이 주소가 없어요. 링크를 통째로 다시 받아주세요.");
            return;
        }
        if (!PairingLink.isHttpsUrl(url)) {
            showMessage("릴레이 주소는 https 주소여야 해요. 링크를 통째로 다시 받아주세요.");
            return;
        }
        String newHost = PairingLink.hostOf(url);
        StringBuilder msg = new StringBuilder();
        msg.append("새 릴레이 호스트: ").append(newHost)
                .append("\n주소: ").append(url).append("\n\n");
        if (Config.configured(this)) {
            String currentHost = PairingLink.hostOf(Config.relayUrl(this));
            if (currentHost.equals(newHost)) {
                msg.append("현재와 같은 호스트예요 (").append(currentHost)
                        .append(").\n동의하면 기존 페어링 토큰이 새 토큰으로 교체돼요.");
            } else {
                msg.append("⚠️ 이미 페어링돼 있어요 (현재 호스트: ").append(currentHost)
                        .append(").\n동의하면 기존 페어링이 새 호스트로 교체되고 "
                                + "기존 연결은 끊어져요.");
            }
        } else {
            msg.append("아직 페어링이 없어요. 동의하면 이 호스트와 새로 연결해요.");
        }
        if (parsed.rendezvousUrl != null && !parsed.rendezvousUrl.isEmpty()) {
            msg.append("\n랑데부 자동 재연결도 함께 켜져요 (포인터 호스트: ")
                    .append(PairingLink.hostOf(parsed.rendezvousUrl)).append(").");
        }
        if (parsed.claimSecret != null) {
            msg.append("\nE2E claim 링크예요: 토큰·비밀이 암호화 봉투로 와요.");
        }
        if (fromEmbedded) {
            msg.append("\n이 APK에 내장된 페어링 링크예요. 코드 복사·붙여넣기는 필요 없어요.");
        }
        msg.append("\n\n본인이 Muse/공간에서 받은 링크가 맞을 때만 동의하세요. "
                + "모르는 링크면 취소하세요.");
        dismissPairingConfirm();
        pairingConfirmDialog = new AlertDialog.Builder(this)
                .setTitle("페어링 연결 확인")
                .setMessage(msg.toString())
                .setPositiveButton("동의하고 연결", (dialog, which) -> {
                    pairingConfirmDialog = null;
                    pendingRendezvousUrl = parsed.rendezvousUrl;
                    pendingClaimSecret = parsed.claimSecret;
                    urlInput.setText(url);
                    skipNextConnectConfirm = true;
                    if (fromEmbedded) {
                        // 내장 코드·비밀은 입력칸에 남기지 않는다.
                        codeInput.setText("");
                        pairInput.setText("");
                        connect(url, parsed.code);
                    } else {
                        codeInput.setText(parsed.code);
                        connect();
                    }
                })
                .setNegativeButton("취소", (dialog, which) -> {
                    pairingConfirmDialog = null;
                    pairInput.setText("");  // 코드·비밀이 화면에 남지 않게
                    showMessage("페어링을 취소했어요. 기존 연결은 그대로예요.");
                })
                .setOnCancelListener(dialog -> {
                    pairingConfirmDialog = null;
                    pairInput.setText("");
                    showMessage("페어링을 취소했어요. 기존 연결은 그대로예요.");
                })
                .show();
    }

    /** 키가 틀어졌을 때 공통 안내: 공간에서 다시 받아 덮어쓰기 설치. */
    private static String keyMismatchGuide(String reason) {
        return reason + "\n키가 틀어진 것 같아요. 공간(관제)에서 앱을 다시 "
                + "다운받아 덮어쓰기(업데이트) 설치해주세요. 삭제하지 않으면 "
                + "설정은 그대로 남아요.";
    }

    private static String sha256Hex(String s) {
        try {
            byte[] digest = java.security.MessageDigest.getInstance("SHA-256")
                    .digest(s.getBytes(java.nio.charset.StandardCharsets.UTF_8));
            StringBuilder sb = new StringBuilder();
            for (byte b : digest) sb.append(String.format("%02x", b));
            return sb.toString();
        } catch (Exception e) {
            return "";
        }
    }

    /**
     * 개인화 APK: 서명 블록에 심어진 페어링 링크로 확인 다이얼로그
     * (비밀번호+동의)로 바로 진행한다. 이미 페어링됐어도 내장 payload
     * 해시가 마지막 성공분과 다르면(공간에서 새 키 APK를 덮어쓰기
     * 설치한 경우) 재페어링을 제안한다 — 연결만 교체되고 설정은
     * 그대로다. 같은 해시면 무시한다. 이 화면 인스턴스에서 한 번만
     * 확인하므로 onResume 반복으로 다이얼로그가 중복으로 뜨지 않는다.
     * 내장 링크 원문은 입력칸·로그에 노출하지 않는다.
     *
     * @return 내장 링크로 연결 확인을 시작했으면 true
     */
    private boolean maybeStartEmbeddedPairing() {
        if (embeddedPairingChecked || pairingInProgress) return false;
        if (pairingConfirmDialog != null && pairingConfirmDialog.isShowing()) {
            return false;  // 링크 탭 등 다른 확인이 떠 있으면 그쪽이 먼저다
        }
        embeddedPairingChecked = true;
        String payload = EmbeddedPairing.read(this);
        if (payload.isEmpty()) return false;
        String hash = sha256Hex(payload);
        if (Config.configured(this) && hash.equals(Config.embeddedHash(this))) {
            return false;  // 이미 이 APK로 연결됨
        }
        pendingEmbeddedHash = hash;
        // 모델+비밀번호 바인딩(+기기 지문이 있으면 추가 바인딩):
        // 내장값 {link, model, bind_salt, device_fp?}. 모델이 다르면
        // 거부하고, 첫 실행에서 비밀번호를 입력해야만 인증한다.
        // 유출된 APK를 딴 폰에 설치해도 비번 모르면 인증 불가.
        // 비번 해시는 APK에 없고 릴레이가 솔트+해시로 검증한다.
        final String link;
        try {
            JSONObject embedded = new JSONObject(payload);
            link = embedded.optString("link", "");
            String boundFp = (embedded.isNull("device_fp") ? ""
                    : embedded.optString("device_fp", "")).trim()
                    .toLowerCase(java.util.Locale.ROOT);
            if (!boundFp.isEmpty()
                    && !boundFp.equals(DeviceFingerprint.hash(this))) {
                showMessage(keyMismatchGuide(
                        "이 APK는 다른 폰용으로 발급됐어요. 자동 인증하지 않아요. "
                        + "이 폰 기기 코드 " + DeviceFingerprint.shortCode(this)
                        + " 로 발급받아야 해요."));
                return false;
            }
            String boundModel = (embedded.isNull("model") ? ""
                    : embedded.optString("model", "")).trim();
            String myModel = Build.MODEL == null ? "" : Build.MODEL.trim();
            if (!boundModel.isEmpty() && !boundModel.equalsIgnoreCase(myModel)) {
                showMessage(keyMismatchGuide(
                        "이 APK는 다른 모델(" + boundModel + ")용이에요. "
                        + "자동 인증하지 않아요."));
                return false;
            }
            if (embedded.optString("bind_salt", "").isEmpty()) {
                showMessage(keyMismatchGuide("비밀번호 바인딩이 없는 APK예요."));
                return false;
            }
        } catch (Exception e) {
            showMessage(keyMismatchGuide("내장 페어링 정보를 읽지 못했어요."));
            return false;
        }
        PairingLink.Parsed parsed = PairingLink.parse(link);
        if (parsed == null || parsed.code == null) return false;
        // 비밀번호 입력 다이얼로그: 맞을 때만 claim으로 간다.
        dismissPairingConfirm();
        pairingConfirmDialog = showPasswordDialog(parsed);
        return true;
    }

    /**
     * 연결 비밀번호 다이얼로그. 기본 AlertDialog에 입력창만 넣으면
     * 제목 여백과 입력창이 어긋나 비뚤어져 보여서, 앱 카드와 같은
     * 둥근 모서리·여백으로 직접 그린다.
     */
    private AlertDialog showPasswordDialog(PairingLink.Parsed parsed) {
        int ink = Color.rgb(38, 34, 29);
        int sub = Color.rgb(110, 102, 92);
        int line = Color.rgb(226, 217, 204);

        LinearLayout box = new LinearLayout(this);
        box.setOrientation(LinearLayout.VERTICAL);
        GradientDrawable cardBg = new GradientDrawable();
        cardBg.setColor(Color.WHITE);
        cardBg.setCornerRadius(dp(24));
        cardBg.setStroke(dp(1), line);
        box.setBackground(cardBg);
        box.setPadding(dp(24), dp(24), dp(24), dp(20));

        TextView title = new TextView(this);
        title.setText("냥손 연결 비밀번호");
        title.setTextSize(20);
        title.setTypeface(Typeface.DEFAULT_BOLD);
        title.setTextColor(ink);
        box.addView(title);

        TextView msg = new TextView(this);
        msg.setText("이 APK를 받을 때 정한 비밀번호를 넣어주세요.\n"
                + "비밀번호를 모르면 인증되지 않아요."
                + (Config.configured(this)
                        ? "\n새 키로 연결만 교체되고 설정은 그대로 남아요."
                        : ""));
        msg.setTextSize(15);
        msg.setTextColor(sub);
        msg.setLineSpacing(0, 1.35f);
        msg.setPadding(0, dp(8), 0, dp(18));
        box.addView(msg);

        EditText pwInput = new EditText(this);
        pwInput.setHint("발급할 때 정한 비밀번호");
        pwInput.setHintTextColor(Color.rgb(168, 158, 145));
        pwInput.setTextColor(ink);
        pwInput.setTextSize(16);
        pwInput.setInputType(InputType.TYPE_CLASS_TEXT
                | InputType.TYPE_TEXT_VARIATION_PASSWORD);
        // 마스킹 강제: inputType만으로는 평문이 보인 실측이 있어
        // 변환 방식을 명시한다(P0, 2026-12-27).
        pwInput.setTransformationMethod(
                PasswordTransformationMethod.getInstance());
        pwInput.setSingleLine(true);
        GradientDrawable inputBg = new GradientDrawable();
        inputBg.setColor(Color.rgb(250, 247, 241));
        inputBg.setCornerRadius(dp(14));
        inputBg.setStroke(dp(1), line);
        pwInput.setBackground(inputBg);
        pwInput.setPadding(dp(16), dp(14), dp(16), dp(14));
        box.addView(pwInput, new LinearLayout.LayoutParams(
                ViewGroup.LayoutParams.MATCH_PARENT,
                ViewGroup.LayoutParams.WRAP_CONTENT));

        LinearLayout row = new LinearLayout(this);
        row.setOrientation(LinearLayout.HORIZONTAL);
        row.setGravity(Gravity.END | Gravity.CENTER_VERTICAL);
        LinearLayout.LayoutParams rowLp = new LinearLayout.LayoutParams(
                ViewGroup.LayoutParams.MATCH_PARENT,
                ViewGroup.LayoutParams.WRAP_CONTENT);
        rowLp.topMargin = dp(20);
        row.setLayoutParams(rowLp);

        Button cancel = new Button(this);
        cancel.setText("취소");
        cancel.setTextSize(15);
        cancel.setTextColor(sub);
        cancel.setAllCaps(false);
        cancel.setBackgroundColor(Color.TRANSPARENT);
        cancel.setPadding(dp(18), dp(10), dp(18), dp(10));
        row.addView(cancel);

        Button connect = new Button(this);
        connect.setText("연결");
        connect.setTextSize(15);
        connect.setTypeface(Typeface.DEFAULT_BOLD);
        connect.setTextColor(Color.WHITE);
        connect.setAllCaps(false);
        GradientDrawable btnBg = new GradientDrawable();
        btnBg.setColor(ink);
        btnBg.setCornerRadius(dp(999));
        connect.setBackground(btnBg);
        connect.setPadding(dp(26), dp(10), dp(26), dp(10));
        LinearLayout.LayoutParams btnLp = new LinearLayout.LayoutParams(
                ViewGroup.LayoutParams.WRAP_CONTENT,
                ViewGroup.LayoutParams.WRAP_CONTENT);
        btnLp.leftMargin = dp(6);
        connect.setLayoutParams(btnLp);
        row.addView(connect);
        box.addView(row);

        AlertDialog dialog = new AlertDialog.Builder(this)
                .setView(box)
                .setOnCancelListener(d -> pairingConfirmDialog = null)
                .create();
        cancel.setOnClickListener(v -> {
            pairingConfirmDialog = null;
            dialog.dismiss();
            showMessage("연결을 취소했어요.");
        });
        connect.setOnClickListener(v -> {
            pairingConfirmDialog = null;
            pendingBindPassword = pwInput.getText().toString();
            dialog.dismiss();
            connectParsed(parsed, true);
        });
        dialog.show();
        if (dialog.getWindow() != null) {
            dialog.getWindow().setBackgroundDrawable(
                    new android.graphics.drawable.ColorDrawable(Color.TRANSPARENT));
            int w = (int) (getResources().getDisplayMetrics().widthPixels * 0.88f);
            dialog.getWindow().setLayout(w, ViewGroup.LayoutParams.WRAP_CONTENT);
        }
        pwInput.requestFocus();
        return dialog;
    }

    @Override
    protected void onResume() {
        super.onResume();
        handler.post(refresher);
        handlePairingIntent(getIntent());
        boolean embeddedPairingStarted = maybeStartEmbeddedPairing();
        maybeRequestAudioPermission(getIntent());
        // 업데이트 후 실행/앱 열기 즉시 광고 패킷. 폴링이 시작되기 전에도
        // 관제가 새 버전·접근성 상태를 바로 읽는다.
        advertise(false);
        // 클립보드에 페어링 링크가 있으면 미리 채워둔다(연결은 버튼 한 번).
        // 내장 링크로 확인이 시작됐으면 클립보드 내용으로 덮지 않는다.
        if (!embeddedPairingStarted && !Config.configured(this) && pairInput != null
                && pairInput.getText().toString().trim().isEmpty()) {
            try {
                ClipboardManager cm = (ClipboardManager) getSystemService(Context.CLIPBOARD_SERVICE);
                ClipData clip = cm == null ? null : cm.getPrimaryClip();
                if (clip != null && clip.getItemCount() > 0) {
                    CharSequence text = clip.getItemAt(0).coerceToText(this);
                    PairingLink.Parsed parsed = text == null ? null : PairingLink.parse(text.toString());
                    if (parsed != null && parsed.code != null) pairInput.setText(text.toString());
                }
            } catch (Exception ignored) {
            }
        }
        // 연결을 원해둔 상태인데 서비스가 죽어 있으면 되살린다.
        if (Config.configured(this) && Config.desiredOn(this) && !RelayService.running) {
            RelayService.start(this);
        }
    }

    @Override
    protected void onPause() {
        handler.removeCallbacks(refresher);
        super.onPause();
    }

    /** 광고 패킷 전송(비동기). 결과는 상태 줄에 남긴다. */
    private void advertise(boolean force) {
        if (!Config.configured(this)) return;
        Hello.sendAsync(this, RelayService.running, force, (result, error) -> {
            if (result == null && error == null) return; // 방금 보냄
            handler.post(() -> {
                if (error == null) {
                    helloStatus = " · 관제에 알림 완료 (릴레이 "
                            + result.optString("relay_version", "?") + ")";
                } else {
                    helloStatus = " · 관제 알림 실패: " + error;
                }
                refresh();
            });
        });
    }

    /**
     * 터치 활성화: 한 번 누르면 연결 희망 ON + 릴레이 서비스 시작 +
     * 광고 패킷 전송까지. 접근성이 꺼져 있으면 알린 뒤 접근성 설정으로
     * 보내고, 돌아오면 onResume이 다시 광고한다.
     */
    private void activate() {
        if (!Config.configured(this)) {
            showMessage("먼저 페어링 링크로 연결해주세요. 아래 6번 한 번에 연결 카드에서 링크를 탭하거나 복사 버튼을 누르면 돼요.");
            if (pairBody != null) pairBody.setVisibility(View.VISIBLE);
            if (scrollView != null && pairCard != null) {
                scrollView.post(() -> scrollView.smoothScrollTo(0, pairCard.getTop()));
            }
            if (pairInput != null) pairInput.requestFocus();
            return;
        }
        Config.setDesiredOn(this, true);
        RelayService.start(this);
        showMessage("냥손 활성화 중… 관제에 알리고 있어요.");
        boolean a11y = isAccessibilityEnabled();
        Hello.sendAsync(this, true, true, (result, error) -> handler.post(() -> {
            if (error == null) {
                helloStatus = " · 관제에 알림 완료 (릴레이 "
                        + result.optString("relay_version", "?") + ")";
                showMessage("활성화됐어요. 관제에 앱 " + Config.appVersion(this)
                        + " · 접근성 " + (a11y ? "켜짐" : "꺼짐") + "으로 알렸어요.");
            } else {
                helloStatus = " · 관제 알림 실패: " + error;
                showMessage("관제에 알리기 실패: " + error);
            }
            refresh();
            if (!a11y) {
                openSettings(new Intent(Settings.ACTION_ACCESSIBILITY_SETTINGS),
                        "접근성 설정");
            }
        }));
        refresh();
    }

    private void connect() {
        connect(urlInput.getText().toString().trim(),
                codeInput.getText().toString().trim());
    }

    /** 코드가 입력칸에 없는 경로(내장 링크)도 같은 연결 절차를 탄다. */
    private void connect(String urlRaw, String codeRaw) {
        final String url = urlRaw == null ? "" : urlRaw.trim();
        final String code = codeRaw == null ? "" : codeRaw.trim();
        if (pairingInProgress) {
            showMessage("페어링이 진행 중이에요. 잠시만 기다려주세요.");
            return;
        }
        if (url.isEmpty()) {
            showMessage("릴레이 URL을 넣어주세요.");
            return;
        }
        if (code.isEmpty()) {
            // 저장된 기기 토큰으로 재연결. URL이 바뀌었으면 토큰이 안 맞으니 코드 필요.
            if (Config.configured(this) && url.equals(Config.relayUrl(this))) {
                RelayService.start(this);
                showMessage("저장된 연결로 다시 연결 중이에요.");
                refresh();
            } else {
                showMessage("페어링 코드를 넣어주세요.");
            }
            return;
        }
        // 새 페어링 코드는 https 릴레이에만 보낸다(직접 입력 포함).
        if (!PairingLink.isHttpsUrl(url)) {
            showMessage("릴레이 URL은 https 주소여야 해요. http 주소로는 페어링하지 않아요.");
            return;
        }
        // 직접 입력 경로도 호스트·교체 확인을 거친다(링크 경로는 이미
        // 확인 다이얼로그를 거쳤으므로 skipNextConnectConfirm으로 건너뜀).
        if (!skipNextConnectConfirm) {
            String newHost = PairingLink.hostOf(url);
            StringBuilder msg = new StringBuilder();
            msg.append("새 릴레이 호스트: ").append(newHost)
                    .append("\n주소: ").append(url).append("\n\n");
            if (Config.configured(this)) {
                msg.append("⚠️ 이미 페어링돼 있어요 (현재 호스트: ")
                        .append(PairingLink.hostOf(Config.relayUrl(this)))
                        .append(").\n동의하면 기존 페어링이 교체돼요.");
            } else {
                msg.append("아직 페어링이 없어요. 동의하면 이 호스트와 새로 연결해요.");
            }
            dismissPairingConfirm();
            pairingConfirmDialog = new AlertDialog.Builder(this)
                    .setTitle("페어링 연결 확인")
                    .setMessage(msg.toString())
                    .setPositiveButton("동의하고 연결", (dialog, which) -> {
                        pairingConfirmDialog = null;
                        skipNextConnectConfirm = true;
                        connect(url, code);
                    })
                    .setNegativeButton("취소", (dialog, which) -> {
                        pairingConfirmDialog = null;
                        showMessage("페어링을 취소했어요. 기존 연결은 그대로예요.");
                    })
                    .setOnCancelListener(dialog -> {
                        pairingConfirmDialog = null;
                        showMessage("페어링을 취소했어요. 기존 연결은 그대로예요.");
                    })
                    .show();
            return;
        }
        skipNextConnectConfirm = false;
        pairingInProgress = true;
        showMessage("상태: 페어링 중…");
        RelayService.stop(this);
        String device = deviceName();
        String claimSecret = pendingClaimSecret;
        pendingClaimSecret = null;
        String bindPassword = pendingBindPassword;
        pendingBindPassword = null;
        String embeddedHash = pendingEmbeddedHash;
        pendingEmbeddedHash = null;
        new Thread(() -> {
            try {
                RelayClient.ClaimResult claimed = RelayClient.claim(url, code, device,
                        Config.appVersion(this), claimSecret,
                        DeviceFingerprint.hash(this), bindPassword);
                Config.savePairing(this, url, claimed.deviceToken, claimed.pairId,
                        claimed.rendezvousUrl != null
                                ? claimed.rendezvousUrl : pendingRendezvousUrl,
                        claimed.rendezvousSecret);
                if (embeddedHash != null) {
                    Config.saveEmbeddedHash(this, embeddedHash);
                }
                runOnUiThread(() -> {
                    pairingInProgress = false;
                    codeInput.setText("");
                    pairInput.setText("");
                    showMessage("페어링 완료 — 릴레이에 연결 중이에요.");
                    RelayService.start(this);
                    refresh();
                });
            } catch (Exception e) {
                String detail = String.valueOf(e.getMessage());
                boolean keyMismatch = detail.contains("bind_password_mismatch")
                        || detail.contains("bind_model_mismatch")
                        || detail.contains("device_mismatch")
                        || detail.contains("code_expired")
                        || detail.contains("code_already_used")
                        || detail.contains("code_not_found");
                runOnUiThread(() -> {
                    pairingInProgress = false;
                    if (keyMismatch) {
                        showMessage(keyMismatchGuide(
                                "페어링 실패: " + detail));
                    } else {
                        showMessage("페어링 실패: " + detail
                                + " (코드는 10분·1회용이에요)");
                    }
                });
            }
        }, "nyangson-pair").start();
    }

    private static String deviceName() {
        String maker = Build.MANUFACTURER == null ? "" : Build.MANUFACTURER.trim();
        String model = Build.MODEL == null ? "" : Build.MODEL.trim();
        String name = (maker + " " + model).trim();
        return name.isEmpty() ? "android" : name;
    }

    // ---- 연결 폐기 / 토큰 회전 / 킬 스위치 ------------------------------

    private void confirmRevoke() {
        if (!Config.configured(this)) {
            showMessage("페어링된 연결이 없어요.");
            return;
        }
        new AlertDialog.Builder(this)
                .setTitle("연결 폐기")
                .setMessage("릴레이에서 이 기기 페어링을 지우고, 폰의 토큰·"
                        + "랑데부 비밀·페어링 정보를 삭제해요. 다시 쓰려면 "
                        + "새 페어링이 필요해요.")
                .setPositiveButton("폐기", (dialog, which) -> revokeConnection())
                .setNegativeButton("취소", null)
                .show();
    }

    private void revokeConnection() {
        String url = Config.relayUrl(this);
        String token = Config.deviceToken(this);
        String pairId = Config.pairId(this);
        String secret = Config.rendezvousSecret(this);
        RelayService.stop(this);
        new Thread(() -> {
            String note;
            try {
                new RelayClient(url, token, pairId, Config.appVersion(this),
                        secret).revoke();
                note = "릴레이에서도 폐기됐어요.";
            } catch (Exception e) {
                // 오프라인이어도 로컬 삭제는 진행한다.
                note = "릴레이 폐기는 실패했지만(" + e.getMessage()
                        + ") 로컬 정보는 삭제했어요. 릴레이 쪽 토큰은 "
                        + "관리자 cleanup으로 지워주세요.";
            }
            Config.clearPairing(this);
            Security.audit(this, "pair_revoke", "ok", null, note);
            final String noteFinal = note;
            runOnUiThread(() -> {
                showMessage("연결을 폐기했어요. " + noteFinal);
                refresh();
            });
        }, "nyangson-revoke").start();
    }

    private void rotateToken() {
        if (!Config.configured(this)) {
            showMessage("먼저 페어링해주세요.");
            return;
        }
        showMessage("토큰 회전 중…");
        new Thread(() -> {
            try {
                RelayClient client = new RelayClient(
                        Config.relayUrl(this), Config.deviceToken(this),
                        Config.pairId(this), Config.appVersion(this),
                        Config.rendezvousSecret(this));
                RelayClient.ClaimResult rotated = client.rotate();
                Config.saveRotation(this, rotated.deviceToken,
                        rotated.rendezvousSecret);
                Security.audit(this, "token_rotate", "ok",
                        !Config.rendezvousSecret(this).isEmpty(), "manual_rotate");
                runOnUiThread(() -> {
                    showMessage("토큰을 회전했어요. 새 토큰·비밀로 연결해요.");
                    if (Config.desiredOn(this)) RelayService.start(this);
                    refresh();
                });
            } catch (Exception e) {
                Security.audit(this, "token_rotate", "failed", null,
                        "manual_rotate_failed_keep_existing");
                runOnUiThread(() -> showMessage(
                        "토큰 회전 실패, 기존 토큰 유지: " + e.getMessage()));
            }
        }, "nyangson-rotate").start();
    }

    private void confirmKillSwitch() {
        new AlertDialog.Builder(this)
                .setTitle("지금 전체 중지")
                .setMessage("릴레이 서비스를 멈추고, 예약 루틴을 전부 끄고, "
                        + "설치 도움을 종료해요. 페어링 정보는 남아 있어 "
                        + "활성화 버튼으로 다시 켤 수 있어요.")
                .setPositiveButton("전체 중지", (dialog, which) -> killSwitch())
                .setNegativeButton("취소", null)
                .show();
    }

    private void killSwitch() {
        RelayService.stop(this);
        Config.setDesiredOn(this, false);
        InstallMode.stop(this);
        org.json.JSONArray routines = RoutineStore.all(this);
        for (int i = 0; i < routines.length(); i++) {
            org.json.JSONObject r = routines.optJSONObject(i);
            if (r == null) continue;
            String id = r.optString("id", "");
            RoutineScheduler.cancel(this, id);
            try {
                RoutineStore.setEnabled(this, id, false);
            } catch (Exception ignored) {}
        }
        Security.audit(this, "kill_switch", "ok", null, "all_stopped");
        showMessage("전체를 중지했어요. 루틴도 전부 꺼졌어요.");
        refresh();
    }

    private void refreshSecurity() {
        syncingSwitches = true;
        try {
            if (confirmSwitch != null) {
                boolean v = Security.confirmSensitiveEnabled(this);
                if (confirmSwitch.isChecked() != v) confirmSwitch.setChecked(v);
            }
            if (fileSwitch != null) {
                boolean v = Security.fileFeatureEnabled(this);
                if (fileSwitch.isChecked() != v) fileSwitch.setChecked(v);
            }
            if (settingsSwitch != null) {
                boolean v = Security.settingsFeatureEnabled(this);
                if (settingsSwitch.isChecked() != v) settingsSwitch.setChecked(v);
            }
            if (routineSwitch != null) {
                boolean v = Security.routineFeatureEnabled(this);
                if (routineSwitch.isChecked() != v) routineSwitch.setChecked(v);
            }
        } finally {
            syncingSwitches = false;
        }
        if (blockedList != null) {
            java.util.Set<String> pkgs = Security.blockedPackages(this);
            setTextIfChanged(blockedList, pkgs.isEmpty()
                    ? "사용자 차단 목록: 없음 (라벨 키워드 기본 차단만 적용)"
                    : "사용자 차단 목록: " + String.join(", ", pkgs));
        }
        if (auditList != null) {
            org.json.JSONArray audit = Security.auditLog(this);
            if (audit.length() == 0) {
                setTextIfChanged(auditList, "아직 기록 없음");
            } else {
                StringBuilder sb = new StringBuilder();
                java.text.SimpleDateFormat fmt = new java.text.SimpleDateFormat(
                        "MM/dd HH:mm", java.util.Locale.KOREA);
                for (int i = audit.length() - 1; i >= 0; i--) {
                    org.json.JSONObject e = audit.optJSONObject(i);
                    if (e == null) continue;
                    sb.append(fmt.format(new java.util.Date(
                                    e.optLong("at", 0) * 1000L)))
                            .append(" ").append(e.optString("actions", ""))
                            .append(" · ").append(e.optString("result", ""));
                    if (!e.isNull("e2e")) {
                        sb.append(e.optBoolean("e2e", false)
                                ? " · E2E" : " · 평문");
                    }
                    String note = e.optString("note", "");
                    if (!note.isEmpty()) sb.append(" · ").append(note);
                    sb.append("\n");
                }
                setTextIfChanged(auditList, sb.toString().trim());
            }
        }
    }

    private void addExample(boolean wifi) {
        String id = wifi ? "morning-wifi-off" : "morning-news-factory";
        org.json.JSONArray existing = RoutineStore.all(this);
        for (int i = 0; i < existing.length(); i++) {
            org.json.JSONObject r = existing.optJSONObject(i);
            if (r != null && id.equals(r.optString("id", ""))
                    && r.optBoolean("enabled", true)) {
                showMessage("이미 켜진 예시 루틴이에요: " + r.optString("name", id));
                return;
            }
        }
        if (!Security.routineFeatureEnabled(this)) {
            Security.setRoutineFeature(this, true);
            showMessage("루틴 기능을 켰어요.");
        }
        try {
            org.json.JSONObject routine = wifi
                    ? RoutineManager.exampleWifiOff()
                    : RoutineManager.exampleNewsFactory();
            RoutineManager.validate(routine);
            RoutineStore.upsert(this, routine);
            RoutineScheduler.schedule(this, routine);
            showMessage("예시 루틴을 추가했어요: " + routine.optString("name", ""));
            refresh();
        } catch (Exception e) {
            showMessage("루틴 추가 실패: " + e.getMessage());
        }
    }

    private void refreshRoutines() {
        if (routineList == null) return;
        org.json.JSONArray arr = RoutineStore.all(this);
        if (arr.length() == 0) {
            routineList.setText("아직 루틴 없음 — Muse에게 말로 만들거나 아래 예시를 눌러보세요.");
            return;
        }
        StringBuilder sb = new StringBuilder();
        for (int i = 0; i < arr.length(); i++) {
            org.json.JSONObject r = arr.optJSONObject(i);
            if (r == null) continue;
            org.json.JSONObject trigger = r.optJSONObject("trigger");
            sb.append(r.optBoolean("enabled", true) ? "✅ " : "⬜ ")
                    .append(trigger == null ? "" : trigger.optString("time", ""))
                    .append(" ").append(r.optString("name", r.optString("id", "")));
            long next = r.optLong("next_run_at", 0);
            if (next > 0) {
                sb.append(" · 다음 ").append(new java.text.SimpleDateFormat(
                        "MM/dd HH:mm", java.util.Locale.KOREA)
                        .format(new java.util.Date(next * 1000L)));
                if (!r.optBoolean("exact_alarm", true)) sb.append(" (정확 알람 권한 없음)");
            }
            if (r.has("last_ok")) {
                sb.append(r.optBoolean("last_ok", false) ? " · 마지막 성공" : " · 마지막 실패");
            }
            sb.append("\n");
        }
        routineList.setText(sb.toString().trim());
    }


    private interface AsyncCall { org.json.JSONObject run() throws Exception; }

    private void openBoosterScreen(String screen) {
        try {
            org.json.JSONObject result = BoosterBridge.openScreen(this, screen);
            String guide = result == null ? "" : result.optString("guide", "");
            if (!guide.isEmpty()) showBoosterMessage(guide);
        } catch (Exception e) {
            showBoosterMessage("화면 열기 실패: " + e.getMessage());
        }
        refresh();
    }

    /** 부스터 칸 안 전용 안내 + 토스트. 새로고침이 덮지 않는다. */
    private void showBoosterMessage(String message) {
        if (boosterMessage != null) boosterMessage.setText(message);
        Toast.makeText(this, message, Toast.LENGTH_LONG).show();
    }

    private void runBooster(String label, AsyncCall call) {
        // 누른 즉시 반응을 보여준다. 예전에는 맨 아래 status에 써서
        // 1초 새로고침에 덮이고 스크롤 밖이라 무반응으로 보였다.
        showBoosterMessage(label + " 실행 중…");
        new Thread(() -> {
            try {
                org.json.JSONObject result = call.run();
                runOnUiThread(() -> {
                    if (pairCodeInput != null) pairCodeInput.setText("");
                    showBoosterMessage(label + " 완료 " + result.toString());
                    refresh();
                });
            } catch (Exception e) {
                runOnUiThread(() -> showBoosterMessage(
                        label + " 실패: " + e.getMessage()));
            }
        }, "nyangson-booster-ui").start();
    }

    private void refreshBooster() {
        if (boosterBox == null || boosterBox.getVisibility() != android.view.View.VISIBLE) return;
        if (boosterConsentButton != null) {
            boosterConsentButton.setText(BoosterBridge.consent(this)
                    ? "✅ 고급 부스터 허용 켜짐 (누르면 끄기)"
                    : "⬜ 고급 부스터 허용 꺼짐 (누르면 켜기)");
        }
        if (fixed5555Button != null) {
            fixed5555Button.setText(BoosterBridge.fixed5555(this)
                    ? "✅ 5555 포트로 고정하여 부팅 시 무선 ADB (누르면 끄기)"
                    : "⬜ 5555 포트로 고정하여 부팅 시 무선 ADB (누르면 켜기)");
        }
        try {
            org.json.JSONObject st = BoosterBridge.status(this);
            org.json.JSONObject ts = st.optJSONObject("tailscale");
            boosterStatus.setText(
                    (st.optBoolean("developer_options") ? "✅" : "⬜") + " 개발자 옵션\n"
                    + (st.optBoolean("wireless_debugging_on") ? "✅" : "⬜") + " 무선 디버깅 켜짐\n"
                    + (st.optBoolean("adb_paired") ? "✅" : "⬜") + " 내장 ADB 페어링\n"
                    + (st.optBoolean("adb_connected") ? "✅" : "⬜") + " 내장 ADB 접속 중\n"
                    + (st.optBoolean("fixed_5555") ? "✅" : "⬜") + " 5555 고정 모드"
                    + (st.optBoolean("listening_5555") ? " · 리스닝 중" : " · 리스너 꺼짐") + "\n"
                    + (st.optBoolean("write_secure_settings_granted") ? "✅" : "⬜")
                    + " 자기 권한 (재부팅 복구)\n"
                    + (ts != null && ts.optBoolean("installed") ? "✅" : "⬜") + " Tailscale 설치"
                    + (ts == null || !ts.has("version") ? "" : " " + ts.optString("version")) + "\n"
                    + (ts != null && ts.optBoolean("vpn_active") ? "✅" : "⬜") + " VPN 활성"
                    + (ts == null || ts.optJSONArray("tailnet_ips") == null
                            || ts.optJSONArray("tailnet_ips").length() == 0
                            ? "" : " · " + ts.optJSONArray("tailnet_ips").toString()));
        } catch (Exception e) {
            boosterStatus.setText("상태 확인 실패: " + e.getMessage());
        }
    }

    @Override
    protected void onActivityResult(int requestCode, int resultCode, Intent data) {
        super.onActivityResult(requestCode, resultCode, data);
        if (requestCode != REQ_FILE_TREE) return;
        if (resultCode != RESULT_OK || data == null || data.getData() == null) {
            showMessage("폴더 허용을 취소했어요.");
            return;
        }
        Uri uri = data.getData();
        String label = uri.getLastPathSegment();
        if (label != null && label.contains(":")) {
            label = label.substring(label.lastIndexOf(':') + 1);
        }
        try {
            FileAccess.saveGrant(this, uri, label == null ? "" : label);
            Security.setFileFeature(this, true);  // 폴더 허용과 연동
            showMessage("파일 폴더 허용 완료: " + FileAccess.grantedLabel(this));
        } catch (Exception e) {
            showMessage("폴더 허용 저장 실패: " + e.getMessage());
        }
        refresh();
    }

    private void refresh() {
        refreshRoutines();
        refreshBooster();
        refreshSecurity();
        boolean a11y = isAccessibilityEnabled();
        boolean battery = isBatteryExempt();
        boolean connected = RelayService.running;
        boolean hasRendezvous = !Config.rendezvousUrl(this).isEmpty();
        boolean paired = Config.configured(this);

        // 상단 실시간 상태 필 갱신 (오류·연결·대기 색 구분)
        String rawStatus = (connected ? RelayService.statusText : Config.lastStatus(this)) + helloStatus;
        boolean hasErr = rawStatus.contains("실패") || rawStatus.contains("오류") || rawStatus.contains("502");
        if (statusBadge != null) {
            if (!paired) {
                styleStatusBadge(statusBadge, "○  페어링 대기 중",
                        Color.rgb(241, 245, 249), Color.rgb(71, 85, 105));
            } else if (hasErr) {
                styleStatusBadge(statusBadge, "⚠  연결 확인 필요",
                        Color.rgb(254, 226, 226), Color.rgb(185, 28, 28));
            } else if (connected && a11y) {
                styleStatusBadge(statusBadge, "●  정상 작동 · 연결됨",
                        Color.rgb(209, 250, 229), Color.rgb(4, 120, 87));
            } else if (connected) {
                styleStatusBadge(statusBadge, "●  연결됨 (접근성 꺼짐)",
                        Color.rgb(254, 243, 199), Color.rgb(180, 83, 9));
            } else {
                styleStatusBadge(statusBadge, "○  릴레이 중지됨",
                        Color.rgb(241, 245, 249), Color.rgb(71, 85, 105));
            }
        }
        updateChip(chipA11y, a11y ? "✅ 접근성" : "⬜ 접근성", a11y);
        updateChip(chipBattery, battery ? "✅ 배터리" : "⬜ 배터리", battery);
        updateChip(chipRelay, connected ? "✅ 릴레이" : "⬜ 릴레이", connected);

        setTextIfChanged(checklist,
                (hasRendezvous ? "✅" : "⬜") + " 랑데부 자동 재연결 ("
                        + (Config.rendezvousUrl(this).contains("firebasedatabase.app")
                                ? "비콘 활성" : "VM 리셋·주소 변경")
                        + ")");
        if (wizardGuide != null) {
            setTextIfChanged(wizardGuide, a11y
                    ? "✅ 접근성이 켜졌어요. 이제 배터리 예외를 확인하고, 마지막에 페어링 링크로 연결하세요."
                    : "아직 접근성이 꺼져 있어요. 1단계에서 냥손을 켜보고, “제한된 설정”이 뜨면 2단계 앱 정보에서 ⋮ → 제한된 설정 허용 후 3단계로 돌아오세요.");
        }
        String install = InstallMode.active(this)
                ? "\n🛠 설치 도움 중 · 남은 " + Math.max(1, InstallMode.remainingMs(this) / 60000) + "분"
                        + " · 화면 읽기 " + InstallMode.snapshotsUsed(this) + "/" + InstallMode.MAX_SNAPSHOTS
                : "";
        if (activateButton != null) {
            setTextIfChanged(activateButton, !paired
                    ? "▶  냥손 활성화 (먼저 페어링 링크 연결)"
                    : connected && a11y
                            ? "✅  냥손 활성화됨 · 관제에 다시 알리기"
                            : !a11y
                                    ? "▶  냥손 활성화 · 관제에 알리기 (접근성 꺼짐)"
                                    : "▶  냥손 활성화 · 관제에 알리기");
        }
        if (fileStatus != null) {
            boolean granted = FileAccess.granted(this);
            setTextIfChanged(fileStatus, granted
                    ? "✅ 허용 폴더: " + FileAccess.grantedLabel(this)
                            + (FileAccess.writeGranted(this)
                                    ? " (읽기·쓰기)" : " (읽기만 — 쓰려면 다시 허용)")
                            + "\n이 폴더 안 텍스트 파일만 Muse가 탐색·읽기·쓰기해요. 삭제는 휴지통 이동만이에요."
                    : "아직 허용한 폴더가 없어요. 허용하면 그 폴더 안 텍스트 파일만 Muse가 탐색·읽기·쓰기해요.");
            // 짝 요소는 한 단위로: 거두기 버튼은 허용됐을 때만 공간을 차지한다.
            fileRevokeButton.setVisibility(granted
                    ? android.view.View.VISIBLE : android.view.View.GONE);
        }
        // 무쓸모 메뉴는 공간을 차지하지 않는다: 지금 쓸 수 있는 것만 보인다.
        if (stopButton != null) stopButton.setVisibility(connected
                ? android.view.View.VISIBLE : android.view.View.GONE);
        if (installStopButton != null) installStopButton.setVisibility(
                InstallMode.active(this)
                        ? android.view.View.VISIBLE : android.view.View.GONE);
        if (rotateButton != null) rotateButton.setVisibility(paired
                ? android.view.View.VISIBLE : android.view.View.GONE);
        if (revokeButton != null) revokeButton.setVisibility(paired
                ? android.view.View.VISIBLE : android.view.View.GONE);
        if (exactAlarmButton != null) {
            boolean exact = Build.VERSION.SDK_INT < 31
                    || getSystemService(android.app.AlarmManager.class)
                            .canScheduleExactAlarms();
            setTextIfChanged(exactAlarmButton, exact
                    ? "✅ 정확 알람 권한 허용됨"
                    : "⬜ 정확 알람 권한 설정 열기 (루틴 정시 실행)");
        }
        setTextIfChanged(status, "상태: " + rawStatus + install);
    }

    private boolean isAccessibilityEnabled() {
        return Config.accessibilityEnabled(this);
    }

    private boolean isBatteryExempt() {
        PowerManager pm = getSystemService(PowerManager.class);
        return pm.isIgnoringBatteryOptimizations(getPackageName());
    }

    /** 설정 메뉴를 찾아 헤매지 않게 냥손 앱 정보 화면으로 바로 보낸다. */
    private void openAppInfo() {
        Intent i = new Intent(Settings.ACTION_APPLICATION_DETAILS_SETTINGS,
                Uri.parse("package:" + getPackageName()));
        openSettings(i, "앱 정보");
    }

    private void requestBatteryExemption() {
        if (isBatteryExempt()) {
            showMessage("이미 배터리 최적화 예외가 켜져 있어요.");
            return;
        }
        Intent i = new Intent(Settings.ACTION_REQUEST_IGNORE_BATTERY_OPTIMIZATIONS,
                Uri.parse("package:" + getPackageName()));
        openSettings(i, "배터리 최적화 설정");
    }

    /** 설정 화면 열기. 기기에 해당 화면이 없으면 크래시 대신 안내한다. */
    private void openSettings(Intent intent, String label) {
        try {
            startActivity(intent);
        } catch (Exception e) {
            showMessage(label + " 화면을 열 수 없어요: " + e.getMessage());
        }
    }

    /**
     * 버튼 반응 안내. 맨 아래 status 칸은 1초 새로고침이 덮어쓰고
     * 스크롤 밖이라, 거기 쓰면 눌러도 반응이 없어 보인다(A3와 같은 병).
     * 토스트는 스크롤 위치와 무관하게 바로 보인다.
     */
    private void showMessage(String message) {
        Toast.makeText(this, message, Toast.LENGTH_LONG).show();
    }

    /**
     * 텍스트가 실제로 바뀐 경우에만 setText를 호출해 1초 주기 갱신 시
     * 불필요한 레이아웃 재계산·깜빡임을 없앤다.
     */
    private void setTextIfChanged(TextView tv, String text) {
        if (tv == null) return;
        String safe = text == null ? "" : text;
        CharSequence cur = tv.getText();
        if (cur == null || !safe.contentEquals(cur)) {
            tv.setText(safe);
        }
    }

    private void styleStatusBadge(TextView tv, String text, int bgColor, int fgColor) {
        setTextIfChanged(tv, text);
        tv.setTextColor(fgColor);
        GradientDrawable bg = new GradientDrawable();
        bg.setColor(bgColor);
        bg.setCornerRadius(dp(99));
        tv.setBackground(bg);
    }

    private TextView statusChip(LinearLayout parent, boolean addRightMargin) {
        TextView chip = new TextView(this);
        chip.setGravity(Gravity.CENTER);
        chip.setTextSize(12);
        chip.setTypeface(null, Typeface.BOLD);
        chip.setPadding(dp(8), dp(7), dp(8), dp(7));
        LinearLayout.LayoutParams lp = new LinearLayout.LayoutParams(
                0, ViewGroup.LayoutParams.WRAP_CONTENT, 1f);
        if (addRightMargin) lp.rightMargin = dp(6);
        parent.addView(chip, lp);
        return chip;
    }

    private void updateChip(TextView chip, String text, boolean ok) {
        if (chip == null) return;
        setTextIfChanged(chip, text);
        chip.setTextColor(ok ? Color.rgb(4, 120, 87) : Color.rgb(100, 116, 139));
        GradientDrawable bg = new GradientDrawable();
        bg.setColor(ok ? Color.rgb(236, 253, 245) : Color.rgb(241, 245, 249));
        bg.setCornerRadius(dp(10));
        bg.setStroke(dp(1), ok ? Color.rgb(167, 243, 208) : Color.rgb(226, 232, 240));
        chip.setBackground(bg);
    }

    private void sectionTitle(LinearLayout parent, String text) {
        TextView tv = new TextView(this);
        tv.setText(text);
        tv.setTextSize(16);
        tv.setTypeface(null, Typeface.BOLD);
        tv.setTextColor(Color.rgb(24, 32, 44));
        tv.setPadding(0, 0, 0, dp(4));
        parent.addView(tv);
    }

    /** 접기/펼치기(아코디언) 섹션: 이미 완료된 설정을 접어 화면을 간결하게 유지한다. */
    private LinearLayout accordionBody(LinearLayout parent, String titleText, boolean expanded) {
        TextView header = new TextView(this);
        header.setText((expanded ? "▾  " : "▸  ") + titleText);
        header.setTextSize(15);
        header.setTypeface(null, Typeface.BOLD);
        header.setTextColor(Color.rgb(24, 32, 44));
        header.setPadding(dp(2), dp(6), dp(2), dp(6));
        parent.addView(header);

        LinearLayout body = new LinearLayout(this);
        body.setOrientation(LinearLayout.VERTICAL);
        body.setVisibility(expanded ? View.VISIBLE : View.GONE);
        LinearLayout.LayoutParams blp = new LinearLayout.LayoutParams(
                ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.WRAP_CONTENT);
        blp.topMargin = dp(4);
        parent.addView(body, blp);

        header.setOnClickListener(v -> {
            boolean open = body.getVisibility() != View.VISIBLE;
            body.setVisibility(open ? View.VISIBLE : View.GONE);
            header.setText((open ? "▾  " : "▸  ") + titleText);
        });
        return body;
    }

    private interface ToggleCallback { void onChanged(boolean checked); }

    private Switch toggleRow(LinearLayout parent, String titleText, String descText,
                             ToggleCallback callback) {
        LinearLayout row = new LinearLayout(this);
        row.setOrientation(LinearLayout.HORIZONTAL);
        row.setGravity(Gravity.CENTER_VERTICAL);
        GradientDrawable rowBg = new GradientDrawable();
        rowBg.setColor(Color.rgb(248, 250, 252));
        rowBg.setCornerRadius(dp(12));
        rowBg.setStroke(dp(1), Color.rgb(226, 232, 240));
        row.setBackground(rowBg);
        row.setPadding(dp(12), dp(10), dp(12), dp(10));
        LinearLayout.LayoutParams rlp = new LinearLayout.LayoutParams(
                ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.WRAP_CONTENT);
        rlp.topMargin = dp(8);
        parent.addView(row, rlp);

        LinearLayout texts = new LinearLayout(this);
        texts.setOrientation(LinearLayout.VERTICAL);
        LinearLayout.LayoutParams tlp = new LinearLayout.LayoutParams(
                0, ViewGroup.LayoutParams.WRAP_CONTENT, 1f);
        tlp.rightMargin = dp(8);
        row.addView(texts, tlp);

        TextView t = new TextView(this);
        t.setText(titleText);
        t.setTextSize(14);
        t.setTypeface(null, Typeface.BOLD);
        t.setTextColor(Color.rgb(24, 32, 44));
        texts.addView(t);

        TextView d = new TextView(this);
        d.setText(descText);
        d.setTextSize(12);
        d.setTextColor(Color.rgb(100, 116, 139));
        texts.addView(d);

        Switch sw = new Switch(this);
        sw.setOnCheckedChangeListener((btn, isChecked) -> {
            if (syncingSwitches) return;
            callback.onChanged(isChecked);
        });
        row.addView(sw);
        row.setOnClickListener(v -> sw.toggle());
        return sw;
    }

    private EditText styledInput(String hint, boolean singleLine) {
        EditText et = new EditText(this);
        et.setHint(hint);
        et.setSingleLine(singleLine);
        et.setTextSize(14);
        et.setTextColor(Color.rgb(24, 32, 44));
        et.setHintTextColor(Color.rgb(148, 163, 184));
        GradientDrawable bg = new GradientDrawable();
        bg.setColor(Color.rgb(248, 250, 252));
        bg.setCornerRadius(dp(10));
        bg.setStroke(dp(1), Color.rgb(203, 213, 225));
        et.setBackground(bg);
        et.setPadding(dp(12), dp(10), dp(12), dp(10));
        LinearLayout.LayoutParams lp = new LinearLayout.LayoutParams(
                ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.WRAP_CONTENT);
        lp.topMargin = dp(8);
        et.setLayoutParams(lp);
        return et;
    }

    /**
     * 섹션 카드: 관제판(CONTROL_UI_HTML)과 통일된 흰색 18dp 카드 + 상단 컬러 액센트 바.
     */
    private LinearLayout card(LinearLayout parent, int accentColor) {
        LinearLayout outer = new LinearLayout(this);
        outer.setOrientation(LinearLayout.VERTICAL);
        GradientDrawable bg = new GradientDrawable();
        bg.setColor(Color.WHITE);
        bg.setCornerRadius(dp(18));
        bg.setStroke(dp(1), Color.rgb(230, 223, 213));
        outer.setBackground(bg);
        if (Build.VERSION.SDK_INT >= 21) outer.setElevation(dp(2));
        LinearLayout.LayoutParams lp = new LinearLayout.LayoutParams(
                ViewGroup.LayoutParams.MATCH_PARENT,
                ViewGroup.LayoutParams.WRAP_CONTENT);
        lp.topMargin = dp(12);
        outer.setLayoutParams(lp);
        parent.addView(outer);

        View bar = new View(this);
        GradientDrawable barBg = new GradientDrawable();
        barBg.setColor(accentColor);
        barBg.setCornerRadii(new float[]{dp(18), dp(18), dp(18), dp(18), 0, 0, 0, 0});
        bar.setBackground(barBg);
        outer.addView(bar, new LinearLayout.LayoutParams(
                ViewGroup.LayoutParams.MATCH_PARENT, dp(4)));

        LinearLayout inner = new LinearLayout(this);
        inner.setOrientation(LinearLayout.VERTICAL);
        int p = dp(16);
        inner.setPadding(p, dp(14), p, p);
        outer.addView(inner, new LinearLayout.LayoutParams(
                ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.WRAP_CONTENT));
        return inner;
    }

    private Button primaryButton(String text, android.view.View.OnClickListener listener) {
        Button b = new Button(this);
        b.setText(text);
        b.setAllCaps(false);
        b.setTextSize(15);
        b.setTypeface(null, Typeface.BOLD);
        b.setTextColor(Color.WHITE);
        GradientDrawable bg = new GradientDrawable(
                GradientDrawable.Orientation.LEFT_RIGHT,
                new int[]{Color.rgb(234, 88, 12), Color.rgb(245, 158, 11)});
        bg.setCornerRadius(dp(12));
        b.setBackground(bg);
        b.setPadding(dp(14), dp(12), dp(14), dp(12));
        b.setMinimumHeight(dp(46));
        b.setOnClickListener(listener);
        LinearLayout.LayoutParams lp = new LinearLayout.LayoutParams(
                ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.WRAP_CONTENT);
        lp.topMargin = dp(10);
        b.setLayoutParams(lp);
        return b;
    }

    private Button dangerButton(String text, android.view.View.OnClickListener listener) {
        Button b = new Button(this);
        b.setText(text);
        b.setAllCaps(false);
        b.setTextSize(14);
        b.setTypeface(null, Typeface.BOLD);
        b.setTextColor(Color.rgb(185, 28, 28));
        GradientDrawable bg = new GradientDrawable();
        bg.setColor(Color.rgb(254, 242, 242));
        bg.setCornerRadius(dp(12));
        bg.setStroke(dp(1), Color.rgb(254, 202, 202));
        b.setBackground(bg);
        b.setPadding(dp(14), dp(11), dp(14), dp(11));
        b.setMinimumHeight(dp(44));
        b.setOnClickListener(listener);
        LinearLayout.LayoutParams lp = new LinearLayout.LayoutParams(
                ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.WRAP_CONTENT);
        lp.topMargin = dp(8);
        b.setLayoutParams(lp);
        return b;
    }

    private Button button(String text, android.view.View.OnClickListener listener) {
        Button b = new Button(this);
        b.setText(text);
        b.setAllCaps(false);
        b.setTextSize(14);
        b.setTypeface(null, Typeface.BOLD);
        b.setTextColor(Color.rgb(30, 41, 59));
        GradientDrawable bg = new GradientDrawable();
        bg.setColor(Color.rgb(245, 242, 236));
        bg.setCornerRadius(dp(12));
        bg.setStroke(dp(1), Color.rgb(220, 212, 200));
        b.setBackground(bg);
        b.setPadding(dp(14), dp(11), dp(14), dp(11));
        b.setMinimumHeight(dp(44));
        b.setOnClickListener(listener);
        LinearLayout.LayoutParams lp = new LinearLayout.LayoutParams(
                ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.WRAP_CONTENT);
        lp.topMargin = dp(8);
        b.setLayoutParams(lp);
        return b;
    }

    private int dp(int v) {
        return (int) (v * getResources().getDisplayMetrics().density);
    }


    /** 설치된 패키지의 실제 versionName(versionCode). 실패하면 "알 수 없음". */
    private String appVersion() {
        try {
            android.content.pm.PackageInfo info =
                    getPackageManager().getPackageInfo(getPackageName(), 0);
            long code = Build.VERSION.SDK_INT >= 28
                    ? info.getLongVersionCode() : info.versionCode;
            return info.versionName + " (" + code + ")";
        } catch (Exception e) {
            return "알 수 없음";
        }
    }
}
