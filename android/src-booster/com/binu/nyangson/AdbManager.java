package com.binu.nyangson;

import android.content.Context;
import android.content.pm.PackageManager;
import android.os.Build;
import android.provider.Settings;
import android.net.ConnectivityManager;
import android.net.LinkAddress;
import android.net.LinkProperties;
import android.net.Network;
import android.net.NetworkCapabilities;

import org.json.JSONArray;
import org.json.JSONObject;

import java.io.ByteArrayOutputStream;
import java.io.InputStream;
import java.math.BigInteger;
import java.io.File;
import java.io.FileInputStream;
import java.io.FileOutputStream;
import java.security.KeyFactory;
import java.security.KeyPair;
import java.security.KeyPairGenerator;
import java.security.PrivateKey;
import java.security.Signature;
import java.security.cert.Certificate;
import java.security.cert.CertificateFactory;
import java.security.spec.PKCS8EncodedKeySpec;
import java.text.SimpleDateFormat;
import java.util.Date;
import java.util.Locale;
import java.util.TimeZone;
import java.util.concurrent.CountDownLatch;
import java.util.concurrent.TimeUnit;
import java.util.concurrent.atomic.AtomicInteger;
import java.util.regex.Pattern;

import io.github.muntashirakon.adb.AbsAdbConnectionManager;
import io.github.muntashirakon.adb.AdbStream;
import io.github.muntashirakon.adb.android.AdbMdns;

/**
 * page2 A: 내장 ADB 클라이언트 (libadb-android + spake2, 빌드 시 해시 고정 다운로드).
 *
 * 폰 자기 자신의 무선 디버깅 adbd(127.0.0.1)에만 붙는다. 외부 주소로는 절대
 * 연결하지 않는다 — adbd를 인터넷에 여는 통로가 되면 안 된다.
 * 키는 소프트웨어 RSA 2048+자체서명 인증서를 앱 전용 저장소에 보관한다.
 * AndroidKeyStore 추출 불가 키는 libadb TLS 1.3 원시 RSA 연산을 못 해
 * 페어링이 SSL RSA 내부 오류로 실패했다(2026-12-31 실측, Shizuku 방식).
 * 페어링 코드는 저장하지 않는다.
 * 셸은 화이트리스트 명령만 허용하고 셸 메타문자는 거부한다.
 */
final class AdbManager extends AbsAdbConnectionManager {
    private static final String KEY_FILE = "adb_key.pkcs8";
    private static final String CERT_FILE = "adb_cert.der";
    private static final int MAX_OUTPUT = 262144;
    private static AdbManager instance;

    private final Context ctx;
    // 자동 켜기(2026-12-31 사용자 결정): 안 쓸 때는 adbd(무선 디버깅)를
    // 꺼두고, ADB 작업이 들어올 때만 켜서 붙고, 유휴 IDLE_OFF_MS 뒤 끈다.
    // 우리가 켠 경우에만 끈다 — 사람이 켜둔 상태는 건드리지 않는다.
    private static final long IDLE_OFF_MS = 120_000;
    private final android.os.Handler idleHandler =
            new android.os.Handler(android.os.Looper.getMainLooper());
    private volatile boolean autoTurnedOn;
    private volatile long lastUseAt;
    private final Runnable idleOff;

    private AdbManager(Context ctx) {
        this.ctx = ctx.getApplicationContext();
        setHostAddress("127.0.0.1");
        setApi(Build.VERSION.SDK_INT);
        setTimeout(10, TimeUnit.SECONDS);
        idleOff = () -> {
            if (System.currentTimeMillis() - lastUseAt < IDLE_OFF_MS) return;
            if (!autoTurnedOn) return;
            // 5555 고정 모드: 무선디버깅을 끄면 리스너까지 죽을 수 있어
            // 유휴 자동 꺼짐을 건너뛴다(고정 포트가 목적이다).
            if (Booster.fixed5555(this.ctx)) return;
            autoTurnedOn = false;
            disconnectQuietly();
            try { Booster.wirelessDebug(this.ctx, false); } catch (Exception ignored) {}
        };
    }

    static synchronized AdbManager get(Context ctx) {
        if (instance == null) instance = new AdbManager(ctx);
        return instance;
    }

    static boolean connectedNow() {
        return instance != null && instance.isConnected();
    }

    // ---- 키 (소프트웨어 RSA, 앱 전용 저장소) ---------------------------

    private PrivateKey cachedKey;
    private Certificate cachedCert;

    private synchronized void loadOrCreateKey() {
        if (cachedKey != null && cachedCert != null) return;
        try {
            File keyFile = new File(ctx.getFilesDir(), KEY_FILE);
            File certFile = new File(ctx.getFilesDir(), CERT_FILE);
            if (keyFile.isFile() && certFile.isFile()) {
                // 개인키 보관 점검: allowBackup=false + filesDir 비공개에 더해
                // 읽을 때마다 권한을 소유자 전용으로 다시 좁힌다.
                tightenPrivate(keyFile); tightenPrivate(certFile);
                byte[] keyBytes = readAll(keyFile);
                try {
                    cachedKey = KeyFactory.getInstance("RSA")
                            .generatePrivate(new PKCS8EncodedKeySpec(keyBytes));
                } finally {
                    java.util.Arrays.fill(keyBytes, (byte) 0);
                }
                try (FileInputStream in = new FileInputStream(certFile)) {
                    cachedCert = CertificateFactory.getInstance("X.509")
                            .generateCertificate(in);
                }
                return;
            }
            KeyPairGenerator gen = KeyPairGenerator.getInstance("RSA");
            gen.initialize(2048);
            KeyPair pair = gen.generateKeyPair();
            byte[] certDer = selfSignedCert(pair);
            writePrivate(keyFile, pair.getPrivate().getEncoded());
            writePrivate(certFile, certDer);
            cachedKey = pair.getPrivate();
            cachedCert = CertificateFactory.getInstance("X.509")
                    .generateCertificate(new java.io.ByteArrayInputStream(certDer));
        } catch (Exception e) {
            throw new IllegalStateException("adb_key_failed: " + e.getMessage(), e);
        }
    }

    private static byte[] readAll(File f) throws Exception {
        try (FileInputStream in = new FileInputStream(f);
             ByteArrayOutputStream out = new ByteArrayOutputStream()) {
            byte[] buf = new byte[4096];
            int n;
            while ((n = in.read(buf)) >= 0) out.write(buf, 0, n);
            return out.toByteArray();
        }
    }

    private static void tightenPrivate(File f) {
        f.setReadable(false, false); f.setReadable(true, true);
        f.setWritable(false, false); f.setWritable(true, true);
        f.setExecutable(false, false);
    }

    private static void writePrivate(File f, byte[] data) throws Exception {
        try (FileOutputStream out = new FileOutputStream(f)) {
            out.write(data);
        }
        // 앱 전용 저장소(filesDir)는 기본 비공개지만 권한을 명시적으로 좁힌다.
        f.setReadable(false, false);
        f.setReadable(true, true);
        f.setWritable(false, false);
        f.setWritable(true, true);
    }

    // X.509 v1 자체서명 인증서 DER 직접 생성 (BC 전체를 싣지 않기 위함).
    private static byte[] selfSignedCert(KeyPair pair) throws Exception {
        byte[] algId = derSeq(derOidSha256WithRsa(), new byte[]{0x05, 0x00});
        byte[] name = derSeq(derSet(derSeq(
                new byte[]{0x06, 0x03, 0x55, 0x04, 0x03}, // OID 2.5.4.3 CN
                derUtf8("nyangson"))));
        long now = System.currentTimeMillis();
        byte[] validity = derSeq(
                derUtcTime(new Date(now - 86_400_000L)),
                derUtcTime(new Date(now + 30L * 365 * 86_400_000L)));
        byte[] tbs = derSeq(
                derInt(BigInteger.ONE),
                algId,
                name,
                validity,
                name,
                pair.getPublic().getEncoded());
        Signature sig = Signature.getInstance("SHA256withRSA");
        sig.initSign(pair.getPrivate());
        sig.update(tbs);
        byte[] signature = sig.sign();
        ByteArrayOutputStream bit = new ByteArrayOutputStream();
        bit.write(0); // unused bits
        bit.write(signature);
        return derSeq(tbs, algId, derTlv(0x03, bit.toByteArray()));
    }

    private static byte[] derOidSha256WithRsa() {
        // 1.2.840.113549.1.1.11
        return new byte[]{0x06, 0x09, 0x2A, (byte) 0x86, 0x48, (byte) 0x86,
                (byte) 0xF7, 0x0D, 0x01, 0x01, 0x0B};
    }

    private static byte[] derTlv(int tag, byte[] content) throws Exception {
        ByteArrayOutputStream out = new ByteArrayOutputStream();
        out.write(tag);
        int len = content.length;
        if (len < 128) {
            out.write(len);
        } else if (len < 256) {
            out.write(0x81); out.write(len);
        } else {
            out.write(0x82); out.write(len >> 8); out.write(len & 0xFF);
        }
        out.write(content);
        return out.toByteArray();
    }

    private static byte[] derSeq(byte[]... parts) throws Exception {
        ByteArrayOutputStream body = new ByteArrayOutputStream();
        for (byte[] part : parts) body.write(part);
        return derTlv(0x30, body.toByteArray());
    }

    private static byte[] derSet(byte[] part) throws Exception {
        return derTlv(0x31, part);
    }

    private static byte[] derInt(BigInteger v) throws Exception {
        return derTlv(0x02, v.toByteArray());
    }

    private static byte[] derUtf8(String v) throws Exception {
        return derTlv(0x0C, v.getBytes("UTF-8"));
    }

    private static byte[] derUtcTime(Date d) throws Exception {
        SimpleDateFormat fmt = new SimpleDateFormat("yyMMddHHmmss'Z'", Locale.US);
        fmt.setTimeZone(TimeZone.getTimeZone("UTC"));
        return derTlv(0x17, fmt.format(d).getBytes("US-ASCII"));
    }

    @Override
    protected PrivateKey getPrivateKey() {
        loadOrCreateKey();
        return cachedKey;
    }

    @Override
    protected Certificate getCertificate() {
        loadOrCreateKey();
        return cachedCert;
    }

    @Override
    protected String getDeviceName() {
        return "nyangson";
    }

    // ---- mDNS 포트 발견 --------------------------------------------------

    /** 무선 디버깅 서비스 포트를 mDNS로 찾는다. 못 찾으면 -1. */
    private int discoverPort(String serviceType, long timeoutMs) throws Exception {
        AtomicInteger found = new AtomicInteger(-1);
        CountDownLatch latch = new CountDownLatch(1);
        AdbMdns mdns = new AdbMdns(ctx, serviceType, (host, port) -> {
            if (port > 0) {
                found.set(port);
                latch.countDown();
            }
        });
        // NsdManager start/stop이 VPN 환경에서 매달릴 수 있어(2026-12-31
        // 실측 discover_start에서 정지) 별도 스레드+상한으로 감싼다.
        Thread mdnsThread = new Thread(() -> {
            android.net.wifi.WifiManager.MulticastLock lock = null;
            try {
                // 멀티캐스트 락 없이는 mDNS 응답이 필터링돼 발견이
                // 실패할 수 있다(리붓 후 포트 변경 실측).
                android.net.wifi.WifiManager wm = (android.net.wifi.WifiManager)
                        ctx.getApplicationContext()
                                .getSystemService(Context.WIFI_SERVICE);
                if (wm != null) {
                    lock = wm.createMulticastLock("nyangson-mdns");
                    lock.setReferenceCounted(false);
                    lock.acquire();
                }
                mdns.start();
                latch.await(timeoutMs, TimeUnit.MILLISECONDS);
            } catch (Exception ignored) {
            } finally {
                try { mdns.stop(); } catch (Exception ignored) {}
                if (lock != null) try { lock.release(); } catch (Exception ignored) {}
            }
        }, "nyangson-mdns");
        mdnsThread.setDaemon(true);
        mdnsThread.start();
        mdnsThread.join(timeoutMs + 5_000);
        return found.get();
    }

    // ---- 페어링/접속 ------------------------------------------------------

    // ---- Wi-Fi 바인딩 (2026-12-31 사용자 결정) -------------------------
    // 상시 VPN(Tailscale) 환경에서 127.0.0.1 페어링 연결이 블랙홀에
    // 빠지고, 페어링 서버는 loopback이 아닌 Wi-Fi 주소에 열린다(실측:
    // 다이얼로그 포트가 ss 리스닝에 없음). 페어링/접속 동안 프로세스를
    // Wi-Fi 네트워크에 바인딩하고 Wi-Fi 주소로 붙은 뒤 원래대로 돌린다.
    private Network wifiNetwork() {
        try {
            ConnectivityManager cm = (ConnectivityManager)
                    ctx.getSystemService(Context.CONNECTIVITY_SERVICE);
            if (cm == null) return null;
            for (Network n : cm.getAllNetworks()) {
                NetworkCapabilities cap = cm.getNetworkCapabilities(n);
                if (cap != null
                        && cap.hasTransport(NetworkCapabilities.TRANSPORT_WIFI)
                        && !cap.hasTransport(NetworkCapabilities.TRANSPORT_VPN)) {
                    return n;
                }
            }
        } catch (Exception ignored) {}
        return null;
    }

    private String wifiHostAddress(Network wifi) {
        try {
            ConnectivityManager cm = (ConnectivityManager)
                    ctx.getSystemService(Context.CONNECTIVITY_SERVICE);
            LinkProperties lp = cm.getLinkProperties(wifi);
            if (lp != null) {
                for (LinkAddress la : lp.getLinkAddresses()) {
                    java.net.InetAddress a = la.getAddress();
                    if (a instanceof java.net.Inet4Address && !a.isLoopbackAddress()) {
                        return a.getHostAddress();
                    }
                }
            }
        } catch (Exception ignored) {}
        return null;
    }

    /** Wi-Fi 바인딩을 걸고 host 주소를 돌려준다. 실패 시 127.0.0.1. */
    private String bindWifiForAdb() {
        Network wifi = wifiNetwork();
        if (wifi == null) { pairStage("wifi_not_found_loopback"); return "127.0.0.1"; }
        String host = wifiHostAddress(wifi);
        try {
            ConnectivityManager cm = (ConnectivityManager)
                    ctx.getSystemService(Context.CONNECTIVITY_SERVICE);
            boolean bound = cm.bindProcessToNetwork(wifi);
            pairStage("wifi_bound_" + bound);
        } catch (Exception e) {
            pairStage("wifi_bind_failed");
        }
        return host != null ? host : "127.0.0.1";
    }

    private void unbindWifiForAdb() {
        try {
            ConnectivityManager cm = (ConnectivityManager)
                    ctx.getSystemService(Context.CONNECTIVITY_SERVICE);
            cm.bindProcessToNetwork(null);
        } catch (Exception ignored) {}
    }

    // ---- Wi-Fi 소켓 팩토리 프록시 (2027-01-02 S23 FE 실측) -------------
    // bindProcessToNetwork(wifi)가 false를 반환하면(VPN 상시 환경) 프로세스
    // 전체 바인딩으로는 adbd TLS 임의 포트에 닿지 못한다. libadb는 소켓을
    // 직접 만들어 팩토리 주입이 안 되므로, 127.0.0.1 로컬 프록시를 열고
    // Wi-Fi Network.getSocketFactory() 소켓으로 adbd에 중계한다. 소켓 단위
    // 바인딩이라 VPN 라우팅을 우회하고, 인증은 libadb TLS+페어링 키가
    // 그대로 수행한다(프록시는 바이트 중계만, 외부 노출 없음: 루프백 전용).
    private java.net.ServerSocket adbProxyServer;
    private volatile boolean adbProxyRunning;

    private synchronized int startWifiProxy(Network wifi, String host, int port)
            throws Exception {
        stopWifiProxy();
        java.net.ServerSocket server = new java.net.ServerSocket(
                0, 1, java.net.InetAddress.getByName("127.0.0.1"));
        adbProxyServer = server;
        adbProxyRunning = true;
        Thread acceptThread = new Thread(() -> {
            while (adbProxyRunning) {
                java.net.Socket client = null;
                java.net.Socket upstream = null;
                try {
                    client = server.accept();
                    upstream = wifi.getSocketFactory().createSocket();
                    upstream.connect(
                            new java.net.InetSocketAddress(host, port), 5000);
                    pairStage("wifi_proxy_upstream_connected");
                    final java.net.Socket c = client;
                    final java.net.Socket u = upstream;
                    Thread up = new Thread(() -> pump(c, u), "nyangson-adb-proxy-up");
                    Thread down = new Thread(() -> pump(u, c), "nyangson-adb-proxy-down");
                    up.setDaemon(true); down.setDaemon(true);
                    up.start(); down.start();
                } catch (Exception e) {
                    pairStage("wifi_proxy_failed");
                    closeQuietly(client); closeQuietly(upstream);
                    if (!adbProxyRunning) break;
                }
            }
        }, "nyangson-adb-proxy");
        acceptThread.setDaemon(true);
        acceptThread.start();
        pairStage("wifi_proxy_started");
        return server.getLocalPort();
    }

    private static void pump(java.net.Socket from, java.net.Socket to) {
        try {
            InputStream in = from.getInputStream();
            java.io.OutputStream out = to.getOutputStream();
            byte[] buf = new byte[16384];
            int n;
            while ((n = in.read(buf)) >= 0) {
                out.write(buf, 0, n);
                out.flush();
            }
        } catch (Exception ignored) {
        } finally {
            closeQuietly(from); closeQuietly(to);
        }
    }

    private static void closeQuietly(java.net.Socket s) {
        if (s != null) try { s.close(); } catch (Exception ignored) {}
    }

    private synchronized void stopWifiProxy() {
        adbProxyRunning = false;
        if (adbProxyServer != null) {
            try { adbProxyServer.close(); } catch (Exception ignored) {}
            adbProxyServer = null;
        }
    }

    /** 프록시 경유 접속 시도. 성공하면 프록시는 연결 수명 동안 유지한다. */
    private boolean tryConnectViaWifiProxy(int port) {
        Network wifi = wifiNetwork();
        if (wifi == null) { pairStage("wifi_proxy_no_wifi"); return false; }
        String host = wifiHostAddress(wifi);
        if (host == null) { pairStage("wifi_proxy_no_host"); return false; }
        try {
            int proxyPort = startWifiProxy(wifi, host, port);
            boolean ok;
            try { ok = connect("127.0.0.1", proxyPort); }
            catch (Exception e) { ok = false; }
            if (ok && isConnected()) {
                pairStage("wifi_proxy_connected");
                return true;
            }
            disconnectQuietly();
            stopWifiProxy();
            pairStage("wifi_proxy_connect_failed");
            return false;
        } catch (Exception e) {
            stopWifiProxy();
            pairStage("wifi_proxy_error");
            return false;
        }
    }



    /**
     * 사용자가 설정 다이얼로그에서 본 6자리 코드로 페어링한다.
     * 코드는 이 호출 안에서만 쓰고 저장·로그하지 않는다.
     */
    JSONObject pairWithCode(String code) throws Exception {
        return pairWithCode(code, -1);
    }

    private void pairStage(String stage) {
        Config.prefs(ctx).edit().putString("booster_pair_stage", stage)
                .putLong("booster_pair_stage_at", System.currentTimeMillis()).apply();
    }

    private final java.util.concurrent.atomic.AtomicBoolean pairInProgress =
            new java.util.concurrent.atomic.AtomicBoolean(false);

    JSONObject pairWithCode(String code, int portHint) throws Exception {
        if (!pairInProgress.compareAndSet(false, true)) {
            throw new IllegalStateException("adb_pair_in_progress");
        }
        try {
            return pairWithCodeGuarded(code, portHint);
        } catch (IllegalStateException e) {
            // 타임아웃이면 백그라운드 스레드가 가드를 들고 있다가 끝날 때
            // 푼다. 그 외 실패는 여기서 푼다.
            if (e.getMessage() == null
                    || !e.getMessage().startsWith("adb_pair_timeout")) {
                pairInProgress.set(false);
            }
            throw e;
        } catch (Exception e) {
            pairInProgress.set(false);
            throw e;
        }
    }

    private JSONObject pairWithCodeGuarded(String code, int portHint) throws Exception {
        if (code == null || !code.trim().matches("\\d{6}")) {
            throw new IllegalArgumentException("pair_code_must_be_6_digits");
        }
        if (Build.VERSION.SDK_INT < 30) {
            throw new IllegalStateException("wireless_debugging_needs_android11");
        }
        pairStage("discover_start");
        int port = portHint > 0 ? portHint
                : discoverPort(AdbMdns.SERVICE_TYPE_TLS_PAIRING, 15_000);
        pairStage("discover_done_port_" + port);
        if (port < 0) {
            throw new IllegalStateException("pairing_port_not_found: "
                    + "무선 디버깅이 켜져 있고 \"페어링 코드로 기기 페어링\" "
                    + "다이얼로그가 열려 있는지 확인하세요");
        }
        final String pairHost = bindWifiForAdb();
        pairStage("pair_start");
        // pair()가 매달리면 작업 스레드 전체가 막힌다(2026-12-31 실측
        // 121초 타임아웃). 별도 스레드+35초 상한으로 끊어 보고한다.
        final boolean[] pairResult = new boolean[1];
        final Throwable[] pairError = new Throwable[1];
        Thread pairThread = new Thread(() -> {
            try {
                pairResult[0] = pair(pairHost, port, code.trim());
                // 타임아웃 뒤 백그라운드에서 성공해도 paired를 기록한다.
                if (pairResult[0]) {
                    Booster.setAdbPaired(ctx, true);
                    pairStage("pair_done_true_background");
                }
            } catch (Throwable e) {
                pairError[0] = e;
            } finally {
                pairInProgress.set(false);
            }
        }, "nyangson-adb-pair");
        pairThread.setDaemon(true);
        pairThread.start();
        pairThread.join(35_000);
        unbindWifiForAdb();
        if (pairThread.isAlive()) {
            pairStage("pair_timeout_35s");
            throw new IllegalStateException("adb_pair_timeout_35s_port_" + port);
        }
        if (pairError[0] != null) {
            pairStage("pair_error");
            throw new IllegalStateException(String.valueOf(pairError[0]));
        }
        boolean paired = pairResult[0];
        pairStage("pair_done_" + paired);
        if (!paired) throw new IllegalStateException("adb_pair_failed");
        Booster.setAdbPaired(ctx, true);
        JSONObject o = new JSONObject();
        o.put("ok", true);
        o.put("paired", true);
        o.put("pairing_port", port);
        // 페어링 직후 바로 접속해 자기 권한 부여까지 시도한다.
        try {
            o.put("connect", connectInternal());
            o.put("grant", grantSelf());
        } catch (Exception e) {
            o.put("connect_note", "페어링은 됐어요. 접속/권한 부여는 다시 시도하세요: "
                    + e.getMessage());
        }
        return o;
    }

    /**
     * ADB 작업 진입점: 페어링 안 됐으면 사람 게이트로 보고하고,
     * 무선 디버깅이 꺼져 있으면 켜서 붙을 준비를 한다.
     * 최초 페어링을 대신하지 않는다.
     */
    synchronized void ensureAwake() throws Exception {
        lastUseAt = System.currentTimeMillis();
        idleHandler.removeCallbacks(idleOff);
        idleHandler.postDelayed(idleOff, IDLE_OFF_MS);
        if (isConnected()) return;
        if (!Booster.adbPaired(ctx)) {
            throw new IllegalStateException("adb_not_paired_human_gate: "
                    + "최초 페어링은 사람이 직접 해야 합니다");
        }
        boolean on = Settings.Global.getInt(ctx.getContentResolver(),
                "adb_wifi_enabled", 0) == 1;
        if (!on) {
            Booster.wirelessDebug(ctx, true);
            autoTurnedOn = true;
            Thread.sleep(2000);
        }
    }

    JSONObject connectInternal() throws Exception {
        return connectInternal(Config.prefs(ctx).getInt("booster_connect_port", -1));
    }

    JSONObject connectInternal(int portHint) throws Exception {
        if (isConnected()) {
            try {
                shellRaw("id");
                JSONObject o = new JSONObject();
                o.put("ok", true);
                o.put("already_connected", true);
                return o;
            } catch (Exception stale) {
                // 설치/유휴 뒤 isConnected만 true인 끊긴 연결(Stream closed
                // 실측). 끊고 아래에서 다시 붙는다.
                disconnectQuietly();
            }
        }
        int port = portHint > 0 ? portHint
                : discoverPort(AdbMdns.SERVICE_TYPE_TLS_CONNECT, 10_000);
        String source = portHint > 0 ? "saved" : "mdns";
        boolean ok = tryConnectPort(port);
        if (!ok && portHint > 0) {
            // 저장 포트가 바뀌었으면 mDNS 재발견으로 폴백한다.
            int discovered = discoverPort(
                    AdbMdns.SERVICE_TYPE_TLS_CONNECT, 10_000);
            if (discovered > 0 && discovered != port) {
                port = discovered;
                source = "mdns";
                ok = tryConnectPort(port);
            }
        }
        if (!ok) {
            // 포트 스캔 폴백(2027-01-02 형님 아이디어, S23 FE 실측):
            // 리붓하면 무선 디버깅 임의 포트가 바뀌고(38117→41091)
            // mDNS 발견이 VPN 환경에서 실패할 수 있다. 자기 Wi-Fi 주소의
            // 임시 포트를 스캔해 열린 포트 후보를 확정하고, 후보마다
            // 페어링 키 TLS 인증으로 붙어본다. 인증되는 포트가 adbd다.
            // 붙으면 applyFixed5555가 tcpip:5555로 5555 리스너로 전환한다.
            // 단순 프록시 포워딩과 다르다: adbd 자체가 5555로 재시작된다.
            for (int candidate : scanOpenPorts()) {
                if (candidate == port) continue;
                if (tryConnectPort(candidate)) {
                    port = candidate;
                    source = "scan";
                    ok = true;
                    pairStage("port_scan_connected_" + candidate);
                    break;
                }
            }
        }
        if (!ok && port <= 0) {
            // 구형 TCP 서비스(_adb._tcp)까지 포함해 라이브러리 자동 발견에 맡긴다.
            ok = autoConnect(ctx, 10_000);
        }
        if (!ok || !isConnected()) {
            throw new IllegalStateException("adb_connect_failed: "
                    + "무선 디버깅이 켜져 있는지, 같은 Wi-Fi인지 확인하세요");
        }
        JSONObject o = new JSONObject();
        o.put("ok", true);
        o.put("connected", true);
        if (port > 0) {
            o.put("connect_port", port);
            o.put("connect_source", source);
            Config.prefs(ctx).edit().putInt("booster_connect_port", port)
                    .putString("booster_connect_source", source).apply();
        }
        o.put("id", shellRaw("id").trim());
        return o;
    }

    /**
     * 자기 Wi-Fi 주소의 임시 포트(32768~65535)를 병렬 스캔해 열린 포트를
     * 돌려준다. 자기 폰 주소만 스캔한다(외부 스캔 금지). Wi-Fi 소켓
     * 팩토리로 붙어 VPN 라우팅을 우회한다.
     */
    private java.util.List<Integer> scanOpenPorts() {
        java.util.List<Integer> open =
                java.util.Collections.synchronizedList(new java.util.ArrayList<>());
        Network wifi = wifiNetwork();
        if (wifi == null) { pairStage("port_scan_no_wifi"); return open; }
        String host = wifiHostAddress(wifi);
        if (host == null) { pairStage("port_scan_no_host"); return open; }
        pairStage("port_scan_start");
        java.util.concurrent.ExecutorService pool =
                java.util.concurrent.Executors.newFixedThreadPool(128);
        java.util.concurrent.CountDownLatch done =
                new java.util.concurrent.CountDownLatch(65535 - 32768 + 1);
        for (int p = 32768; p <= 65535; p++) {
            final int port = p;
            pool.execute(() -> {
                try (java.net.Socket s = wifi.getSocketFactory().createSocket()) {
                    s.connect(new java.net.InetSocketAddress(host, port), 250);
                    open.add(port);
                } catch (Exception ignored) {
                } finally {
                    done.countDown();
                }
            });
        }
        try { done.await(60, TimeUnit.SECONDS); } catch (Exception ignored) {}
        pool.shutdownNow();
        java.util.Collections.sort(open);
        pairStage("port_scan_done_" + open.size());
        return open;
    }

    private boolean tryConnectPort(int port) {
        if (port <= 0) return false;
        boolean ok;
        try { ok = connect("127.0.0.1", port); }
        catch (Exception e) { ok = false; }
        if (!ok || !isConnected()) {
            disconnectQuietly();
            String host = bindWifiForAdb();
            try { ok = connect(host, port); }
            catch (Exception e) { ok = false; }
            finally { unbindWifiForAdb(); }
        }
        if (!ok || !isConnected()) {
            // 프로세스 바인딩이 false인 환경(S23 FE 실측 wifi_bound_false):
            // Wi-Fi 소켓 팩토리 프록시로 같은 임의 포트에 붙는다. 붙으면
            // applyFixed5555가 tcpip:5555를 보내 5555 리스너로 전환한다.
            disconnectQuietly();
            ok = tryConnectViaWifiProxy(port);
        }
        return ok && isConnected();
    }

    void disconnectQuietly() {
        try { disconnect(); } catch (Exception ignored) {}
        stopWifiProxy();
    }

    // ---- 화이트리스트 셸 --------------------------------------------------

    private static final Pattern[] ALLOWED_SHELL = {
            Pattern.compile("^id$"),
            Pattern.compile("^getprop [A-Za-z0-9._-]+$"),
            Pattern.compile("^settings get (global|secure|system) [A-Za-z0-9_]+$"),
            Pattern.compile("^settings put global adb_wifi_enabled 1$"), // 끄기(0)는 화이트리스트 제외
            // enabled_accessibility_services 교체는 릴레이 셸로 허용하지
            // 않는다: 임의 목록으로 바꾸면 다른 접근성 서비스가 지워진다.
            // 자기 항목 추가는 ensureAccessibilityEnabled() 병합 경로만 쓴다.
            Pattern.compile("^settings put secure accessibility_enabled 1$"), // 끄기(0)는 화이트리스트 제외
            Pattern.compile("^pm grant com\\.binu\\.nyangson "
                    + "android\\.permission\\.(WRITE_SECURE_SETTINGS|POST_NOTIFICATIONS)$"),
            Pattern.compile("^input (tap|swipe) \\d{1,5} \\d{1,5}( \\d{1,5} \\d{1,5}( \\d{1,5})?)?$"),
            Pattern.compile("^input keyevent \\d{1,4}$"),
            Pattern.compile("^dumpsys accessibility$"),
            Pattern.compile("^uiautomator dump /sdcard/nyangson_dump\\.xml$"),
            Pattern.compile("^cat /sdcard/nyangson_dump\\.xml$"),
            Pattern.compile("^cmd package list packages$"),
    };

    /**
     * keyevent 허용 키. 숫자·문자 키는 PIN/비밀번호 타이핑 우회라 거부하고,
     * 전원(26)·삭제(67) 등도 거부한다. 탐색/미디어/볼륨/뒤로/홈만 허용.
     * 활성화 키(엔터/DPAD_CENTER)는 shell()에서 화면 위험 검사를 거친다.
     */
    private static final java.util.Set<Integer> SAFE_KEYEVENTS =
            new java.util.HashSet<>(java.util.Arrays.asList(
                    3,    // HOME
                    4,    // BACK
                    19, 20, 21, 22,  // DPAD up/down/left/right
                    24, 25, 164,     // VOLUME up/down/mute
                    61,   // TAB
                    82,   // MENU
                    84,   // SEARCH
                    85, 86, 87, 88, 89, 90,  // MEDIA play-pause/stop/next/prev/rw/ff
                    92, 93,          // PAGE up/down
                    111,  // ESCAPE
                    122, 123,        // MOVE home/end
                    187));           // APP_SWITCH
    private static final java.util.Set<Integer> ACTIVATION_KEYEVENTS =
            new java.util.HashSet<>(java.util.Arrays.asList(
                    23,   // DPAD_CENTER
                    66,   // ENTER
                    160)); // NUMPAD_ENTER

    private static Integer keyeventCode(String cmd) {
        String[] parts = cmd.split("\\s+");
        if (parts.length == 3 && "input".equals(parts[0])
                && "keyevent".equals(parts[1])) {
            try {
                return Integer.parseInt(parts[2]);
            } catch (NumberFormatException e) {
                return null;
            }
        }
        return null;
    }

    static boolean shellAllowed(String command) {
        if (command == null) return false;
        String cmd = command.trim();
        if (cmd.isEmpty() || cmd.length() > 300) return false;
        // 셸 메타문자는 화이트리스트 정규식 이전에 전부 거부한다.
        if (cmd.matches(".*[;|&$`\\\\<>\\n\\r\"'(){}!#*?~].*")) return false;
        for (Pattern p : ALLOWED_SHELL) {
            if (p.matcher(cmd).matches()) {
                Integer key = keyeventCode(cmd);
                if (key != null) {
                    return SAFE_KEYEVENTS.contains(key)
                            || ACTIVATION_KEYEVENTS.contains(key);
                }
                return true;
            }
        }
        return false;
    }

    /**
     * input tap/swipe·활성화 키 별도 게이트. 접근성 tap_xy와 같은 화면
     * 단위 위험 검사를 거치지 않으면 adb 좌표 탭이 위험 가드 우회로가
     * 된다. 접근성이 꺼져 화면을 검증할 수 없거나 설치 모드 중이면
     * 거부한다(접근성 복구는 settings put 경로가 남아 있다).
     */
    private void gateInputCommand(String cmd) {
        String[] parts = cmd.split("\\s+");
        if (parts.length < 2 || !"input".equals(parts[0])) return;
        boolean tapOrSwipe = "tap".equals(parts[1]) || "swipe".equals(parts[1]);
        Integer key = keyeventCode(cmd);
        boolean activation = key != null && ACTIVATION_KEYEVENTS.contains(key);
        if (!tapOrSwipe && !activation) return;
        if (InstallMode.active(ctx)) {
            throw new SecurityException("install_mode_action_blocked: adb_input");
        }
        HandService hand = HandService.instance;
        if (hand == null) {
            throw new SecurityException(
                    "adb_input_needs_accessibility_screen_check");
        }
        String danger = hand.screenDangerForCoordinateTap();
        if (danger != null) {
            throw new SecurityException("danger_guard_screen: " + danger);
        }
        if (tapOrSwipe && parts.length >= 4) {
            // 좌표 위치 노드 라벨 검사: 위험이면 거부, 조회 불가면
            // 민감 액션으로 분류해 폰 확인을 거친다 (tap_xy와 동일 규칙).
            int x, y;
            try {
                x = Integer.parseInt(parts[2]);
                y = Integer.parseInt(parts[3]);
            } catch (NumberFormatException e) {
                throw new SecurityException("adb_input_bad_coordinates");
            }
            String verdict = hand.coordinateVerdict(x, y);
            if (verdict.startsWith("danger:")) {
                throw new SecurityException("danger_guard: "
                        + verdict.substring("danger:".length()));
            }
            if ("unknown".equals(verdict)
                    && !Security.confirmSensitive(ctx,
                            java.util.Collections.singletonList(
                                    "adb_input_tap_unverifiable"),
                            "릴레이 작업")) {
                throw new SecurityException(
                        "sensitive_confirmation_rejected: adb_input_tap_unverifiable");
            }
        }
    }

    /**
     * 접근성 목록에 자기 항목만 추가한다. 기존 다른 접근성 서비스는
     * 절대 지우지 않는다: 현재 목록을 읽어 병합한 뒤 쓰고, 쓴 뒤 다시
     * 읽어 기존 항목이 전부 남아 있는지 검증한다. 하나라도 사라졌으면
     * 원래 목록으로 복원하고 실패로 보고한다.
     */
    JSONObject ensureAccessibilityEnabled() throws Exception {
        ensureAwake(); if (!isConnected()) connectInternal();
        String mine = "com.binu.nyangson/com.binu.nyangson.HandService";
        String shortMine = "com.binu.nyangson/.HandService";
        String before = shellRaw(
                "settings get secure enabled_accessibility_services").trim();
        java.util.LinkedHashSet<String> entries = new java.util.LinkedHashSet<>();
        if (!before.isEmpty() && !"null".equals(before)) {
            for (String part : before.split(":")) {
                String entry = part.trim();
                if (!entry.isEmpty()) entries.add(entry);
            }
        }
        java.util.Set<String> beforeSet = new java.util.HashSet<>(entries);
        boolean hasFull = entries.contains(mine);
        boolean hasShort = entries.contains(shortMine);
        boolean already = hasFull || hasShort;
        // 단축형(/.HandService)과 정규형(/com.binu.nyangson.HandService)이 동시에 들어가면
        // 시스템에 DEAD 바인딩이 남으므로, 이미 켜져 있으면 중복 추가하지 않고
        // 둘 다 있으면 단축형 하나만 남긴다(다른 앱 항목은 100% 보존).
        boolean deduplicated = false;
        if (hasFull && hasShort) {
            entries.remove(mine);
            beforeSet.remove(mine);
            deduplicated = true;
        } else if (!already) {
            entries.add(mine);
        }
        if (!already || deduplicated) {
            String merged = String.join(":", entries);
            shellRaw("settings put secure enabled_accessibility_services " + merged);
        }
        shellRaw("settings put secure accessibility_enabled 1");
        String after = shellRaw(
                "settings get secure enabled_accessibility_services").trim();
        java.util.Set<String> afterSet = new java.util.HashSet<>();
        for (String part : after.split(":")) {
            String entry = part.trim();
            if (!entry.isEmpty()) afterSet.add(entry);
        }
        boolean hasMineAfter = afterSet.contains(mine) || afterSet.contains(shortMine);
        if (!afterSet.containsAll(beforeSet) || !hasMineAfter) {
            // 보존 실패: 원래 목록으로 복원한다.
            if (!before.isEmpty() && !"null".equals(before)) {
                shellRaw("settings put secure enabled_accessibility_services "
                        + before);
            }
            throw new IllegalStateException(
                    "accessibility_list_preserve_failed_restored");
        }
        JSONObject o = new JSONObject();
        o.put("ok", true);
        o.put("already_enabled", already);
        o.put("deduplicated", deduplicated);
        o.put("preserved_entries", beforeSet.size());
        o.put("total_entries", afterSet.size());
        return o;
    }

    JSONObject shell(String command) throws Exception {
        if (!shellAllowed(command)) {
            throw new SecurityException("adb_shell_not_allowed: " + command);
        }
        gateInputCommand(command.trim());
        ensureAwake(); if (!isConnected()) connectInternal();
        String out = shellRawRetry(command.trim());
        JSONObject o = new JSONObject();
        o.put("ok", true);
        o.put("command", command.trim());
        o.put("output", out.length() > MAX_OUTPUT
                ? out.substring(0, MAX_OUTPUT) + "\n…(잘림)" : out);
        return o;
    }


    /**
     * 원큐 배치: 화이트리스트 명령 묶음을 폰 안에서 한 번에 실행한다.
     * 릴레이 왕복이 단계마다 끼지 않아 ADB 스크립트 속도를 그대로 쓴다.
     * 각 명령은 shell()과 같은 화이트리스트·입력 게이트를 거치고,
     * 하나라도 거부/실패하면 그 지점에서 멈춘다(거짓 성공 금지).
     */
    JSONObject batch(JSONArray commands) throws Exception {
        if (commands == null || commands.length() == 0 || commands.length() > 50) {
            throw new IllegalArgumentException("adb_batch_commands_1_to_50");
        }
        for (int i = 0; i < commands.length(); i++) {
            if (!shellAllowed(commands.optString(i, ""))) {
                throw new SecurityException("adb_shell_not_allowed: "
                        + commands.optString(i, ""));
            }
        }
        pairStage("batch_start");
        ensureAwake(); if (!isConnected()) connectInternal();
        // input 탭은 중복 실행 위험으로 재시도 못 한다. 죽은 연결이면
        // 첫 탭에서 Stream closed로 죽으므로 배치 전에 id로 검증하고
        // 끊겼으면 다시 붙는다.
        boolean hasInput = false;
        for (int i = 0; i < commands.length(); i++) {
            if (commands.optString(i, "").trim().startsWith("input ")) {
                hasInput = true; break;
            }
        }
        if (hasInput) {
            try { shellRaw("id"); }
            catch (Exception stale) {
                disconnectQuietly();
                ensureAwake(); connectInternal();
                shellRaw("id");
            }
        }
        pairStage("batch_connected");
        long t0 = System.currentTimeMillis();
        JSONArray steps = new JSONArray();
        for (int i = 0; i < commands.length(); i++) {
            String cmd = commands.optString(i, "").trim();
            long s0 = System.currentTimeMillis();
            gateInputCommand(cmd);
            pairStage("batch_step_" + i);
            String out = shellRawRetry(cmd);
            JSONObject st = new JSONObject();
            st.put("command", cmd);
            st.put("elapsed_ms", System.currentTimeMillis() - s0);
            st.put("output", out.length() > MAX_OUTPUT
                    ? out.substring(0, MAX_OUTPUT) + "\n…(잘림)" : out);
            steps.put(st);
        }
        JSONObject o = new JSONObject();
        o.put("ok", true);
        o.put("steps", steps);
        o.put("step_count", steps.length());
        o.put("total_elapsed_ms", System.currentTimeMillis() - t0);
        o.put("adbd_auto_on", autoTurnedOn);
        o.put("adbd_idle_off_seconds", IDLE_OFF_MS / 1000);
        return o;
    }


    // ---- 원큐(dump 판단 폰 내 완결) -------------------------------------
    // 항목당 릴레이 왕복 1회: dump로 화면 구조를 읽고 좌표를 계산해
    // 탭까지 폰 안에서 끝낸다. snapshot 눈 판단 0회, 체크포인트는
    // op별 검증 지점만 센다. 위험 라벨(결제/주문/구매/삭제/송금)은
    // tap_text 대상에서 거부한다.
    private static final String[] ONE_CUE_DANGER =
            {"결제", "주문하기", "구매하기", "바로구매", "삭제", "송금", "비밀번호"};

    private String dumpXml() throws Exception {
        shellRawRetry("uiautomator dump /sdcard/nyangson_dump.xml");
        // cat은 내부 ADB 스트림이 4096자에서 잘리는 실측이 있어
        // 파일 직접 읽기를 먼저 시도하고, 안 되면 dd 조각으로 읽는다.
        try {
            java.io.File f = new java.io.File("/sdcard/nyangson_dump.xml");
            byte[] buf = new byte[(int) Math.min(f.length(), 1048576)];
            java.io.FileInputStream in = new java.io.FileInputStream(f);
            int off = 0, n;
            while (off < buf.length && (n = in.read(buf, off, buf.length - off)) > 0) off += n;
            in.close();
            if (off > 4096) return new String(buf, 0, off, "UTF-8");
        } catch (Exception ignored) {}
        StringBuilder sb = new StringBuilder();
        for (int i = 0; i < 64; i++) {
            String part = shellRawRetry(
                    "dd if=/sdcard/nyangson_dump.xml bs=3500 skip=" + i + " count=1");
            if (part == null || part.isEmpty()) break;
            sb.append(part);
            if (part.length() < 3500) break;
        }
        return sb.toString();
    }

    private static int[] findInDump(String xml, String text, boolean exact, int index) {
        java.util.regex.Matcher m = Pattern.compile(
                "(?:text|content-desc)=\"([^\"]*)\"[^>]*?bounds=\"\\[(\\d+),(\\d+)\\]\\[(\\d+),(\\d+)\\]\"")
                .matcher(xml);
        int seen = 0;
        while (m.find()) {
            String t = m.group(1);
            boolean hit = exact ? t.equals(text) : t.contains(text);
            if (!hit) continue;
            if (seen++ < index) continue;
            int x1 = Integer.parseInt(m.group(2)), y1 = Integer.parseInt(m.group(3));
            int x2 = Integer.parseInt(m.group(4)), y2 = Integer.parseInt(m.group(5));
            if (x2 - x1 < 4 || y2 - y1 < 4) continue;
            return new int[]{(x1 + x2) / 2, (y1 + y2) / 2};
        }
        return null;
    }

    // dump가 못 보는 웹뷰 영역은 폰 내 접근성 구조로 찾는다.
    // 릴레이 snapshot 왕복·뇌 눈 판단은 0회다.
    private int[] findInA11y(String text, boolean exact, int index) {
        try {
            HandService hand = HandService.instance;
            if (hand == null) return null;
            JSONObject snap = hand.snapshot("compact", 400);
            JSONArray nodes = snap.optJSONArray("nodes");
            if (nodes == null) return null;
            int seen = 0;
            for (int i = 0; i < nodes.length(); i++) {
                JSONObject n = nodes.getJSONObject(i);
                String t = n.optString("text", "");
                if (t.isEmpty()) t = n.optString("content_description", "");
                boolean hit = exact ? t.equals(text) : t.contains(text);
                if (!hit) continue;
                if (seen++ < index) continue;
                JSONArray b = n.optJSONArray("bounds");
                if (b == null || b.length() != 4) continue;
                int x1 = b.getInt(0), y1 = b.getInt(1), x2 = b.getInt(2), y2 = b.getInt(3);
                if (x2 - x1 < 4 || y2 - y1 < 4) continue;
                return new int[]{(x1 + x2) / 2, (y1 + y2) / 2};
            }
        } catch (Exception ignored) {}
        return null;
    }


    // ---- 시트 마감(최소구매수량 분기 포함) -------------------------------
    // 옵션 시트에서 담기 완료까지 폰 안에서 끝낸다. 수량 +/- 아이콘은
    // 라벨이 없어 텍스트로는 못 찾으므로, 수량 숫자 노드 오른쪽의
    // 라벨 없는 클릭 가능 노드를 구조로 찾는다(실측: 수량 1 오른쪽
    // ImageView가 +, 왼쪽이 -). 최소구매수량 알림이 뜨면 숫자 N을
    // 읽어 확인 후 수량을 N까지 올리고 다시 담는다.
    private static class Node {
        String text = ""; boolean clickable; int x1, y1, x2, y2;
        int cx() { return (x1 + x2) / 2; } int cy() { return (y1 + y2) / 2; }
    }

    private java.util.List<Node> dumpNodes() throws Exception {
        String xml = dumpXml();
        java.util.List<Node> out = new java.util.ArrayList<>();
        java.util.regex.Matcher m = Pattern.compile("<node ([^>]*?)/?>").matcher(xml);
        while (m.find()) {
            String a = m.group(1);
            java.util.regex.Matcher b = Pattern.compile(
                    "bounds=\"\\[(\\d+),(\\d+)\\]\\[(\\d+),(\\d+)\\]\"").matcher(a);
            if (!b.find()) continue;
            Node n = new Node();
            n.x1 = Integer.parseInt(b.group(1)); n.y1 = Integer.parseInt(b.group(2));
            n.x2 = Integer.parseInt(b.group(3)); n.y2 = Integer.parseInt(b.group(4));
            java.util.regex.Matcher t = Pattern.compile(
                    "(?:text|content-desc)=\"([^\"]*)\"").matcher(a);
            StringBuilder sb = new StringBuilder();
            while (t.find()) { if (t.group(1).length() > 0) sb.append(t.group(1)).append(' '); }
            n.text = sb.toString().trim();
            n.clickable = a.contains("clickable=\"true\"");
            out.add(n);
        }
        // 웹뷰 영역 보완: 접근성 노드 합치기(중복 허용, 찾기 전용)
        try {
            HandService hand = HandService.instance;
            if (hand != null) {
                JSONArray nodes = hand.snapshot("compact", 400).optJSONArray("nodes");
                if (nodes != null) for (int i = 0; i < nodes.length(); i++) {
                    JSONObject j = nodes.getJSONObject(i);
                    JSONArray bb = j.optJSONArray("bounds");
                    if (bb == null || bb.length() != 4) continue;
                    Node n = new Node();
                    n.text = (j.optString("text", "") + " "
                            + j.optString("content_description", "")).trim();
                    n.clickable = j.optBoolean("clickable", false);
                    n.x1 = bb.getInt(0); n.y1 = bb.getInt(1);
                    n.x2 = bb.getInt(2); n.y2 = bb.getInt(3);
                    out.add(n);
                }
            }
        } catch (Exception ignored) {}
        return out;
    }

    private static Node findNode(java.util.List<Node> ns, String sub, boolean clickableOnly) {
        Node best = null;
        for (Node n : ns) {
            if (!n.text.contains(sub)) continue;
            if (clickableOnly && !n.clickable) continue;
            if (n.x2 - n.x1 < 4 || n.y2 - n.y1 < 4) continue;
            if (best == null || (n.x2 - n.x1) * (n.y2 - n.y1)
                    < (best.x2 - best.x1) * (best.y2 - best.y1)) best = n;
        }
        return best;
    }

    private void tapNode(Node n) throws Exception {
        gateInputCommand("input tap " + n.cx() + " " + n.cy());
        shellRawRetry("input tap " + n.cx() + " " + n.cy());
    }

    // 반환: [성공여부, 최소수량분기횟수, dump횟수, 마지막화면텍스트]
    private Object[] sheetFinish(long timeoutMs) throws Exception {
        long deadline = System.currentTimeMillis() + timeoutMs;
        int minQtyBranches = 0, dumpsUsed = 0;
        String lastTexts = "";
        boolean tappedAdd = false;
        while (System.currentTimeMillis() < deadline) {
            java.util.List<Node> ns;
            try { ns = dumpNodes(); dumpsUsed++; }
            catch (Exception e) { Thread.sleep(800); continue; }
            StringBuilder tb = new StringBuilder();
            for (Node n : ns) if (!n.text.isEmpty() && tb.length() < 600)
                tb.append(n.text).append(" | ");
            lastTexts = tb.toString();
            if (findNode(ns, "담았어요", false) != null
                    || findNode(ns, "담은 상품", false) != null) {
                return new Object[]{true, minQtyBranches, dumpsUsed, lastTexts};
            }
            Node minAlert = findNode(ns, "최소", false);
            if (minAlert != null && (minAlert.text.contains("수량")
                    || minAlert.text.contains("구매"))) {
                minQtyBranches++;
                int need = 2;
                java.util.regex.Matcher nm = Pattern.compile("(\\d+)\\s*개")
                        .matcher(minAlert.text);
                if (nm.find()) need = Math.max(2, Integer.parseInt(nm.group(1)));
                Node ok = findNode(ns, "확인", true);
                if (ok != null) { tapNode(ok); Thread.sleep(1200); ns = dumpNodes(); dumpsUsed++; }
                // 수량 숫자 노드(순수 숫자, 시트 하단) 찾기
                Node qty = null;
                for (Node n : ns) {
                    if (!n.text.matches("\\d{1,2}")) continue;
                    if (n.cy() < 1200) continue;
                    if (qty == null || n.cy() > qty.cy()) qty = n;
                }
                if (qty != null) {
                    int cur = Integer.parseInt(qty.text);
                    Node plus = null;
                    for (Node n : ns) {
                        if (!n.clickable || !n.text.isEmpty()) continue;
                        if (n.cx() <= qty.cx()) continue;
                        if (Math.abs(n.cy() - qty.cy()) > 80) continue;
                        if (n.x2 - n.x1 > 200 || n.y2 - n.y1 > 200) continue;
                        if (plus == null || n.cx() < plus.cx()) plus = n;
                    }
                    if (plus != null) {
                        for (int k = cur; k < need && k < cur + 5; k++) {
                            tapNode(plus); Thread.sleep(600);
                        }
                    }
                }
                tappedAdd = false;
                Thread.sleep(600);
                continue;
            }
            Node add = findNode(ns, "장바구니 담기", true);
            if (add != null && !tappedAdd) {
                tapNode(add); tappedAdd = true; Thread.sleep(1800); continue;
            }
            Node ok = findNode(ns, "확인", true);
            if (ok != null && add == null) { tapNode(ok); Thread.sleep(1200); continue; }
            Thread.sleep(700);
        }
        return new Object[]{false, minQtyBranches, dumpsUsed, lastTexts};
    }

    // 장바구니 배지 숫자 읽기(dump/a11y). 못 읽으면 -1과 후보 텍스트.
    private Object[] cartBadge() throws Exception {
        java.util.List<Node> ns = dumpNodes();
        StringBuilder cand = new StringBuilder();
        int badge = -1;
        for (Node n : ns) {
            if (n.text.contains("장바구니") && cand.length() < 300)
                cand.append(n.text).append(" @").append(n.cx()).append(',').append(n.cy()).append(" | ");
            java.util.regex.Matcher m = Pattern.compile("장바구니[^0-9]*(\\d+)").matcher(n.text);
            if (m.find()) badge = Integer.parseInt(m.group(1));
        }
        if (badge < 0) {
            // 상단 우측 순수 숫자 노드(배지 위치 관례)
            for (Node n : ns) {
                if (n.text.matches("\\d{1,3}") && n.cy() < 400 && n.cx() > 800) {
                    badge = Integer.parseInt(n.text);
                }
            }
        }
        return new Object[]{badge, cand.toString()};
    }

    JSONObject oneCue(JSONArray ops) throws Exception {
        if (ops == null || ops.length() == 0 || ops.length() > 30) {
            throw new IllegalArgumentException("adb_one_cue_ops_1_to_30");
        }
        ensureAwake(); if (!isConnected()) connectInternal();
        try { shellRaw("id"); } catch (Exception stale) {
            disconnectQuietly(); ensureAwake(); connectInternal(); shellRaw("id");
        }
        long t0 = System.currentTimeMillis();
        JSONArray steps = new JSONArray();
        int dumps = 0, checkpoints = 0;
        for (int i = 0; i < ops.length(); i++) {
            JSONObject op = ops.getJSONObject(i);
            String kind = op.optString("op", "");
            long s0 = System.currentTimeMillis();
            JSONObject st = new JSONObject();
            st.put("op", kind);
            try {
                switch (kind) {
                    case "open_app": {
                        String pkg = op.getString("package");
                        if (!pkg.matches("[A-Za-z0-9_.]+")) throw new SecurityException("bad_package");
                        shellRawRetry("monkey -p " + pkg
                                + " -c android.intent.category.LAUNCHER 1");
                        break;
                    }
                    case "sleep":
                        Thread.sleep(Math.min(op.optInt("ms", 500), 10000));
                        break;
                    case "tap_xy": {
                        int x = op.getInt("x"), y = op.getInt("y");
                        gateInputCommand("input tap " + x + " " + y);
                        shellRawRetry("input tap " + x + " " + y);
                        break;
                    }
                    case "keyevent": {
                        int code = op.getInt("code");
                        gateInputCommand("input keyevent " + code);
                        shellRawRetry("input keyevent " + code);
                        break;
                    }
                    case "type_text": {
                        String text = op.getString("text");
                        if (text.length() > 200) throw new IllegalArgumentException("text_too_long");
                        for (String d : ONE_CUE_DANGER) {
                            if (text.contains(d)) throw new SecurityException("danger_text");
                        }
                        // ADB 키보드 규칙: 전환 후 B64 방송으로 입력.
                        shellRawRetry("ime enable com.android.adbkeyboard/.AdbIME");
                        shellRawRetry("ime set com.android.adbkeyboard/.AdbIME");
                        Thread.sleep(800);
                        if (op.has("focus_x")) {
                            int fx = op.getInt("focus_x"), fy = op.getInt("focus_y");
                            gateInputCommand("input tap " + fx + " " + fy);
                            shellRawRetry("input tap " + fx + " " + fy);
                            Thread.sleep(700);
                        }
                        shellRawRetry("am broadcast -a ADB_CLEAR_TEXT");
                        Thread.sleep(400);
                        String b64 = android.util.Base64.encodeToString(
                                text.getBytes("UTF-8"), android.util.Base64.NO_WRAP);
                        shellRawRetry("am broadcast -a ADB_INPUT_B64 --es msg " + b64);
                        Thread.sleep(600);
                        break;
                    }
                    case "tap_text": case "tap_text_optional": case "wait_text": {
                        String text = op.getString("text");
                        for (String d : ONE_CUE_DANGER) {
                            if (text.contains(d)) throw new SecurityException("danger_label: " + text);
                        }
                        boolean exact = op.optBoolean("exact", true);
                        int index = op.optInt("index", 0);
                        long deadline = System.currentTimeMillis()
                                + Math.min(op.optInt("timeout_ms", 12000), 60000);
                        int[] xy = null;
                        while (System.currentTimeMillis() < deadline) {
                            String xml = dumpXml(); dumps++;
                            xy = findInDump(xml, text, exact, index);
                            if (xy == null) xy = findInA11y(text, exact, index);
                            if (xy != null) break;
                            Thread.sleep(500);
                        }
                        checkpoints++;
                        if (xy == null) {
                            if ("tap_text_optional".equals(kind)) {
                                st.put("skipped", true); break;
                            }
                            throw new IllegalStateException("dump_text_not_found: " + text);
                        }
                        st.put("x", xy[0]); st.put("y", xy[1]);
                        if (!"wait_text".equals(kind)) {
                            gateInputCommand("input tap " + xy[0] + " " + xy[1]);
                            shellRawRetry("input tap " + xy[0] + " " + xy[1]);
                        }
                        break;
                    }
                    case "sheet_finish": {
                        checkpoints++;
                        Object[] r = sheetFinish(Math.min(
                                op.optInt("timeout_ms", 45000), 90000));
                        dumps += (Integer) r[2];
                        st.put("min_qty_branches", (Integer) r[1]);
                        if (!(Boolean) r[0]) {
                            st.put("screen_texts", String.valueOf(r[3]));
                            throw new IllegalStateException("sheet_finish_timeout");
                        }
                        break;
                    }
                    case "cart_badge": {
                        checkpoints++;
                        Object[] r = cartBadge(); dumps++;
                        st.put("cart_badge", (Integer) r[0]);
                        st.put("badge_candidates", String.valueOf(r[1]));
                        break;
                    }
                    default:
                        throw new IllegalArgumentException("bad_one_cue_op: " + kind);
                }
                st.put("ok", true);
            } catch (Exception e) {
                st.put("ok", false);
                st.put("error", String.valueOf(e.getMessage()));
                st.put("elapsed_ms", System.currentTimeMillis() - s0);
                steps.put(st);
                JSONObject o = new JSONObject();
                o.put("ok", false); o.put("steps", steps);
                o.put("dumps", dumps); o.put("checkpoints", checkpoints);
                o.put("snapshot_count", 0);
                o.put("total_elapsed_ms", System.currentTimeMillis() - t0);
                o.put("failed_op", i);
                return o;
            }
            st.put("elapsed_ms", System.currentTimeMillis() - s0);
            steps.put(st);
        }
        JSONObject o = new JSONObject();
        o.put("ok", true); o.put("steps", steps);
        o.put("dumps", dumps); o.put("checkpoints", checkpoints);
        o.put("snapshot_count", 0);
        o.put("total_elapsed_ms", System.currentTimeMillis() - t0);
        return o;
    }

    /**
     * 끊긴 연결 재사용 복구: 유휴/설치 뒤 isConnected가 true여도
     * 실제 스트림은 닫혀 있을 수 있다(Stream closed 실측). 읽기 전용
     * 명령만 끊고 다시 붙어 1회 재시도한다. input 계열은 중복 실행
     * 위험이 있어 재시도하지 않는다.
     */
    private String shellRawRetry(String command) throws Exception {
        try {
            return shellRaw(command);
        } catch (java.io.IOException e) {
            String c = command.trim();
            boolean readOnly = c.equals("id") || c.startsWith("getprop ")
                    || c.startsWith("settings get ")
                    || c.equals("dumpsys accessibility")
                    || c.startsWith("uiautomator dump ")
                    || c.startsWith("cat /sdcard/nyangson_dump")
                    || c.equals("cmd package list packages");
            if (!readOnly) throw e;
            java.io.IOException last = e;
            for (int attempt = 0; attempt < 2; attempt++) {
                try {
                    disconnectQuietly();
                    Thread.sleep(1000);
                    ensureAwake();
                    connectInternal();
                    return shellRaw(command);
                } catch (java.io.IOException e2) {
                    last = e2;
                }
            }
            throw last;
        }
    }

    private String shellRaw(String command) throws Exception {
        AdbStream stream = openStream("shell:" + command);
        // settings get처럼 스트림이 안 닫히는 명령 실측(2026-12-31):
        // 읽기 스레드+상한으로 끊고, 상한 초과는 실패로 보고한다.
        final ByteArrayOutputStream buf = new ByteArrayOutputStream();
        final Exception[] readError = new Exception[1];
        Thread reader = new Thread(() -> {
            try {
                InputStream in = stream.openInputStream();
                byte[] chunk = new byte[4096];
                int n;
                while ((n = in.read(chunk)) >= 0) {
                    synchronized (buf) { buf.write(chunk, 0, n); }
                    if (buf.size() > MAX_OUTPUT * 2) break;
                }
            } catch (Exception e) {
                readError[0] = e;
            }
        }, "nyangson-adb-read");
        reader.setDaemon(true);
        reader.start();
        reader.join(10_000);
        try { stream.close(); } catch (Exception ignored) {}
        if (reader.isAlive()) {
            disconnectQuietly();
            throw new java.io.IOException("adb_shell_timeout_10s: " + command);
        }
        if (readError[0] != null && buf.size() == 0) {
            // input tap/swipe/keyevent는 출력이 없고 스트림이 먼저 닫혀
            // Stream closed로 오는 경우가 실측됐다. 실행 자체는 됐으므로
            // 빈 출력 성공으로 본다(탭 결과는 다음 체크포인트에서 검증).
            String c = command.trim();
            boolean inputCmd = c.startsWith("input tap ")
                    || c.startsWith("input swipe ")
                    || c.startsWith("input keyevent ");
            if (!inputCmd) throw readError[0];
        }
        synchronized (buf) { return buf.toString("UTF-8"); }
    }

    /** 127.0.0.1:5555 리스너가 실제로 열려 있는지 소켓으로 확인한다. */
    static boolean fixed5555Listening() {
        try (java.net.Socket s = new java.net.Socket()) {
            s.connect(new java.net.InetSocketAddress("127.0.0.1", 5555), 1500);
            return true;
        } catch (Exception e) {
            return false;
        }
    }

    /**
     * 5555 고정 모드(2027-01-01 사용자 결정): 체크박스 ON이면 즉시,
     * 부팅 복구 뒤에도 내장 ADB 연결로 adbd에 tcpip:5555 호스트 요청을
     * 보내 5555 리스너를 연다. Termux+Tasker 포트 스캔 대체.
     * getprop만 보고 already_fixed로 끝내지 않는다 — 무선디버깅 토글이
     * service.adb.tcp.port를 0으로 되돌리고 리스너가 죽은 실측이 있어,
     * 실제 소켓 리스닝까지 확인해야 고정 완료다.
     * tcpip 실행 시 adbd가 재시작돼 내장 연결이 끊기므로 재접속을 시도하고,
     * 재접속 실패해도 5555 리스닝이 확인되면 성공으로 보고한다.
     */
    JSONObject applyFixed5555(boolean on) throws Exception {
        Booster.setFixed5555(ctx, on);
        JSONObject o = new JSONObject();
        o.put("ok", true);
        o.put("fixed_5555", on);
        if (!on) {
            Booster.recordFixed5555(ctx, "off");
            o.put("result", "off");
            o.put("listening_5555", fixed5555Listening());
            o.put("note", "고정 모드만 껐어요. 이미 열린 5555 리스너는 재부팅/무선디버깅 토글까지 남을 수 있어요.");
            return o;
        }
        ensureAwake();
        if (!isConnected()) connectInternal();
        String tcpPort = "";
        try { tcpPort = shellRaw("getprop service.adb.tcp.port").trim(); }
        catch (Exception ignored) {}
        if ("5555".equals(tcpPort) && fixed5555Listening()) {
            Booster.recordFixed5555(ctx, "already_fixed");
            o.put("result", "already_fixed");
            o.put("listening_5555", true);
            o.put("tcp_port", tcpPort);
            return o;
        }
        // adbd에 tcpip:5555 서비스 요청. 응답을 짧게 읽고 끊긴다.
        String response = "";
        try {
            AdbStream stream = openStream("tcpip:5555");
            final ByteArrayOutputStream buf = new ByteArrayOutputStream();
            Thread reader = new Thread(() -> {
                try {
                    InputStream in = stream.openInputStream();
                    byte[] chunk = new byte[1024];
                    int n;
                    while ((n = in.read(chunk)) >= 0) {
                        synchronized (buf) { buf.write(chunk, 0, n); }
                        if (buf.size() > 4096) break;
                    }
                } catch (Exception ignored) {}
            }, "nyangson-adb-tcpip");
            reader.setDaemon(true);
            reader.start();
            reader.join(5000);
            try { stream.close(); } catch (Exception ignored) {}
            synchronized (buf) { response = buf.toString("UTF-8").trim(); }
        } catch (Exception e) {
            // adbd 재시작으로 스트림이 끊기는 것은 정상 경로다.
            response = "stream_closed:" + e.getMessage();
        }
        disconnectQuietly();
        boolean listening = false;
        long deadline = System.currentTimeMillis() + 15000;
        while (System.currentTimeMillis() < deadline) {
            if (fixed5555Listening()) { listening = true; break; }
            Thread.sleep(500);
        }
        // 내장 연결 복구 시도: TLS 랜덤 포트 먼저, 안 되면 5555로.
        String reconnect = "not_tried";
        try {
            Thread.sleep(1000);
            ensureAwake();
            connectInternal();
            reconnect = isConnected() ? "reconnected" : "failed";
        } catch (Exception e1) {
            try {
                disconnectQuietly();
                if (tryConnectPort(5555)) reconnect = "reconnected_via_5555";
                else reconnect = "failed:" + e1.getMessage();
            } catch (Exception e2) {
                reconnect = "failed:" + e2.getMessage();
            }
        }
        String afterPort = "";
        if (isConnected()) {
            try { afterPort = shellRaw("getprop service.adb.tcp.port").trim(); }
            catch (Exception ignored) {}
        }
        if (!listening) listening = fixed5555Listening();
        String result = listening ? "applied" : "failed";
        Booster.recordFixed5555(ctx, listening ? result
                : "fixed_5555_failed: tcp_port_after=" + afterPort);
        o.put("ok", listening);
        o.put("result", result);
        o.put("listening_5555", listening);
        o.put("tcp_port_before", tcpPort);
        o.put("tcp_port_after", afterPort);
        o.put("tcpip_response", response);
        o.put("reconnect", reconnect);
        o.put("adb_connected", isConnected());
        if (!listening) {
            throw new IllegalStateException(
                    "fixed_5555_failed: tcp_port_after=" + afterPort
                    + " response=" + response);
        }
        return o;
    }

    /** 자기 자신에게 WRITE_SECURE_SETTINGS 부여 (재부팅 복구·접근성 복구용). */
    JSONObject grantSelf() throws Exception {
        if (ctx.checkSelfPermission("android.permission.WRITE_SECURE_SETTINGS")
                == PackageManager.PERMISSION_GRANTED) {
            JSONObject o = new JSONObject();
            o.put("ok", true);
            o.put("already_granted", true);
            return o;
        }
        ensureAwake(); if (!isConnected()) connectInternal();
        shellRaw("pm grant com.binu.nyangson "
                + "android.permission.WRITE_SECURE_SETTINGS");
        boolean granted = ctx.checkSelfPermission(
                "android.permission.WRITE_SECURE_SETTINGS")
                == PackageManager.PERMISSION_GRANTED;
        JSONObject o = new JSONObject();
        o.put("ok", granted);
        o.put("write_secure_settings_granted", granted);
        if (!granted) {
            throw new IllegalStateException("grant_self_failed: "
                    + "샤오미/HyperOS는 \"USB 디버깅(보안 설정)\" 토글이 "
                    + "추가로 필요할 수 있어요");
        }
        return o;
    }


    /**
     * 재부팅 후 자동 재페어링. 최초 페어링 자동화는 금지다 — 사람이
     * 한 번 페어링한 기기(booster_adb_paired=true)에서만, 화면 잠금
     * 해제 상태이고 냥손 접근성이 살아 있을 때만 실행한다. 시도와
     * 결과는 prefs에 기록하고 알림으로 보고한다. 코드는 저장하지 않는다.
     */
    /** 무선 디버깅 현재값. 설정 화면을 열지 않고 값으로만 본다. */
    private boolean wirelessDebuggingOn() {
        return Settings.Global.getInt(ctx.getContentResolver(),
                "adb_wifi_enabled", 0) == 1;
    }

    /**
     * 무선 디버깅이 꺼져 있으면 화면 스크롤 탐색을 시작하지 않는다.
     * WRITE_SECURE_SETTINGS가 있으면 값으로 직접 켜고, 못 켜면
     * 사유를 기록하고 멈춘다. 개발자 옵션 목록에서 페어링 항목을
     * 찾는 헛스크롤 금지(2027-01-02 S23 FE 실측: 삼성은 USB/무선
     * 디버깅 행을 접근성 트리에서 숨겨 목록 탐색이 영원히 실패한다).
     */
    private boolean ensureWirelessDebuggingOn() throws Exception {
        if (wirelessDebuggingOn()) return true;
        if (ctx.checkSelfPermission("android.permission.WRITE_SECURE_SETTINGS")
                != PackageManager.PERMISSION_GRANTED) {
            recordRepair("wireless_debugging_off_no_permission_skip");
            return false;
        }
        Settings.Global.putInt(ctx.getContentResolver(), "adb_wifi_enabled", 1);
        long deadline = System.currentTimeMillis() + 5000;
        while (System.currentTimeMillis() < deadline) {
            if (wirelessDebuggingOn()) return true;
            Thread.sleep(200);
        }
        recordRepair("wireless_debugging_on_failed_skip");
        return false;
    }

    private boolean tapPairingLabel(HandService hand, String[] labels) {
        for (String label : labels) {
            try {
                hand.tapText(label, true);
                Thread.sleep(2000);
                return true;
            } catch (Exception ignored) {}
        }
        return false;
    }

    boolean autoRepairAfterBoot() {
        String result;
        try {
            // consent(2단계 고급 부스터 허용)가 꺼져 있으면 자동 복구는
            // 정상적으로 안 돈다. 화면을 열거나 스크롤하지 않는다.
            if (!Booster.consent(ctx)) {
                recordRepair("consent_off_skip");
                return false;
            }
            if (!Booster.adbPaired(ctx)) return false;
            // 설정창은 마지막 수단이다(2027-01-02 형님 지시: 붙으면
            // 디버깅 창은 꺼줘, 화면 방해 금지). 페어링 키가 있는
            // 기기는 백그라운드 무선디버깅 켜기+mDNS/스캔 접속이
            // 먼저고, 설정창 재페어링은 부팅 재시도 마지막 회차에만
            // 연다. 그전 회차는 화면 안 열고 재시도 알람에 맡긴다.
            int attempt = Config.prefs(ctx)
                    .getInt("booster_boot_retry_attempt", 0);
            if (attempt < 4) {
                recordRepair("paired_background_retry_skip_settings");
                return false;
            }
            if (!ensureWirelessDebuggingOn()) return false;
            android.app.KeyguardManager km = ctx.getSystemService(
                    android.app.KeyguardManager.class);
            if (km != null && km.isKeyguardLocked()) {
                recordRepair("locked_skip");
                return false;
            }
            HandService hand = HandService.instance;
            if (hand == null) {
                recordRepair("accessibility_dead_skip");
                return false;
            }
            Booster.openScreen(ctx, "wireless_debug");
            Thread.sleep(2500);
            // 페어링 항목은 개발자 옵션 목록이 아니라 무선 디버깅
            // 하위 화면 안에 있다. 목록에서 스크롤로 찾지 않는다.
            // 순서: 페어링 항목 직접 탭 → "무선 디버깅" 행 텍스트를
            // 눌러 하위 화면 진입(토글 스위치는 누르지 않는다) →
            // 하위 화면 안에서만 짧게 스크롤 탐색.
            String[] labels = {"페어링 코드로 기기 페어링",
                    "Pair device with pairing code"};
            boolean opened = tapPairingLabel(hand, labels);
            if (!opened) {
                boolean entered = false;
                for (String row : new String[]{"무선 디버깅", "Wireless debugging"}) {
                    try {
                        hand.tapText(row, true);
                        entered = true;
                        Thread.sleep(2000);
                        break;
                    } catch (Exception ignored) {}
                }
                if (!entered) {
                    // 삼성 등 일부 기기는 USB/무선 디버깅 행을 접근성
                    // 트리에서 숨긴다(2027-01-02 S23 FE 실측). 행이
                    // 안 보이면 스크롤 헛탐색 없이 멈추고 기록한다.
                    recordRepair("pairing_row_hidden_skip");
                    return false;
                }
                opened = tapPairingLabel(hand, labels);
                if (!opened) {
                    for (String label : labels) {
                        try {
                            hand.scrollFind(label, 3, "down", "tap",
                                    false, "", false);
                            opened = true;
                            Thread.sleep(2000);
                            break;
                        } catch (Exception ignored) {}
                    }
                }
            }
            if (!opened) {
                recordRepair("pairing_screen_not_found");
                return false;
            }
            String code = null;
            int dialogPort = -1;
            for (int i = 0; i < 10 && code == null; i++) {
                JSONObject snap = hand.snapshot("compact", 200);
                String[] found = extractPairingCodeAndPort(snap);
                if (found != null) {
                    code = found[0];
                    dialogPort = Integer.parseInt(found[1]);
                } else Thread.sleep(1000);
            }
            if (code == null) {
                recordRepair("pairing_code_not_found");
                return false;
            }
            pairWithCode(code, dialogPort);
            result = isConnected() ? "repaired_connected" : "paired_not_connected";
            recordRepair(result);
            Booster.notifyResult(ctx, "냥손 내장 ADB 자가 복구",
                    "재부팅 후 자동 재페어링 결과: " + result);
            return isConnected();
        } catch (Exception e) {
            recordRepair("failed: " + e.getMessage());
            return false;
        }
    }

    /**
     * 다이얼로그 스냅샷에서 코드와 포트를 회수한다. 스냅샷 전체 첫
     * 6자리 숫자를 집지 않는다: 노드 텍스트가 정확히 6자리인 후보만,
     * 페어링 문맥(코드/페어링/IP 주소 라벨)이 화면에 있을 때만,
     * 후보가 하나로 유일할 때만 인정한다. 포트는 IP:포트 형태에서만.
     */
    static String[] extractPairingCodeAndPort(JSONObject snap) {
        try {
            org.json.JSONArray nodes = snap.optJSONArray("nodes");
            if (nodes == null) nodes = snap.optJSONArray("touchable");
            if (nodes == null) return null;
            boolean context = false;
            java.util.Set<String> codes = new java.util.HashSet<>();
            int port = -1;
            java.util.regex.Pattern ipPort = java.util.regex.Pattern
                    .compile("(\\d{1,3}(?:\\.\\d{1,3}){3}):(\\d{2,5})");
            for (int i = 0; i < nodes.length(); i++) {
                JSONObject n = nodes.optJSONObject(i);
                if (n == null) continue;
                String text = (n.optString("text", "") + " "
                        + n.optString("desc", "")).trim();
                if (text.contains("페어링") || text.contains("pairing")
                        || text.contains("Pairing") || text.contains("코드")
                        || text.contains("IP 주소")) context = true;
                if (text.matches("\\d{6}")) codes.add(text);
                java.util.regex.Matcher m = ipPort.matcher(text);
                if (m.find()) {
                    int p = Integer.parseInt(m.group(2));
                    if (p > 0 && p < 65536) port = p;
                }
            }
            if (!context || codes.size() != 1) return null;
            return new String[]{codes.iterator().next(),
                    String.valueOf(port)};
        } catch (Exception e) {
            return null;
        }
    }

    private void recordRepair(String result) {
        Config.prefs(ctx).edit()
                .putString("booster_last_repair_result", result)
                .putLong("booster_last_repair_at", System.currentTimeMillis())
                .apply();
    }

    /**
     * 재부팅 복구: 권한이 있으면 무선 디버깅을 스스로 다시 켜고 재접속한다.
     * Wi-Fi 연결보다 먼저 시도하면 실패하므로 호출 쪽이 재시도한다.
     */
    boolean recoverAfterBoot() {
        try {
            if (!Booster.consent(ctx)) {
                recordRepair("consent_off_skip");
                return false;
            }
            if (ctx.checkSelfPermission("android.permission.WRITE_SECURE_SETTINGS")
                    == PackageManager.PERMISSION_GRANTED
                    && Settings.Global.getInt(ctx.getContentResolver(),
                            "adb_wifi_enabled", 0) != 1) {
                Settings.Global.putInt(ctx.getContentResolver(),
                        "adb_wifi_enabled", 1);
                Thread.sleep(2000);
            }
            try {
                connectInternal();
            } catch (Exception connectFailed) {
                // 재부팅 재페어링 자동(2026-12-31 사용자 결정): 최초
                // 페어링을 사람이 마친 기기(adb_paired)만, 잠금 해제+
                // 접근성 생존 조건에서 코드 화면을 열어 자동 입력한다.
                if (!autoRepairAfterBoot()) throw connectFailed;
            }
            if (isConnected()) {
                // 재부팅으로 접근성이 꺼졌으면 자기 항목만 병합해 되켠다.
                try {
                    ensureAccessibilityEnabled();
                } catch (Exception ignored) {}
                // 5555 고정 모드면 부팅 복구 뒤 tcpip:5555 재적용.
                if (Booster.fixed5555(ctx)) {
                    try { applyFixed5555(true); } catch (Exception ignored) {}
                }
            }
            boolean ok = isConnected() || fixed5555Listening();
            if (ok) closeSettingsIfForeground();
            return ok;
        } catch (Exception e) {
            return false;
        }
    }

    /**
     * 붙으면 디버깅 설정창은 꺼준다(2027-01-02 형님 지시). 설정 앱이
     * 전경일 때만 홈으로 복귀하고, 다른 앱 사용 중이면 건드리지 않는다.
     */
    void closeSettingsIfForeground() {
        try {
            HandService hand = HandService.instance;
            if (hand == null) return;
            String cur = hand.currentPackage();
            if ("com.android.settings".equals(cur)) {
                hand.global(android.accessibilityservice.AccessibilityService
                        .GLOBAL_ACTION_HOME);
                recordRepair("settings_closed_home");
            }
        } catch (Exception ignored) {}
    }
}
