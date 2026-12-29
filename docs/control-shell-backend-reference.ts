// 냥손 관제 껍데기 백엔드 참조 구현 (프레시 라이브 체크 강제)
//
// 이 파일은 docs/control-shell-reference.tsx(프론트)와 한 세트다.
// MANIFEST control_shell_sha256/control_backend_sha256 해시를 검증한 뒤
// 그대로 복사해 쓰고, 아래 어댑터 지점(readTextFile/listCronCopyFiles/
// fetchFn)만 공간 런타임에 맞게 연결한다. 백엔드를 손으로 다시 구현하거나
// 상태 미러/캐시를 만들면 옛 주소·옛 온라인 값을 현재값처럼 보여주는
// 어긋남이 재발하므로 금지한다.
//
// 프레시 규칙:
// - 토큰 없음: 상태/UI/액션은 공간 전용 로컬 관제 포트
//   (127.0.0.1:8788, 터널 미연결)에 라이브 조회한다. 공간 샌드박스는
//   토큰 파일을 못 읽고 토큰은 수시로 바뀌므로 파일 읽기에 의존하지
//   않는다(2026-12-25 실측: 버튼이 폰에 닿지 않음).
// - 공개 터널 주소로 관제 액션을 보내지 않는다.
// - 로컬 조회가 실패하면 상태 파일(relay-state.json)의 주소·시각은
//   "힌트"로만 읽어 로컬 재조회를 한 번 더 시도하고, 그래도 실패하면
//   힌트 나이와 함께 오류를 던진다. 힌트를 상태로 반환하지 않는다.
// - state 응답의 checked_at이 120초보다 낡으면 stale로 거부한다.
// - in-flight 단일비행 가드는 state 조회에만 건다. media_* 같은 액션을
//   "아직 처리 중"으로 거부하면 버튼이 폰에 닿지 않는다(2026-12-25 실측).
// - media_*는 토글이라 멱등이 아니다. 실패 재시도로 두 번 보내면
//   재생→일시정지→재생으로 상쇄되므로 액션은 재시도하지 않는다.
// - 빠른실행(media_*) 실패 표시는 10초 안에 끝나야 한다. 중첩
//   타임아웃은 안쪽일수록 짧게: 릴레이 결과 대기 최대 5초 < 백엔드
//   fetch 6.5초 < UI 8.5초. 각자 늦게 시작하므로 같은 길이면 바깥쪽이
//   먼저 끊겨 거짓 실패가 된다(2026-12-25). 5초를 넘는 느린 실행
//   (재생앱 폴백)은 queued+task_id로 받고 UI가 media_status(릴레이
//   대기 최대 2초)로 폴링해 늦은 결과를 표시한다.

export type NyangsonControlBackendDeps = {
  // 어댑터: 파일 내용을 읽는다. 없으면 null.
  readTextFile: (path: string) => Promise<string | null>;
  // 어댑터: keepalive 크론 정의 사본 파일 경로 목록.
  listCronCopyFiles: () => Promise<string[]>;
  // 어댑터: fetch 구현(기본 전역 fetch).
  fetchFn?: typeof fetch;
  homeDir: string;
  controlPort?: number;
  relayPort?: number; // 옛 이름(관제 포트로 해석)
  nowSeconds?: () => number;
};

const CONTROL_ACTIONS = [
  "state",
  "pair_new",
  "apk_personalized",
  "pc_exe_personalized",
  "pc_exe_chat_request",
  "pc_exe_chat_status",
  "pc_token_register",
  "pc_token_status",
  "pc_token_verify",
  "pc_token_clear",
  "manual_path_get",
  "manual_path_set",
  "pairs_cleanup",
  "autoupdate_check",
  "rendezvous_publish",
  "media_play_pause",
  "media_play",
  "media_pause",
  "media_next",
  "media_previous",
  "media_stop",
  "media_fast_forward",
  "media_rewind",
  "media_volume_up",
  "media_volume_down",
  "media_volume_mute",
  "media_shuffle_all",
  "media_status",
  "quick_screen_off",
  "quick_audio_tts",
] as const;

const STALE_AFTER_SECONDS = 120;
const MEDIA_FETCH_TIMEOUT_MS = 6500;

export function createNyangsonControlBackend(
  deps: NyangsonControlBackendDeps,
) {
  // relayPort(옛 이름, 보통 본 포트 8787)는 무시한다: 관제 액션은
  // 토큰 없는 전용 포트 8788로만 간다. 8787로 가면 개인화 exe/APK가
  // privileged 레인에 막혀 무반응이 된다(2026-12-28 척척이 실측).
  const port = deps.controlPort ?? 8788;
  const fetchFn = deps.fetchFn ?? fetch;
  const now = deps.nowSeconds ?? (() => Date.now() / 1000);
  const configDir = deps.homeDir.replace(/\/$/, "") + "/.config/nyangson";
  const statePath = configDir + "/relay-state.json";

  async function relayFetch(
    path: string,
    init?: RequestInit,
    timeoutMs?: number,
  ) {
    const controller =
      timeoutMs && typeof AbortController !== "undefined"
        ? new AbortController()
        : null;
    const timer = controller
      ? setTimeout(() => controller.abort(), timeoutMs)
      : null;
    let resp: Response;
    try {
      resp = await fetchFn("http://127.0.0.1:" + port + path, {
        ...init,
        signal: controller?.signal,
        headers: {
          ...(init?.headers ?? {}),
          "Content-Type": "application/json",
        },
      });
    } catch (error) {
      if (controller?.signal.aborted) {
        throw new Error("media_timeout_10s");
      }
      throw error;
    } finally {
      if (timer) clearTimeout(timer);
    }
    if (!resp.ok) throw new Error("relay_http_" + resp.status);
    return resp;
  }

  // 로컬 조회 실패 시 상태 파일 힌트를 읽고 로컬 재조회 1회.
  // 힌트(옛 주소)는 반환값에 섞지 않고 오류 정보로만 붙인다.
  async function withFreshRetry<T>(fn: () => Promise<T>): Promise<T> {
    try {
      return await fn();
    } catch (firstError) {
      let hint: { public_url?: string; age_seconds?: number } = {};
      try {
        const raw = await deps.readTextFile(statePath);
        if (raw) {
          const state = JSON.parse(raw);
          hint = {
            public_url: state.public_url,
            age_seconds:
              typeof state.updated_at === "number"
                ? Math.max(0, Math.round(now() - state.updated_at))
                : undefined,
          };
        }
      } catch {
        /* 힌트 읽기 실패는 무시하고 원래 오류를 던진다 */
      }
      try {
        return await fn();
      } catch {
        const err = new Error(
          "relay_live_check_failed: " +
            (firstError instanceof Error ? firstError.message : "unknown") +
            (hint.public_url
              ? " (기록 주소 힌트 " + hint.public_url +
                (hint.age_seconds !== undefined
                  ? ", " + hint.age_seconds + "초 전 기록"
                  : "") +
                " — 현재값 아님)"
              : ""),
        );
        throw err;
      }
    }
  }

  function assertFresh(state: any) {
    const checkedAt = state?.checked_at;
    if (typeof checkedAt !== "number") {
      throw new Error("relay_state_missing_checked_at");
    }
    const age = now() - checkedAt;
    if (age > STALE_AFTER_SECONDS || age < -STALE_AFTER_SECONDS) {
      throw new Error("relay_state_stale_" + Math.round(age) + "s");
    }
    return state;
  }

  return {
    async getControlUi(): Promise<{ html: string; ui_version: string }> {
      return withFreshRetry(async () => {
        const resp = await relayFetch("/control/ui");
        const html = await resp.text();
        const uiVersion =
          resp.headers.get("x-nyangson-ui-version") ?? "";
        return { html, ui_version: uiVersion };
      });
    },

    async controlAction(action: string, payload: unknown) {
      if (!(CONTROL_ACTIONS as readonly string[]).includes(action)) {
        throw new Error("unknown_control_action");
      }
      const run = async () => {
        const resp = await relayFetch(
          "/control/action",
          {
            method: "POST",
            body: JSON.stringify({ action, payload: payload ?? {} }),
          },
          action.startsWith("media_") ? MEDIA_FETCH_TIMEOUT_MS : undefined,
        );
        const result = await resp.json();
        return action === "state" ? assertFresh(result) : result;
      };
      // state만 재시도한다. 액션(특히 media 토글)은 중복 실행 금지.
      return action === "state" ? withFreshRetry(run) : run();
    },

    async getKeepaliveStatus() {
      const files = await deps.listCronCopyFiles();
      for (const path of files) {
        const text = await deps.readTextFile(path);
        if (!text) continue;
        const head = text.slice(0, 2000);
        const field = (name: string) =>
          head.match(new RegExp("^\\s*" + name + ":\\s*(\\S+)", "m"))?.[1];
        if (field("id") !== "nyangson-keepalive") continue;
        return {
          installed: true,
          enabled: field("enabled") !== "false",
          every: field("every"),
        };
      }
      return { installed: false };
    },
  };
}
