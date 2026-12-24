package com.binu.nyangson;

import android.app.Activity;
import android.os.Bundle;
import android.os.Handler;
import android.os.Looper;
import android.view.ViewGroup;
import android.widget.Button;
import android.widget.LinearLayout;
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
    private final Handler handler = new Handler(Looper.getMainLooper());
    private final Runnable timeout = () -> finishWith(false);

    @Override
    protected void onCreate(Bundle savedInstanceState) {
        super.onCreate(savedInstanceState);
        // 잠금 화면 위에도 띄운다(루틴 예약 실행 확인 등). 동의/거부는
        // 잠금 해제 없이 누를 수 있지만 액션 종류만 보여준다.
        getWindow().addFlags(
                android.view.WindowManager.LayoutParams.FLAG_SHOW_WHEN_LOCKED
                        | android.view.WindowManager.LayoutParams.FLAG_TURN_SCREEN_ON
                        | android.view.WindowManager.LayoutParams.FLAG_KEEP_SCREEN_ON);
        confirmId = getIntent().getStringExtra(EXTRA_ID);
        String actions = getIntent().getStringExtra(EXTRA_ACTIONS);
        String source = getIntent().getStringExtra(EXTRA_SOURCE);

        LinearLayout root = new LinearLayout(this);
        root.setOrientation(LinearLayout.VERTICAL);
        int pad = (int) (24 * getResources().getDisplayMetrics().density);
        root.setPadding(pad, pad, pad, pad);

        TextView title = new TextView(this);
        title.setText("민감 작업 확인");
        title.setTextSize(20);
        root.addView(title);

        TextView body = new TextView(this);
        body.setTextSize(16);
        body.setPadding(0, pad / 2, 0, pad / 2);
        body.setText("Muse가 아래 민감 작업을 실행하려고 해요.\n\n"
                + (actions == null ? "" : actions)
                + (source == null || source.isEmpty() ? "" : "\n\n출처: " + source)
                + "\n\n입력값·파일 내용은 표시하지 않아요. "
                + "본인이 시킨 작업이 맞을 때만 동의하세요. "
                + "30초 안에 답이 없으면 자동으로 거부돼요.");
        root.addView(body);

        Button approve = new Button(this);
        approve.setText("동의하고 실행");
        approve.setLayoutParams(new LinearLayout.LayoutParams(
                ViewGroup.LayoutParams.MATCH_PARENT,
                ViewGroup.LayoutParams.WRAP_CONTENT));
        approve.setOnClickListener(v -> finishWith(true));
        root.addView(approve);

        Button reject = new Button(this);
        reject.setText("거부");
        reject.setLayoutParams(new LinearLayout.LayoutParams(
                ViewGroup.LayoutParams.MATCH_PARENT,
                ViewGroup.LayoutParams.WRAP_CONTENT));
        reject.setOnClickListener(v -> finishWith(false));
        root.addView(reject);

        setContentView(root);
        handler.postDelayed(timeout, Security.CONFIRM_TIMEOUT_MS);
    }

    private void finishWith(boolean approved) {
        if (resolved) return;
        resolved = true;
        handler.removeCallbacks(timeout);
        Security.resolveConfirm(confirmId, approved);
        finish();
    }

    @Override
    protected void onDestroy() {
        handler.removeCallbacks(timeout);
        if (!resolved) {
            // 화면이 그냥 닫히면 거부로 처리한다(동의로 새지 않게).
            resolved = true;
            Security.resolveConfirm(confirmId, false);
        }
        super.onDestroy();
    }
}
