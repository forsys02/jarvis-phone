package com.binu.nyangson;

import android.app.Activity;
import android.graphics.Color;
import android.graphics.Typeface;
import android.graphics.drawable.GradientDrawable;
import android.os.Build;
import android.os.Bundle;
import android.os.Handler;
import android.os.Looper;
import android.view.Gravity;
import android.view.View;
import android.view.ViewGroup;
import android.widget.Button;
import android.widget.LinearLayout;
import android.widget.ProgressBar;
import android.widget.TextView;

/**
 * 민감 액션 폰 확인 화면. 액션 종류만 보여준다 — 입력값·파일 내용은
 * 표시하지 않는다. 30초 무응답이면 자동 거부로 닫힌다.
 * exported=false라 다른 앱이 이 화면을 띄워 동의를 위조할 수 없다.
 */
public class ConfirmActivity extends Activity {
    static final String EXTRA_ID = "confirm_id";
    static final String EXTRA_ACTIONS = "confirm_actions";
    static final String EXTRA_SOURCE = "confirm_source";

    private String confirmId;
    private boolean resolved;
    private long startedAtMs;
    private TextView countdownLabel;
    private ProgressBar countdownBar;
    private final Handler handler = new Handler(Looper.getMainLooper());
    private final Runnable timeout = () -> finishWith(false);
    private final Runnable ticker = new Runnable() {
        @Override public void run() {
            if (resolved) return;
            long elapsed = System.currentTimeMillis() - startedAtMs;
            long remainMs = Math.max(0L, Security.CONFIRM_TIMEOUT_MS - elapsed);
            int remainSec = (int) Math.ceil(remainMs / 1000.0);
            if (countdownLabel != null) {
                countdownLabel.setText(remainSec + "초 안에 답이 없으면 자동으로 거부돼요.");
            }
            if (countdownBar != null) {
                int pct = (int) ((remainMs * 100L) / Math.max(1L, Security.CONFIRM_TIMEOUT_MS));
                countdownBar.setProgress(Math.max(0, Math.min(100, pct)));
            }
            if (remainMs > 0) handler.postDelayed(this, 250);
        }
    };

    @Override
    protected void onCreate(Bundle savedInstanceState) {
        super.onCreate(savedInstanceState);
        // 잠금 화면 위에도 띄운다(루틴 예약 실행 확인 등). 동의/거부는
        // 잠금 해제 없이 누를 수 있지만 액션 종류만 보여준다.
        getWindow().addFlags(
                android.view.WindowManager.LayoutParams.FLAG_SHOW_WHEN_LOCKED
                        | android.view.WindowManager.LayoutParams.FLAG_TURN_SCREEN_ON
                        | android.view.WindowManager.LayoutParams.FLAG_KEEP_SCREEN_ON);
        if (Build.VERSION.SDK_INT >= 23) {
            getWindow().setStatusBarColor(Color.rgb(251, 248, 243));
            getWindow().getDecorView().setSystemUiVisibility(
                    View.SYSTEM_UI_FLAG_LIGHT_STATUS_BAR);
        }
        confirmId = getIntent().getStringExtra(EXTRA_ID);
        String actions = getIntent().getStringExtra(EXTRA_ACTIONS);
        String source = getIntent().getStringExtra(EXTRA_SOURCE);
        startedAtMs = System.currentTimeMillis();

        LinearLayout outer = new LinearLayout(this);
        outer.setOrientation(LinearLayout.VERTICAL);
        outer.setGravity(Gravity.CENTER_VERTICAL);
        outer.setBackgroundColor(Color.rgb(251, 248, 243));
        int pad = dp(20);
        outer.setPadding(pad, pad, pad, pad);

        LinearLayout card = new LinearLayout(this);
        card.setOrientation(LinearLayout.VERTICAL);
        GradientDrawable cardBg = new GradientDrawable();
        cardBg.setColor(Color.WHITE);
        cardBg.setCornerRadius(dp(20));
        cardBg.setStroke(dp(1), Color.rgb(245, 208, 208));
        card.setBackground(cardBg);
        card.setPadding(dp(20), dp(20), dp(20), dp(20));
        outer.addView(card);

        TextView badge = new TextView(this);
        badge.setText("⚠️  민감 작업 보안 확인");
        badge.setTextSize(12);
        badge.setTypeface(null, Typeface.BOLD);
        badge.setTextColor(Color.rgb(185, 28, 28));
        GradientDrawable badgeBg = new GradientDrawable();
        badgeBg.setColor(Color.rgb(254, 226, 226));
        badgeBg.setCornerRadius(dp(99));
        badge.setBackground(badgeBg);
        badge.setPadding(dp(12), dp(5), dp(12), dp(5));
        LinearLayout.LayoutParams badgeLp = new LinearLayout.LayoutParams(
                ViewGroup.LayoutParams.WRAP_CONTENT, ViewGroup.LayoutParams.WRAP_CONTENT);
        card.addView(badge, badgeLp);

        TextView title = new TextView(this);
        title.setText("본인이 요청한 작업인가요?");
        title.setTextSize(21);
        title.setTypeface(null, Typeface.BOLD);
        title.setTextColor(Color.rgb(24, 32, 44));
        title.setPadding(0, dp(12), 0, dp(6));
        card.addView(title);

        TextView sub = new TextView(this);
        sub.setText("Muse가 아래 민감 작업을 실행하려고 해요. 입력값·파일 내용은 표시하지 않아요.");
        sub.setTextSize(14);
        sub.setTextColor(Color.rgb(82, 96, 116));
        card.addView(sub);

        TextView actionBox = new TextView(this);
        StringBuilder info = new StringBuilder();
        info.append("요청 작업: ").append(actions == null ? "" : actions);
        if (source != null && !source.isEmpty()) {
            info.append("\n요청 출처: ").append(source);
        }
        actionBox.setText(info.toString());
        actionBox.setTextSize(15);
        actionBox.setTypeface(null, Typeface.BOLD);
        actionBox.setTextColor(Color.rgb(154, 52, 18));
        GradientDrawable boxBg = new GradientDrawable();
        boxBg.setColor(Color.rgb(255, 247, 237));
        boxBg.setCornerRadius(dp(12));
        boxBg.setStroke(dp(1), Color.rgb(253, 186, 116));
        actionBox.setBackground(boxBg);
        actionBox.setPadding(dp(14), dp(12), dp(14), dp(12));
        LinearLayout.LayoutParams boxLp = new LinearLayout.LayoutParams(
                ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.WRAP_CONTENT);
        boxLp.topMargin = dp(14);
        card.addView(actionBox, boxLp);

        countdownBar = new ProgressBar(this, null, android.R.attr.progressBarStyleHorizontal);
        countdownBar.setMax(100);
        countdownBar.setProgress(100);
        LinearLayout.LayoutParams barLp = new LinearLayout.LayoutParams(
                ViewGroup.LayoutParams.MATCH_PARENT, dp(8));
        barLp.topMargin = dp(14);
        card.addView(countdownBar, barLp);

        countdownLabel = new TextView(this);
        countdownLabel.setText("30초 안에 답이 없으면 자동으로 거부돼요.");
        countdownLabel.setTextSize(12);
        countdownLabel.setTextColor(Color.rgb(123, 136, 156));
        countdownLabel.setPadding(0, dp(4), 0, dp(16));
        card.addView(countdownLabel);

        Button reject = styledButton("✕  거부 (안전 기본)", Color.rgb(241, 245, 249),
                Color.rgb(30, 41, 59), Color.rgb(203, 213, 225));
        reject.setOnClickListener(v -> finishWith(false));
        card.addView(reject);

        Button approve = styledButton("✓  본인 확인 · 동의하고 실행", Color.rgb(234, 88, 12),
                Color.WHITE, Color.rgb(234, 88, 12));
        approve.setOnClickListener(v -> finishWith(true));
        LinearLayout.LayoutParams appLp = new LinearLayout.LayoutParams(
                ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.WRAP_CONTENT);
        appLp.topMargin = dp(10);
        card.addView(approve, appLp);

        setContentView(outer);
        handler.postDelayed(timeout, Security.CONFIRM_TIMEOUT_MS);
        handler.post(ticker);
    }

    private Button styledButton(String text, int bgColor, int fgColor, int strokeColor) {
        Button b = new Button(this);
        b.setText(text);
        b.setAllCaps(false);
        b.setTextSize(15);
        b.setTypeface(null, Typeface.BOLD);
        b.setTextColor(fgColor);
        GradientDrawable bg = new GradientDrawable();
        bg.setColor(bgColor);
        bg.setCornerRadius(dp(12));
        bg.setStroke(dp(1), strokeColor);
        b.setBackground(bg);
        b.setPadding(dp(14), dp(13), dp(14), dp(13));
        b.setMinimumHeight(dp(48));
        return b;
    }

    private int dp(int v) {
        return (int) (v * getResources().getDisplayMetrics().density);
    }

    private void finishWith(boolean approved) {
        if (resolved) return;
        resolved = true;
        handler.removeCallbacks(timeout);
        handler.removeCallbacks(ticker);
        Security.resolveConfirm(confirmId, approved);
        finish();
    }

    @Override
    protected void onDestroy() {
        handler.removeCallbacks(timeout);
        handler.removeCallbacks(ticker);
        if (!resolved) {
            // 화면이 그냥 닫히면 거부로 처리한다(동의로 새지 않게).
            resolved = true;
            Security.resolveConfirm(confirmId, false);
        }
        super.onDestroy();
    }
}
