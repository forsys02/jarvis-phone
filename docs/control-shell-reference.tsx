// 냥손 관제 껍데기 참조 구현 (얇은 껍데기, 2026-12-24 빈 화면 버그 수정)
//
// 왜 iframe이 아닌가: Muse Space 웹뷰에서 blob URL iframe 본문이
// 렌더링되지 않아 껍데기 하단바만 보이고 본문이 빈 화면이 되는
// 실측(2026-12-24 레드미)이 있었다. 그래서 껍데기는 iframe/postMessage를
// 쓰지 않는다. 릴레이 내장 UI HTML을 받아 같은 문서에 직접 넣고,
// 정적 카드가 스크립트 실행 전에 먼저 보이게 하며, 스크립트는
// blob URL <script>로 실행한다. 버튼 동작은 window 브리지 함수로
// 껍데기 백엔드에 직접 닿는다.
//
// 이 파일은 docs/control-shell-backend-reference.ts(백엔드)와 한 세트다.
// MANIFEST control_shell_sha256/control_backend_sha256 해시를 검증한 뒤
// 그대로 복사해 쓰고 어댑터 지점만 연결한다. 백엔드 손구현·상태 미러·
// 캐시 금지: 상태는 항상 백엔드가 토큰 파일을 매번 새로 읽어
// 127.0.0.1 로컬 릴레이에 라이브 조회한 값만 쓴다(프레시 라이브 체크).
//
// 껍데기 백엔드가 제공해야 하는 것 (관리자 토큰은 백엔드만 읽는다):
//   getControlUi(): Promise<{ html: string, ui_version: string }>
//     -> GET http://127.0.0.1:8787/control/ui  (Authorization: Bearer <admin-token>)
//   controlAction(action, payload): Promise<any>
//     -> POST http://127.0.0.1:8787/control/action {action, payload}
//        action 허용목록: state/pair_new/pairs_cleanup/
//        autoupdate_check/rendezvous_publish/media_* (릴레이도 다시 검증한다)
//   getKeepaliveStatus(): Promise<{ installed: boolean,
//     enabled?: boolean, every?: string } | null>
//     -> 백엔드가 크론 정의 사본(~/workspace/cron.d,
//        ~/workspace/goals/*/crons, ~/workspace/system-cron.d 아래
//        nyangson-keepalive__*.md frontmatter id·enabled·every=1m)을
//        읽어 값으로 돌려준다. 정의 파일은 읽기 전용 사본이라 파일
//        쓰기로 크론을 만들 수 없고, 생성은 Muse만 한다.
//   테마 저장/복원은 껍데기 상태로 한다.
//
// 릴레이가 죽어 UI를 못 받으면 확인 실패로만 끝내지 않는다. 껍데기는
// "keepalive 크론 설치했나요?"라고 묻고, 백엔드가 확인한 설치 상태와
// Muse에게 그대로 보낼 설치 복사 문구·복사 버튼을 함께 띄운다.
// 릴레이가 살아 있어도 크론이 없거나 꺼져 있으면 같은 안내를 펼친다.
//
// 이 파일의 렌더링 절차를 그대로 쓰고, 백엔드 함수 이름만 공간의
// 액션 이름에 맞게 바꿔라. 절차를 임의로 바꾸면 빈 화면이 재발한다.

import { useEffect, useRef, useState } from "react";

type KeepaliveStatus = {
  installed: boolean;
  enabled?: boolean;
  every?: string;
} | null;

type Props = {
  getControlUi: () => Promise<{ html: string; ui_version: string }>;
  controlAction: (action: string, payload: unknown) => Promise<unknown>;
  // 백엔드가 크론 정의 사본을 읽어 설치 상태를 값으로 돌려준다.
  // 없으면 null. 껍데기는 이 값으로 설치 여부를 묻고 안내한다.
  getKeepaliveStatus?: () => Promise<KeepaliveStatus>;
  initialTheme: "light" | "dark";
  onThemeChange: (theme: "light" | "dark") => void;
  shellVersion: string;
};

// 릴레이 사망 시 사용자에게 묻고 Muse에게 그대로 보내게 하는 설치 문구.
const KEEPALIVE_INSTALL_TEXT =
  "냥손 릴레이가 죽어 있어. 먼저 keepalive 크론 nyangson-keepalive" +
  "(Muse 런타임 예약 작업, 1분마다)가 설치돼 있는지 크론 목록으로 확인해줘. " +
  "없거나 꺼져 있거나 본문이 무거우면 가벼운 본문으로 설치/교체해줘: " +
  "python3 ~/.config/nyangson/keepalive.py 한 줄만 실행, 종료 코드 0이면 " +
  "조용히 종료, 1이면 reason 한 줄만 보고. keepalive.py가 없으면 고정 출처에서 " +
  "keepalive.py와 bootstrap_relay.py를 ~/.config/nyangson/에 내려받아 서명 " +
  "MANIFEST keepalive_sha256·bootstrap_sha256와 일치할 때만 두고 실행해줘. " +
  "매분 다운로드·해시 검증·토큰 조회는 하지 마. OS crontab이나 " +
  "tunnel_supervisor.py install-cron으로 대신하지 마. 릴레이도 지금 복구하고, " +
  "복구 후 health 값과 크론 id·주기·enabled를 값으로 보고해줘.";

declare global {
  interface Window {
    __nyangsonControlBridge?: (action: string, payload: unknown) => Promise<unknown>;
    __nyangsonThemeChanged?: (theme: "light" | "dark") => void;
    __nyangsonSetTheme?: (theme: "light" | "dark") => void;
    __nyangsonControlReady?: boolean;
  }
}

export function NyangsonControlShell(props: Props) {
  const hostRef = useRef<HTMLDivElement>(null);
  const startedRef = useRef(false);
  const [status, setStatus] = useState<"loading" | "ready" | "failed">("loading");
  const [uiVersion, setUiVersion] = useState<string>("");
  const [keepalive, setKeepalive] = useState<KeepaliveStatus>(null);
  const [keepaliveChecked, setKeepaliveChecked] = useState(false);
  const [copied, setCopied] = useState(false);

  useEffect(() => {
    if (startedRef.current) return; // 재렌더로 UI를 다시 넣지 않는다
    startedRef.current = true;
    let cancelled = false;

    // 크론 설치 상태는 UI 로딩과 따로 확인한다. 릴레이가 죽어 있어도
    // 껍데기 백엔드는 정의 사본을 읽을 수 있어 설치 여부를 값으로 안다.
    if (props.getKeepaliveStatus) {
      props
        .getKeepaliveStatus()
        .then((s) => {
          if (!cancelled) {
            setKeepalive(s);
            setKeepaliveChecked(true);
          }
        })
        .catch(() => {
          if (!cancelled) setKeepaliveChecked(true);
        });
    } else {
      setKeepaliveChecked(true);
    }

    (async () => {
      try {
        const { html, ui_version } = await props.getControlUi();
        if (cancelled || !hostRef.current) return;
        setUiVersion(ui_version || "");

        const doc = new DOMParser().parseFromString(html, "text/html");
        const styleText = doc.querySelector("style")?.textContent || "";
        const scriptText = doc.querySelector("script")?.textContent || "";
        const bodyHtml = doc.body.innerHTML;

        // 1) 정적 카드 먼저: 스크립트가 막혀도 본문이 비지 않는다.
        hostRef.current.innerHTML =
          "<style>" + styleText + "</style>" + bodyHtml;

        // 2) 브리지 함수: UI 스크립트가 postMessage 대신 직접 부른다.
        window.__nyangsonControlBridge = (action, payload) =>
          props.controlAction(action, payload);
        window.__nyangsonThemeChanged = (theme) => props.onThemeChange(theme);

        // 3) 스크립트 실행: 인라인은 CSP에 막히므로 blob URL로 넣는다.
        window.__nyangsonControlReady = false;
        const url = URL.createObjectURL(
          new Blob([scriptText], { type: "text/javascript" }),
        );
        const el = document.createElement("script");
        el.src = url;
        document.body.appendChild(el);

        // 4) 준비 신호 확인: 안 오면 빈 화면이 아니라 실패 카드로 닫는다.
        const deadline = Date.now() + 4000;
        while (Date.now() < deadline) {
          if (window.__nyangsonControlReady) break;
          await new Promise((r) => setTimeout(r, 100));
        }
        URL.revokeObjectURL(url);
        if (cancelled) return;
        if (!window.__nyangsonControlReady) {
          setStatus("failed");
          return;
        }
        window.__nyangsonSetTheme?.(props.initialTheme);
        setStatus("ready");
      } catch {
        if (!cancelled) setStatus("failed");
      }
    })();

    return () => {
      cancelled = true;
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  const keepaliveOk = !!(
    keepalive &&
    keepalive.installed &&
    keepalive.enabled !== false &&
    (!keepalive.every || keepalive.every === "1m")
  );
  const keepaliveLine = !keepaliveChecked
    ? "keepalive 크론 설치 상태를 확인하는 중이에요."
    : keepaliveOk
      ? "keepalive 크론 ✓ 설치돼 있고 켜져 있어요 (1분마다)."
      : keepalive && keepalive.installed
        ? "keepalive 크론이 있지만 꺼져 있거나 주기가 1분이 아니에요."
        : "keepalive 크론이 설치돼 있지 않아요. 릴레이가 죽으면 되살릴 감시가 없어요.";

  const copyInstallText = async () => {
    try {
      await navigator.clipboard.writeText(KEEPALIVE_INSTALL_TEXT);
    } catch {
      const ta = document.createElement("textarea");
      ta.value = KEEPALIVE_INSTALL_TEXT;
      document.body.appendChild(ta);
      ta.select();
      try {
        document.execCommand("copy");
      } catch {
        /* 복사 실패 시 아래 문구를 직접 복사하면 된다 */
      }
      ta.remove();
    }
    setCopied(true);
    setTimeout(() => setCopied(false), 1500);
  };

  // 릴레이 사망/크론 없음 안내: 설치했는지 묻고, 설치 문구를 복사하게 한다.
  const keepaliveNotice = (
    <div style={{ padding: 16 }}>
      <strong>keepalive 크론(nyangson-keepalive, 1분) 설치했나요?</strong>
      <p>{keepaliveLine}</p>
      <p>
        아래 문구를 복사해 Muse에게 그대로 보내면, 크론 설치 확인·설치와
        릴레이 복구를 한 번에 해요.
      </p>
      <code
        style={{
          display: "block",
          whiteSpace: "pre-wrap",
          wordBreak: "break-all",
          fontSize: 12,
          padding: 8,
          margin: "8px 0",
        }}
      >
        {KEEPALIVE_INSTALL_TEXT}
      </code>
      <button type="button" onClick={copyInstallText}>
        {copied ? "✓ 복사됐어요" : "설치 문구 복사"}
      </button>
    </div>
  );

  return (
    <div>
      {status === "loading" && (
        <div style={{ padding: 16 }}>관제 화면을 불러오는 중…</div>
      )}
      {status === "failed" && (
        <div>
          <div style={{ padding: 16 }}>
            <strong>○ 확인 실패 — 릴레이가 멈춰 있어요</strong>
            <p>릴레이 관제 화면을 불러오지 못했어요.</p>
          </div>
          {keepaliveNotice}
        </div>
      )}
      {/* 릴레이는 살아 있어도 크론이 없으면 같은 설치 안내를 펼친다. */}
      {status === "ready" && keepaliveChecked && !keepaliveOk &&
        keepaliveNotice}
      {/* UI 본체(정적 카드 포함)가 여기에 직접 들어간다. iframe 금지. */}
      <div ref={hostRef} />
      <div style={{ padding: "8px 16px", fontSize: 12, opacity: 0.7 }}>
        껍데기 {props.shellVersion}
        {uiVersion ? " · 관제 UI " + uiVersion : ""}
        {keepaliveChecked
          ? keepaliveOk
            ? " · keepalive 크론 ✓"
            : " · keepalive 크론 없음"
          : ""}
        {status === "ready" ? "" : " · 상태 확인 중"}
      </div>
    </div>
  );
}
