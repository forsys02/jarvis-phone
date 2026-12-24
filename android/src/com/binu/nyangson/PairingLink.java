package com.binu.nyangson;

import java.io.UnsupportedEncodingException;
import java.net.URI;
import java.net.URLDecoder;
import java.util.Locale;
import java.util.regex.Matcher;
import java.util.regex.Pattern;

/**
 * 한 번에 페어링: URL과 코드(8자리, 옛 6자리도 허용)를 따로 입력하지 않는다.
 * 아래 중 아무거나 통째로 붙여넣거나, 링크를 탭하면 된다.
 *   nyangson://pair?relay=https%3A%2F%2Frelay.example.com&code=123456
 *       &rendezvous=https%3A%2F%2Fexample.github.io%2Frendezvous.json (선택)
 *   nyangson://rendezvous?pointer=https%3A%2F%2F... (이미 페어링된 폰에
 *       랑데부 자동 재연결만 켜기, 재페어링 없음)
 *   https://relay.example.com/phone-relay/pair?code=123456
 *   (채팅 문장 통째로) 릴레이 https://relay.example.com 코드 123456
 *
 * 릴레이·랑데부 주소는 https만 받는다. http 주소가 들어오면 조용히
 * 저장된 주소로 대체하지 않고 insecure 플래그를 세워 호출자가 명시적으로
 * 거부하게 한다. 폰이 닿는 릴레이는 터널/고정 주소라 항상 https이고,
 * http://127.0.0.1 같은 로컬 주소는 VM 쪽 내부 주소라 폰 페어링에
 * 쓸 일이 없어 로컬 개발 예외를 두지 않는다.
 */
final class PairingLink {
    static final class Parsed {
        final String relayUrl;
        final String code;
        final String rendezvousUrl;
        /** http 등 https가 아닌 릴레이 주소가 링크에 있었다. */
        final boolean insecureRelay;
        /** http 등 https가 아닌 랑데부 주소가 링크에 있었다. */
        final boolean insecureRendezvous;
        /** 일회성 E2E claim 비밀(&s=). 저장하지 않고 claim 복호화에만 쓴다. */
        final String claimSecret;
        Parsed(String relayUrl, String code) {
            this(relayUrl, code, null, false, false);
        }
        Parsed(String relayUrl, String code, String rendezvousUrl) {
            this(relayUrl, code, rendezvousUrl, false, false);
        }
        Parsed(String relayUrl, String code, String rendezvousUrl,
               boolean insecureRelay, boolean insecureRendezvous) {
            this(relayUrl, code, rendezvousUrl, insecureRelay,
                    insecureRendezvous, null);
        }
        Parsed(String relayUrl, String code, String rendezvousUrl,
               boolean insecureRelay, boolean insecureRendezvous,
               String claimSecret) {
            this.relayUrl = relayUrl;
            this.code = code;
            this.rendezvousUrl = rendezvousUrl;
            this.insecureRelay = insecureRelay;
            this.insecureRendezvous = insecureRendezvous;
            this.claimSecret = claimSecret;
        }
    }

    private static final Pattern URL_RE =
            Pattern.compile("(?i)https?://[^\\s\"'<>]+");
    private static final Pattern CODE_RE =
            Pattern.compile("(?<!\\d)(\\d{6,8})(?!\\d)");
    private static final Pattern QUERY_CODE_RE =
            Pattern.compile("[?&]code=(\\d{6,8})(?:&|$)");
    private static final Pattern QUERY_RELAY_RE =
            Pattern.compile("[?&]relay=([^&\\s]+)");
    private static final Pattern QUERY_RENDEZVOUS_RE =
            Pattern.compile("[?&](?:rendezvous|pointer)=([^&\\s]+)");
    private static final Pattern QUERY_SECRET_RE =
            Pattern.compile("[?&]s=([^&\\s]+)");

    private PairingLink() {}

    /**
     * 플레이스홀더(example.com 등) 호스트인가. 릴레이·감독자 쪽
     * _PLACEHOLDER_SUFFIXES와 같은 목록이다. 예시 주소를 실제 주소로
     * 취급해 페어링 코드·기기 토큰을 보내거나 연결을 시도하지 않는다.
     */
    static boolean isPlaceholderHost(String host) {
        if (host == null) return false;
        String h = host.trim().toLowerCase(Locale.ROOT);
        while (h.endsWith(".")) h = h.substring(0, h.length() - 1);
        return h.equals("example.com") || h.equals("example.net")
                || h.equals("example.org")
                || h.endsWith(".example.com") || h.endsWith(".example.net")
                || h.endsWith(".example.org") || h.endsWith(".example")
                || h.endsWith(".invalid") || h.endsWith(".test");
    }

    /**
     * https + 호스트 있음 + userinfo 없음 + 플레이스홀더 아님일 때만 true.
     * userinfo(https://user@host)는 호스트를 눈속임할 수 있어 거부한다.
     * 이 함수가 릴레이·랑데부 주소의 중앙 검증이라, 여기서 막으면
     * 페어링·저장·폴링·비콘 갈아타기가 전부 예시 주소를 거부한다.
     */
    static boolean isHttpsUrl(String url) {
        if (url == null) return false;
        try {
            URI uri = new URI(url.trim());
            return "https".equalsIgnoreCase(uri.getScheme())
                    && uri.getHost() != null && !uri.getHost().isEmpty()
                    && uri.getUserInfo() == null
                    && !isPlaceholderHost(uri.getHost());
        } catch (Exception e) {
            return false;
        }
    }

    /** 확인 다이얼로그에 보여줄 호스트(포트 포함). 못 읽으면 주소 원문. */
    static String hostOf(String url) {
        if (url == null) return "";
        try {
            URI uri = new URI(url.trim());
            String host = uri.getHost();
            if (host == null || host.isEmpty()) return url.trim();
            return uri.getPort() > 0 ? host + ":" + uri.getPort() : host;
        } catch (Exception e) {
            return url.trim();
        }
    }

    /** 파싱 실패 시 null. relay가 없으면 code만으로도 반환한다(저장된 URL 재사용용). */
    static Parsed parse(String raw) {
        if (raw == null) return null;
        String text = raw.trim();
        if (text.isEmpty()) return null;

        String relay = null;
        String code = null;

        String rendezvous = null;
        Matcher vm = QUERY_RENDEZVOUS_RE.matcher(text);
        if (vm.find()) rendezvous = stripTrailing(decode(vm.group(1)).trim());
        Matcher rm = QUERY_RELAY_RE.matcher(text);
        if (rm.find()) relay = decode(rm.group(1));
        Matcher cm = QUERY_CODE_RE.matcher(text);
        if (cm.find()) code = cm.group(1);
        String claimSecret = null;
        Matcher sm = QUERY_SECRET_RE.matcher(text);
        if (sm.find()) {
            claimSecret = stripTrailing(decode(sm.group(1)).trim());
            if (claimSecret.isEmpty()) claimSecret = null;
        }

        if (relay == null) {
            // 문장 속 주소들 중 https를 우선한다. http만 있으면 그대로
            // 잡아 insecure로 거부한다(저장된 주소로 조용히 대체 금지).
            Matcher um = URL_RE.matcher(text);
            String firstHttp = null;
            while (um.find()) {
                String candidate = stripTrailing(um.group());
                int q = candidate.indexOf('?');
                if (q >= 0) candidate = candidate.substring(0, q);
                // https://host/phone-relay/pair?code=... 형태면 /pair 꼬리를 떼어 릴레이 주소로.
                if (candidate.toLowerCase(Locale.ROOT).endsWith("/pair")) {
                    candidate = candidate.substring(0, candidate.length() - 5);
                }
                if (isHttpsUrl(candidate)) {
                    relay = candidate;
                    break;
                }
                if (firstHttp == null) firstHttp = candidate;
            }
            if (relay == null) relay = firstHttp;
        }
        if (code == null) {
            // URL 안 숫자를 코드로 오인하지 않게 URL을 지운 뒤 찾는다.
            String withoutUrl = URL_RE.matcher(text).replaceAll(" ");
            Matcher dm = CODE_RE.matcher(withoutUrl);
            if (dm.find()) code = dm.group(1);
        }
        if (code == null && relay == null && rendezvous == null) return null;
        if (relay != null) relay = stripTrailing(relay.trim());
        boolean insecureRelay = relay != null && !relay.isEmpty()
                && !isHttpsUrl(relay);
        boolean insecureRendezvous = rendezvous != null && !rendezvous.isEmpty()
                && !isHttpsUrl(rendezvous);
        return new Parsed(relay, code, rendezvous,
                insecureRelay, insecureRendezvous, claimSecret);
    }

    private static String stripTrailing(String s) {
        while (!s.isEmpty() && ".,)]}>\"'".indexOf(s.charAt(s.length() - 1)) >= 0) {
            s = s.substring(0, s.length() - 1);
        }
        return s;
    }

    private static String decode(String s) {
        try {
            return URLDecoder.decode(s, "UTF-8");
        } catch (UnsupportedEncodingException | IllegalArgumentException e) {
            return s;
        }
    }
}
