package com.binu.nyangson;

import android.content.Context;

import java.io.File;
import java.io.RandomAccessFile;
import java.nio.charset.StandardCharsets;

/**
 * 개인화 APK: 다운로드할 때 APK 서명 블록에 커스텀 ID-값 쌍으로
 * 페어링 링크(nyangson://pair?relay=...&code=...&rendezvous=...&s=...)를
 * 심는다. 서명 블록의 알 수 없는 쌍은 안드로이드가 무시하고 v2/v3 서명
 * 검증도 그대로 통과하므로 재서명 없이 개인화가 된다.
 * 링크에는 1회용 코드·비밀이 들어 있어, 심어진 APK는 다른 사람에게
 * 공유하면 안 되고, 읽은 원문은 화면 입력칸·로그에 노출하지 않는다.
 */
final class EmbeddedPairing {
    static final int PAIR_ID = 0x4e59414e; // "NYAN"
    static final int MAX_VALUE_LENGTH = 2048;
    private static final byte[] MAGIC = "APK Sig Block 42".getBytes(StandardCharsets.US_ASCII);

    private EmbeddedPairing() {}

    /** 자기 APK(sourceDir) 서명 블록에서 내장 페어링 링크를 읽는다. 없으면 "". */
    static String read(Context context) {
        try {
            return read(context.getApplicationInfo().sourceDir);
        } catch (Exception e) {
            return "";
        }
    }

    static String read(String apkPath) {
        if (apkPath == null || apkPath.isEmpty()) return "";
        try (RandomAccessFile raf = new RandomAccessFile(new File(apkPath), "r")) {
            long len = raf.length();
            int tail = (int) Math.min(len, 65557);
            byte[] buf = new byte[tail];
            raf.seek(len - tail);
            raf.readFully(buf);
            int eocd = -1;
            for (int i = tail - 22; i >= 0; i--) {
                if (buf[i] == 0x50 && buf[i + 1] == 0x4b && buf[i + 2] == 0x05 && buf[i + 3] == 0x06) {
                    eocd = i;
                    break;
                }
            }
            if (eocd < 0) return "";
            long cdOffset = u32(buf, eocd + 16);
            if (cdOffset < 24 || cdOffset > len) return "";
            raf.seek(cdOffset - 24);
            byte[] footer = new byte[24];
            raf.readFully(footer);
            for (int i = 0; i < 16; i++) {
                if (footer[8 + i] != MAGIC[i]) return "";
            }
            long blockSize = u64(footer, 0);
            long blockStart = cdOffset - 8 - blockSize;
            if (blockStart < 0) return "";
            long p = blockStart + 8;
            long end = cdOffset - 24;
            while (p + 12 <= end) {
                raf.seek(p);
                byte[] head = new byte[12];
                raf.readFully(head);
                long pairLen = u64(head, 0); // ID(4) + value
                int id = (int) u32(head, 8);
                if (pairLen < 4 || p + 8 + pairLen > end) return "";
                if (id == PAIR_ID) {
                    int vlen = (int) (pairLen - 4);
                    if (vlen < 1 || vlen > MAX_VALUE_LENGTH) return "";
                    byte[] v = new byte[vlen];
                    raf.readFully(v);
                    return new String(v, StandardCharsets.UTF_8).trim();
                }
                p += 8 + pairLen;
            }
            return "";
        } catch (Exception e) {
            return "";
        }
    }

    private static long u32(byte[] b, int off) {
        return (b[off] & 0xffL) | ((b[off + 1] & 0xffL) << 8)
                | ((b[off + 2] & 0xffL) << 16) | ((b[off + 3] & 0xffL) << 24);
    }

    private static long u64(byte[] b, int off) {
        return u32(b, off) | (u32(b, off + 4) << 32);
    }
}
