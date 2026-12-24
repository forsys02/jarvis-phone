package com.binu.nyangson;

/**
 * ChaCha20-Poly1305 AEAD 순수 Java 구현 (RFC 8439).
 * minSdk 26이라 Cipher "ChaCha20-Poly1305"(API 28+)에 의존하지 않는다.
 * 암호문 형식은 ct || tag(16바이트) — 릴레이(Python) 쪽 봉투와 같다.
 * selfTest()는 RFC 8439 §2.8.2/A.5 벡터로 자체 검증한다.
 */
final class ChaChaPoly {
    private ChaChaPoly() {}

    /** key 32바이트, nonce 12바이트. 반환: ciphertext || poly1305 tag. */
    static byte[] encrypt(byte[] key, byte[] nonce, byte[] aad, byte[] plaintext) {
        checkKeyNonce(key, nonce);
        byte[] polyKey = chachaBlock(key, nonce, 0);
        byte[] ct = chachaXor(key, nonce, 1, plaintext);
        byte[] tag = poly1305Tag(polyKey, aad, ct);
        byte[] out = new byte[ct.length + 16];
        System.arraycopy(ct, 0, out, 0, ct.length);
        System.arraycopy(tag, 0, out, ct.length, 16);
        return out;
    }

    /** ct||tag 복호화. 태그 불일치면 SecurityException. */
    static byte[] decrypt(byte[] key, byte[] nonce, byte[] aad, byte[] ctAndTag) {
        checkKeyNonce(key, nonce);
        if (ctAndTag == null || ctAndTag.length < 16) {
            throw new SecurityException("e2e_ciphertext_too_short");
        }
        int ctLen = ctAndTag.length - 16;
        byte[] ct = new byte[ctLen];
        System.arraycopy(ctAndTag, 0, ct, 0, ctLen);
        byte[] polyKey = chachaBlock(key, nonce, 0);
        byte[] expected = poly1305Tag(polyKey, aad, ct);
        int diff = 0;
        for (int i = 0; i < 16; i++) {
            diff |= expected[i] ^ ctAndTag[ctLen + i];
        }
        if (diff != 0) throw new SecurityException("e2e_tag_mismatch");
        return chachaXor(key, nonce, 1, ct);
    }

    private static void checkKeyNonce(byte[] key, byte[] nonce) {
        if (key == null || key.length != 32) {
            throw new IllegalArgumentException("e2e_key_must_be_32_bytes");
        }
        if (nonce == null || nonce.length != 12) {
            throw new IllegalArgumentException("e2e_nonce_must_be_12_bytes");
        }
    }

    // ---- ChaCha20 core (RFC 8439 §2.3) --------------------------------

    private static int load32(byte[] b, int off) {
        return (b[off] & 0xff) | ((b[off + 1] & 0xff) << 8)
                | ((b[off + 2] & 0xff) << 16) | ((b[off + 3] & 0xff) << 24);
    }

    private static void store32(byte[] b, int off, int v) {
        b[off] = (byte) v;
        b[off + 1] = (byte) (v >>> 8);
        b[off + 2] = (byte) (v >>> 16);
        b[off + 3] = (byte) (v >>> 24);
    }

    private static int rotl(int v, int n) {
        return (v << n) | (v >>> (32 - n));
    }

    private static void quarterRound(int[] s, int a, int b, int c, int d) {
        s[a] += s[b]; s[d] = rotl(s[d] ^ s[a], 16);
        s[c] += s[d]; s[b] = rotl(s[b] ^ s[c], 12);
        s[a] += s[b]; s[d] = rotl(s[d] ^ s[a], 8);
        s[c] += s[d]; s[b] = rotl(s[b] ^ s[c], 7);
    }

    /** ChaCha20 블록 64바이트 (counter 지정). */
    private static byte[] chachaBlock(byte[] key, byte[] nonce, int counter) {
        int[] state = new int[16];
        state[0] = 0x61707865; // "expa"
        state[1] = 0x3320646e; // "nd 3"
        state[2] = 0x79622d32; // "2-by"
        state[3] = 0x6b206574; // "te k"
        for (int i = 0; i < 8; i++) state[4 + i] = load32(key, i * 4);
        state[12] = counter;
        for (int i = 0; i < 3; i++) state[13 + i] = load32(nonce, i * 4);
        int[] work = state.clone();
        for (int round = 0; round < 10; round++) {
            quarterRound(work, 0, 4, 8, 12);
            quarterRound(work, 1, 5, 9, 13);
            quarterRound(work, 2, 6, 10, 14);
            quarterRound(work, 3, 7, 11, 15);
            quarterRound(work, 0, 5, 10, 15);
            quarterRound(work, 1, 6, 11, 12);
            quarterRound(work, 2, 7, 8, 13);
            quarterRound(work, 3, 4, 9, 14);
        }
        byte[] out = new byte[64];
        for (int i = 0; i < 16; i++) store32(out, i * 4, work[i] + state[i]);
        return out;
    }

    private static byte[] chachaXor(byte[] key, byte[] nonce, int counter,
                                    byte[] data) {
        byte[] out = new byte[data.length];
        int offset = 0;
        int ctr = counter;
        while (offset < data.length) {
            byte[] block = chachaBlock(key, nonce, ctr++);
            int n = Math.min(64, data.length - offset);
            for (int i = 0; i < n; i++) out[offset + i] = (byte) (data[offset + i] ^ block[i]);
            offset += n;
        }
        return out;
    }

    // ---- Poly1305 (RFC 8439 §2.5, 26비트 limb) ------------------------

    private static byte[] poly1305Tag(byte[] polyKey, byte[] aad, byte[] ct) {
        // mac_data = aad || pad16 || ct || pad16 || len(aad)64le || len(ct)64le
        int aadLen = aad == null ? 0 : aad.length;
        int total = aadLen + pad16(aadLen) + ct.length + pad16(ct.length) + 16;
        byte[] mac = new byte[total];
        int pos = 0;
        if (aadLen > 0) {
            System.arraycopy(aad, 0, mac, 0, aadLen);
            pos += aadLen + pad16(aadLen);
        }
        System.arraycopy(ct, 0, mac, pos, ct.length);
        pos += ct.length + pad16(ct.length);
        store64le(mac, pos, aadLen);
        store64le(mac, pos + 8, ct.length);
        return poly1305(polyKey, mac);
    }

    private static int pad16(int len) {
        return (16 - (len % 16)) % 16;
    }

    private static void store64le(byte[] b, int off, long v) {
        for (int i = 0; i < 8; i++) b[off + i] = (byte) (v >>> (8 * i));
    }

    private static byte[] poly1305(byte[] key, byte[] msg) {
        // r = le128(key[0..16]) & 0x0ffffffc0ffffffc0ffffffc0fffffff
        long t0 = load32(key, 0) & 0xffffffffL;
        long t1 = load32(key, 4) & 0xffffffffL;
        long t2 = load32(key, 8) & 0xffffffffL;
        long t3 = load32(key, 12) & 0xffffffffL;
        long r0 = t0 & 0x3ffffffL;
        long r1 = ((t0 >>> 26) | (t1 << 6)) & 0x3ffff03L;
        long r2 = ((t1 >>> 20) | (t2 << 12)) & 0x3ffc0ffL;
        long r3 = ((t2 >>> 14) | (t3 << 18)) & 0x3f03fffL;
        long r4 = (t3 >>> 8) & 0x00fffffL;
        long s1 = r1 * 5, s2 = r2 * 5, s3 = r3 * 5, s4 = r4 * 5;

        long h0 = 0, h1 = 0, h2 = 0, h3 = 0, h4 = 0;
        int offset = 0;
        while (offset < msg.length) {
            int blockLen = Math.min(16, msg.length - offset);
            byte[] block = new byte[17];
            System.arraycopy(msg, offset, block, 0, blockLen);
            block[blockLen] = 1; // 2^(8*blockLen) 항
            long b0 = load32(block, 0) & 0xffffffffL;
            long b1 = load32(block, 4) & 0xffffffffL;
            long b2 = load32(block, 8) & 0xffffffffL;
            long b3 = load32(block, 12) & 0xffffffffL;
            h0 += b0 & 0x3ffffffL;
            h1 += ((b0 >>> 26) | (b1 << 6)) & 0x3ffffffL;
            h2 += ((b1 >>> 20) | (b2 << 12)) & 0x3ffffffL;
            h3 += ((b2 >>> 14) | (b3 << 18)) & 0x3ffffffL;
            h4 += ((b3 >>> 8) & 0x3ffffffL)
                    + ((block[16] & 0xffL) << 24);
            // h *= r (mod 2^130-5)
            long d0 = h0 * r0 + h1 * s4 + h2 * s3 + h3 * s2 + h4 * s1;
            long d1 = h0 * r1 + h1 * r0 + h2 * s4 + h3 * s3 + h4 * s2;
            long d2 = h0 * r2 + h1 * r1 + h2 * r0 + h3 * s4 + h4 * s3;
            long d3 = h0 * r3 + h1 * r2 + h2 * r1 + h3 * r0 + h4 * s4;
            long d4 = h0 * r4 + h1 * r3 + h2 * r2 + h3 * r1 + h4 * r0;
            long c;
            c = d0 >>> 26; h0 = d0 & 0x3ffffffL;
            d1 += c; c = d1 >>> 26; h1 = d1 & 0x3ffffffL;
            d2 += c; c = d2 >>> 26; h2 = d2 & 0x3ffffffL;
            d3 += c; c = d3 >>> 26; h3 = d3 & 0x3ffffffL;
            d4 += c; c = d4 >>> 26; h4 = d4 & 0x3ffffffL;
            h0 += c * 5; c = h0 >>> 26; h0 &= 0x3ffffffL;
            h1 += c;
            offset += blockLen;
        }
        // 완전 축소 + h mod p 선택
        long c;
        c = h1 >>> 26; h1 &= 0x3ffffffL; h2 += c;
        c = h2 >>> 26; h2 &= 0x3ffffffL; h3 += c;
        c = h3 >>> 26; h3 &= 0x3ffffffL; h4 += c;
        c = h4 >>> 26; h4 &= 0x3ffffffL; h0 += c * 5;
        c = h0 >>> 26; h0 &= 0x3ffffffL; h1 += c;
        // g = h + 5 - 2^130; h >= p이면 g를 고른다
        long g0 = h0 + 5; c = g0 >>> 26; g0 &= 0x3ffffffL;
        long g1 = h1 + c; c = g1 >>> 26; g1 &= 0x3ffffffL;
        long g2 = h2 + c; c = g2 >>> 26; g2 &= 0x3ffffffL;
        long g3 = h3 + c; c = g3 >>> 26; g3 &= 0x3ffffffL;
        long g4 = h4 + c - (1L << 26);
        // g4 음수면 h < p (mask=0), 아니면 g 선택 (mask=all1)
        long mask = (g4 >> 63) ^ -1L; // g4>=0 -> -1, g4<0 -> 0
        long nmask = ~mask;
        h0 = (h0 & nmask) | (g0 & mask);
        h1 = (h1 & nmask) | (g1 & mask);
        h2 = (h2 & nmask) | (g2 & mask);
        h3 = (h3 & nmask) | (g3 & mask);
        h4 = (h4 & nmask) | (g4 & mask);
        // h를 32비트 워드로 직렬화 후 s = key[16..32] 더하기
        long f0 = h0 | (h1 << 26);
        long f1 = (h1 >>> 6) | (h2 << 20);
        long f2 = (h2 >>> 12) | (h3 << 14);
        long f3 = (h3 >>> 18) | (h4 << 8);
        byte[] tag = new byte[16];
        long acc = (f0 & 0xffffffffL) + (load32(key, 16) & 0xffffffffL);
        store32(tag, 0, (int) acc);
        acc = (f1 & 0xffffffffL) + (load32(key, 20) & 0xffffffffL) + (acc >>> 32);
        store32(tag, 4, (int) acc);
        acc = (f2 & 0xffffffffL) + (load32(key, 24) & 0xffffffffL) + (acc >>> 32);
        store32(tag, 8, (int) acc);
        acc = (f3 & 0xffffffffL) + (load32(key, 28) & 0xffffffffL) + (acc >>> 32);
        store32(tag, 12, (int) acc);
        return tag;
    }

    // ---- 자체 검증 (RFC 8439 §2.8.2) ----------------------------------

    /** 벡터 통과 시 true. 단위 확인: JVM에서 main 없이 호출해 검사한다. */
    static boolean selfTest() {
        byte[] key = hex("808182838485868788898a8b8c8d8e8f"
                + "909192939495969798999a9b9c9d9e9f");
        byte[] nonce = hex("070000004041424344454647");
        byte[] aad = hex("50515253c0c1c2c3c4c5c6c7");
        byte[] pt = ("Ladies and Gentlemen of the class of '99: If I could "
                + "offer you only one tip for the future, sunscreen would be it.")
                .getBytes(java.nio.charset.StandardCharsets.US_ASCII);
        byte[] expected = hex("d31a8d34648e60db7b86afbc53ef7ec2"
                + "a4aded51296e08fea9e2b5a736ee62d6"
                + "3dbea45e8ca9671282fafb69da92728b"
                + "1a71de0a9e060b2905d6a5b67ecd3b36"
                + "92ddbd7f2d778b8c9803aee328091b58"
                + "fab324e4fad675945585808b4831d7bc"
                + "3ff4def08e4b7a9de576d26586cec64b"
                + "6116" + "1ae10b594f09e26a7e902ecbd0600691");
        byte[] got = encrypt(key, nonce, aad, pt);
        if (!java.util.Arrays.equals(got, expected)) return false;
        byte[] back = decrypt(key, nonce, aad, got);
        if (!java.util.Arrays.equals(back, pt)) return false;
        // 태그 변조 거부
        got[got.length - 1] ^= 1;
        try {
            decrypt(key, nonce, aad, got);
            return false;
        } catch (SecurityException expectedFailure) {
            return true;
        }
    }

    private static byte[] hex(String s) {
        byte[] out = new byte[s.length() / 2];
        for (int i = 0; i < out.length; i++) {
            out[i] = (byte) Integer.parseInt(s.substring(i * 2, i * 2 + 2), 16);
        }
        return out;
    }
}
