package com.binu.nyangson;

import java.io.UnsupportedEncodingException;
import java.net.URLDecoder;
import java.util.regex.Matcher;
import java.util.regex.Pattern;

/**
 * 한 번에 페어링: URL과 6자리 코드를 따로 입력하지 않는다.
 * 아래 중 아무거나 통째로 붙여넣거나, 링크를 탭하면 된다.
 *   nyangson://pair?relay=https%3A%2F%2Frelay.example.com&code=123456
 *   https://relay.example.com/phone-relay/pair?code=123456
 *   (채팅 문장 통째로) 릴레이 https://relay.example.com 코드 123456
 */
final class PairingLink {
    static final class Parsed {
        final String relayUrl;
        final String code;
        Parsed(String relayUrl, String code) {
            this.relayUrl = relayUrl;
            this.code = code;
        }
    }

    private static final Pattern URL_RE =
            Pattern.compile("https?://[^\\s\"'<>]+");
    private static final Pattern CODE_RE =
            Pattern.compile("(?<!\\d)(\\d{6})(?!\\d)");
    private static final Pattern QUERY_CODE_RE =
            Pattern.compile("[?&]code=(\\d{6})(?:&|$)");
    private static final Pattern QUERY_RELAY_RE =
            Pattern.compile("[?&]relay=([^&\\s]+)");

    private PairingLink() {}

    /** 파싱 실패 시 null. relay가 없으면 code만으로도 반환한다(저장된 URL 재사용용). */
    static Parsed parse(String raw) {
        if (raw == null) return null;
        String text = raw.trim();
        if (text.isEmpty()) return null;

        String relay = null;
        String code = null;

        Matcher rm = QUERY_RELAY_RE.matcher(text);
        if (rm.find()) relay = decode(rm.group(1));
        Matcher cm = QUERY_CODE_RE.matcher(text);
        if (cm.find()) code = cm.group(1);

        if (relay == null) {
            Matcher um = URL_RE.matcher(text);
            if (um.find()) {
                relay = stripTrailing(um.group());
                // https://host/phone-relay/pair?code=... 형태면 /pair 꼬리를 떼어 릴레이 주소로.
                int q = relay.indexOf('?');
                if (q >= 0) relay = relay.substring(0, q);
                if (relay.endsWith("/pair")) relay = relay.substring(0, relay.length() - 5);
            }
        }
        if (code == null) {
            // URL 안 숫자를 코드로 오인하지 않게 URL을 지운 뒤 찾는다.
            String withoutUrl = URL_RE.matcher(text).replaceAll(" ");
            Matcher dm = CODE_RE.matcher(withoutUrl);
            if (dm.find()) code = dm.group(1);
        }
        if (code == null && relay == null) return null;
        if (relay != null) relay = stripTrailing(relay.trim());
        return new Parsed(relay, code);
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
