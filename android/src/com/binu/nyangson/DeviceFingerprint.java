package com.binu.nyangson;

import android.content.Context;
import android.os.Build;
import android.provider.Settings;

import java.nio.charset.StandardCharsets;
import java.security.MessageDigest;

/**
 * 기기 바인딩 지문: ANDROID_ID+모델의 SHA-256 해시만 쓴다.
 * 원문 식별자는 저장·전송·표시하지 않는다. 키 심어진 APK에는 대상
 * 폰의 지문 해시가 함께 심어지고, 다른 폰에서는 해시가 달라 자동
 * 인증이 거부된다(유출된 APK를 딴 폰에 설치해도 바로 인증 안 됨).
 */
final class DeviceFingerprint {
    private DeviceFingerprint() {}

    static String hash(Context c) {
        try {
            String androidId = Settings.Secure.getString(
                    c.getContentResolver(), Settings.Secure.ANDROID_ID);
            if (androidId == null) androidId = "";
            String model = Build.MODEL == null ? "" : Build.MODEL.trim();
            String material = "nyangson-device-v1|" + androidId + "|" + model;
            byte[] digest = MessageDigest.getInstance("SHA-256")
                    .digest(material.getBytes(StandardCharsets.UTF_8));
            StringBuilder sb = new StringBuilder();
            for (byte b : digest) sb.append(String.format("%02x", b));
            return sb.toString();
        } catch (Exception e) {
            return "";
        }
    }

    /** 공간에서 대상 폰을 지정할 때 쓰는 짧은 기기 코드(해시 앞 12자). */
    static String shortCode(Context c) {
        String h = hash(c);
        return h.length() >= 12 ? h.substring(0, 12) : h;
    }
}
