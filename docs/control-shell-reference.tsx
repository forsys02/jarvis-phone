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
// 껍데기 백엔드가 제공해야 하는 것 (관리자 토큰은 백엔드만 읽는다):
//   getControlUi(): Promise<{ html: string, ui_version: string }>
//     -> GET http://127.0.0.1:8787/control/ui  (Authorization: Bearer <admin-token>)
//   controlAction(action, payload): Promise<any>
//     -> POST http://127.0.0.1:8787/control/action {action, payload}
//        action 허용목록: state/pair_new/pairs_cleanup/
//        autoupdate_check/rendezvous_publish (릴레이도 다시 검증한다)
//   테마 저장/복원은 껍데기 상태로 한다.
//
// 이 파일의 렌더링 절차를 그대로 쓰고, 백엔드 함수 이름만 공간의
// 액션 이름에 맞게 바꿔라. 절차를 임의로 바꾸면 빈 화면이 재발한다.

import { useEffect, useRef, useState } from "react";

type Props = {
  getControlUi: () => Promise<{ html: string; ui_version: string }>;
  controlAction: (action: string, payload: unknown) => Promise<unknown>;
  initialTheme: "light" | "dark";
  onThemeChange: (theme: "light" | "dark") => void;
  shellVersion: string;
};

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

  useEffect(() => {
    if (startedRef.current) return; // 재렌더로 UI를 다시 넣지 않는다
    startedRef.current = true;
    let cancelled = false;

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

  return (
    <div>
      {status === "loading" && (
        <div style={{ padding: 16 }}>관제 화면을 불러오는 중…</div>
      )}
      {status === "failed" && (
        <div style={{ padding: 16 }}>
          <strong>○ 확인 실패</strong>
          <p>
            릴레이 관제 화면을 불러오지 못했어요. Muse에게
            “냥손 릴레이 복구해줘”라고 말해 주세요.
          </p>
        </div>
      )}
      {/* UI 본체(정적 카드 포함)가 여기에 직접 들어간다. iframe 금지. */}
      <div ref={hostRef} />
      <div style={{ padding: "8px 16px", fontSize: 12, opacity: 0.7 }}>
        껍데기 {props.shellVersion}
        {uiVersion ? " · 관제 UI " + uiVersion : ""}
        {status === "ready" ? "" : " · 상태 확인 중"}
      </div>
    </div>
  );
}
