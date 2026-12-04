package io.droidlatch.bridge;

import android.app.Notification;
import android.app.NotificationChannel;
import android.app.NotificationManager;
import android.app.PendingIntent;
import android.app.Service;
import android.content.Intent;
import android.content.SharedPreferences;
import android.net.nsd.NsdManager;
import android.net.nsd.NsdServiceInfo;
import android.net.wifi.WifiManager;
import android.os.Handler;
import android.os.IBinder;
import android.os.Looper;
import android.os.SystemClock;
import java.io.DataInputStream;
import java.io.File;
import java.net.InetAddress;
import java.net.InetSocketAddress;
import java.net.NetworkInterface;
import java.net.Socket;
import java.nio.ByteBuffer;
import java.nio.ByteOrder;
import java.nio.charset.StandardCharsets;
import java.nio.file.Files;
import java.nio.file.Path;
import java.util.concurrent.Executors;
import java.util.concurrent.ScheduledExecutorService;
import java.util.concurrent.TimeUnit;
import java.util.concurrent.atomic.AtomicBoolean;

public final class BridgeService extends Service {
    static volatile String status = "尚未启动";
    private volatile boolean alive;
    private volatile Profile configured;
    private Profile running;
    private int runningPort;
    private int runningPair;
    private PairDiscovery pairingDiscovery;
    private volatile int temporaryPair;
    private volatile long pairUntil;
    private ScheduledExecutorService worker;
    private final Object processLock = new Object();
    private Process frpc;
    private final Handler main = new Handler(Looper.getMainLooper());
    private volatile int discoveredPort;
    private volatile String discoveredName;
    private NsdManager nsd;
    private boolean discovering;
    private WifiManager.MulticastLock multicast;
    private final AtomicBoolean resolving = new AtomicBoolean();

    @Override public void onCreate() {
        super.onCreate();
        alive = true;
        worker = Executors.newSingleThreadScheduledExecutor();
        nsd = getSystemService(NsdManager.class);
        worker.scheduleWithFixedDelay(this::tick, 0, 6, TimeUnit.SECONDS);
    }

    @Override public int onStartCommand(Intent intent, int flags, int startId) {
        NotificationManager nm = getSystemService(NotificationManager.class);
        nm.createNotificationChannel(new NotificationChannel("bridge", "DroidLatch 桥接", NotificationManager.IMPORTANCE_LOW));
        PendingIntent open = PendingIntent.getActivity(this, 0, new Intent(this, MainActivity.class), PendingIntent.FLAG_IMMUTABLE);
        startForeground(1, new Notification.Builder(this, "bridge").setSmallIcon(android.R.drawable.stat_sys_upload)
            .setContentTitle("DroidLatch 桥接").setContentText("点此查看状态或停止").setContentIntent(open).setOngoing(true).build());
        try {
            SharedPreferences s = getSharedPreferences("setup", MODE_PRIVATE);
            configured = new Profile(s.getString("host", ""), s.getString("profile", ""), s.getInt("manual", 0));
            status = "正在检查本机无线调试";
            stopPairDiscovery();
            if (intent != null && "auto-pairing".equals(intent.getAction())) {
                temporaryPair = 0;
                if (configured.pairingProxy.isEmpty()) {
                    pairUntil = 0;
                    status = "设备配置没有配对通道。";
                    return START_NOT_STICKY;
                }
                pairUntil = SystemClock.elapsedRealtime() + 120000;
                startPairDiscovery();
            } else if (intent != null && "pairing".equals(intent.getAction())) {
                int requested = intent.getIntExtra("port", 0);
                if (!configured.pairingProxy.isEmpty() && 1024 <= requested && requested <= 65535 && requested != 5555 && requested != 5037) {
                    temporaryPair = requested;
                    pairUntil = SystemClock.elapsedRealtime() + 90000;
                    worker.schedule(this::tick, 90, TimeUnit.SECONDS);
                } else {
                    status = "设备配置未授权临时配对桥接，或端口不正确。";
                    return START_NOT_STICKY;
                }
            } else {
                pairUntil = 0;
                temporaryPair = 0;
            }
            if (configured.manualPort == 0) restartDiscovery();
            else stopDiscovery();
            worker.execute(this::tick);
        } catch (Exception error) { stopSelf(); }
        return START_NOT_STICKY;
    }

    private void startPairDiscovery() {
        if (nsd == null) return;
        PairDiscovery listener = new PairDiscovery();
        pairingDiscovery = listener;
        try {
            WifiManager wifi = getApplicationContext().getSystemService(WifiManager.class);
            if (wifi != null) {
                listener.lock = wifi.createMulticastLock("droidlatch-pair");
                listener.lock.setReferenceCounted(false);
                listener.lock.acquire();
            }
            nsd.discoverServices("_adb-tls-pairing._tcp.", NsdManager.PROTOCOL_DNS_SD, listener);
        } catch (RuntimeException error) { stopPairDiscovery(); }
        main.postDelayed(() -> {
            if (pairingDiscovery != listener) return;
            stopPairDiscovery();
            temporaryPair = 0;
            pairUntil = 0;
            worker.execute(this::tick);
        }, 120000);
    }

    private void stopPairDiscovery() {
        PairDiscovery listener = pairingDiscovery;
        pairingDiscovery = null;
        if (listener == null) return;
        try { nsd.stopServiceDiscovery(listener); } catch (RuntimeException error) { }
        if (listener.lock != null && listener.lock.isHeld()) listener.lock.release();
    }

    // NSD callbacks are dispatched onto main. Reject remote devices even if they
    // are advertising the same service type on the trusted Wi-Fi network.
    private final class PairDiscovery implements NsdManager.DiscoveryListener {
        WifiManager.MulticastLock lock;
        String active;
        final java.util.Set<String> seen = new java.util.HashSet<>();
        @Override public void onStartDiscoveryFailed(String type, int error) {
            main.post(() -> { if (pairingDiscovery == this) stopPairDiscovery(); });
        }
        @Override public void onStopDiscoveryFailed(String type, int error) { }
        @Override public void onDiscoveryStarted(String type) { }
        @Override public void onDiscoveryStopped(String type) { }
        @Override public void onServiceLost(NsdServiceInfo item) {
            main.post(() -> {
                if (pairingDiscovery != this) return;
                String name = item.getServiceName();
                seen.remove(name);
                if (name.equals(active)) {
                    active = null;
                    temporaryPair = 0;
                    worker.execute(BridgeService.this::tick);
                }
            });
        }
        @Override public void onServiceFound(NsdServiceInfo item) {
            main.post(() -> {
                String name = item.getServiceName();
                if (pairingDiscovery != this || !seen.add(name)) return;
                resolve(item, 2);
            });
        }
        private void resolve(NsdServiceInfo item, int retries) {
            String name = item.getServiceName();
            if (pairingDiscovery != this || !seen.contains(name)) return;
            try {
                nsd.resolveService(item, new NsdManager.ResolveListener() {
                    @Override public void onResolveFailed(NsdServiceInfo info, int error) {
                        if (retries > 0) main.postDelayed(() -> resolve(item, retries - 1), 450);
                    }
                    @Override public void onServiceResolved(NsdServiceInfo info) {
                        main.post(() -> {
                            if (pairingDiscovery != PairDiscovery.this || !seen.contains(name)
                                    || SystemClock.elapsedRealtime() >= pairUntil) return;
                            try {
                                InetAddress ip = info.getHost();
                                int port = info.getPort();
                                if (ip == null || ip.isAnyLocalAddress()
                                        || (!ip.isLoopbackAddress() && NetworkInterface.getByInetAddress(ip) == null)
                                        || port < 1024 || port > 65535 || port == 5555 || port == 5037) return;
                                active = name;
                                temporaryPair = port;
                                worker.execute(BridgeService.this::tick);
                            } catch (Exception error) { }
                        });
                    }
                });
            } catch (RuntimeException error) { }
        }
    }

    private final Runnable releaseMulticast = () -> {
        if (multicast != null && multicast.isHeld()) multicast.release();
    };

    private void restartDiscovery() {
        if (!alive || nsd == null || discovering) return;
        discovering = true;
        try {
            WifiManager wifi = getApplicationContext().getSystemService(WifiManager.class);
            if (wifi != null) {
                if (multicast == null) {
                    multicast = wifi.createMulticastLock("droidlatch-setup");
                    multicast.setReferenceCounted(false);
                }
                multicast.acquire();
                main.removeCallbacks(releaseMulticast);
                main.postDelayed(releaseMulticast, 10000);
            }
            nsd.discoverServices("_adb-tls-connect._tcp.", NsdManager.PROTOCOL_DNS_SD, discovery);
        } catch (RuntimeException error) { discovering = false; releaseMulticast.run(); }
    }

    private void stopDiscovery() {
        if (discovering) {
            try { nsd.stopServiceDiscovery(discovery); } catch (RuntimeException error) { }
        }
        discovering = false;
        main.removeCallbacks(releaseMulticast);
        releaseMulticast.run();
    }

    private final NsdManager.DiscoveryListener discovery = new NsdManager.DiscoveryListener() {
        @Override public void onStartDiscoveryFailed(String type, int error) { main.post(BridgeService.this::stopDiscovery); }
        @Override public void onStopDiscoveryFailed(String type, int error) { }
        @Override public void onDiscoveryStarted(String type) { }
        @Override public void onDiscoveryStopped(String type) { }
        @Override public void onServiceLost(NsdServiceInfo item) {
            if (item.getServiceName().equals(discoveredName)) discoveredPort = 0;
        }
        @Override public void onServiceFound(NsdServiceInfo item) {
            if (!alive || !resolving.compareAndSet(false, true)) return;
            try {
                nsd.resolveService(item, new NsdManager.ResolveListener() {
                    @Override public void onResolveFailed(NsdServiceInfo info, int error) { resolving.set(false); }
                    @Override public void onServiceResolved(NsdServiceInfo info) {
                        resolving.set(false);
                        try {
                            InetAddress ip = info.getHost();
                            if (alive && ip != null && (ip.isLoopbackAddress() || NetworkInterface.getByInetAddress(ip) != null)) {
                                discoveredName = info.getServiceName();
                                discoveredPort = info.getPort();
                            }
                        } catch (Exception error) { }
                    }
                });
            } catch (RuntimeException error) { resolving.set(false); }
        }
    };

    private static boolean wirelessAdb(int port) {
        if (port < 1024 || port > 65535 || port == 5555 || port == 5037) return false;
        try (Socket conn = new Socket()) {
            conn.connect(new InetSocketAddress("127.0.0.1", port), 1200);
            conn.setSoTimeout(1500);
            byte[] banner = {'h', 'o', 's', 't', ':', ':', 0};
            int checksum = 0;
            for (byte b : banner) checksum += b & 255;
            int cnxn = 0x4e584e43, stls = 0x534c5453;
            conn.getOutputStream().write(ByteBuffer.allocate(24 + banner.length).order(ByteOrder.LITTLE_ENDIAN)
                .putInt(cnxn).putInt(0x01000000).putInt(4096).putInt(banner.length).putInt(checksum)
                .putInt(~cnxn).put(banner).array());
            byte[] bytes = new byte[24];
            new DataInputStream(conn.getInputStream()).readFully(bytes);
            ByteBuffer h = ByteBuffer.wrap(bytes).order(ByteOrder.LITTLE_ENDIAN);
            return h.getInt() == stls && h.getInt() == 0x01000000 && h.getInt() == 0 && h.getInt() == 0 &&
                h.getInt() == 0 && h.getInt() == ~stls;
        } catch (Exception error) { return false; }
    }

    private int misses;
    private void tick() {
        Profile desired = configured;
        if (!alive || desired == null) return;
        int port = desired.manualPort == 0 ? discoveredPort : desired.manualPort;
        int pairPort = SystemClock.elapsedRealtime() < pairUntil && temporaryPair != port ? temporaryPair : 0;
        if (!wirelessAdb(port)) {
            stopChild();
            status = "本机无线调试未就绪。请检查系统开关；自动发现失败时，可输入设置主页面显示的连接端口。";
            if (desired.manualPort == 0 && ++misses % 5 == 0) main.post(() -> { stopDiscovery(); restartDiscovery(); });
            return;
        }
        misses = 0;
        synchronized (processLock) {
            if (frpc != null && frpc.isAlive() && running == desired && runningPort == port && runningPair == pairPort) {
                if (pairPort == 0 && SystemClock.elapsedRealtime() < pairUntil)
                    status = "等待系统配对弹窗，请保持弹窗打开并在电脑网页输入 6 位码。";
                return;
            }
        }
        stopChild();
        try {
            Path dir = getFilesDir().toPath();
            Path ca = dir.resolve("frp-ca.crt"), toml = dir.resolve("frpc.toml");
            Files.write(ca, desired.ca.getBytes(StandardCharsets.US_ASCII));
            Files.write(toml, desired.toml(ca, port, pairPort).getBytes(StandardCharsets.UTF_8));
            File binary = new File(getApplicationInfo().nativeLibraryDir, "libdroidlatch_frpc.so");
            Process p = new ProcessBuilder(binary.toString(), "verify", "-c", toml.toString())
                .redirectErrorStream(true).redirectOutput(new File("/dev/null")).start();
            try {
                if (!p.waitFor(5, TimeUnit.SECONDS) || p.exitValue() != 0) throw new IllegalStateException();
            } finally { if (p.isAlive()) p.destroyForcibly(); }
            synchronized (processLock) {
                if (!alive || desired != configured) return;
                frpc = new ProcessBuilder(binary.toString(), "-c", toml.toString())
                    .redirectErrorStream(true).redirectOutput(new File("/dev/null")).start();
                running = desired;
                runningPort = port;
                runningPair = pairPort;
            }
            status = pairPort != 0 ? "临时配对桥接已启动；约 90 秒后停止。不要在公开页面分享配对码。" :
                "已发现本机 TLS ADB 端口 " + port + "，中转已启动；服务器可达性以管理页探测为准。";
        } catch (Exception error) { status = "中转未就绪：请检查设备配置、FRP 版本或系统限制。"; }
    }

    private void stopChild() {
        synchronized (processLock) {
            if (frpc != null && frpc.isAlive()) frpc.destroyForcibly();
            frpc = null;
            running = null;
        }
    }

    @Override public void onDestroy() {
        alive = false;
        worker.shutdownNow();
        main.removeCallbacksAndMessages(null);
        stopDiscovery();
        stopPairDiscovery();
        stopChild();
        status = "桥接已停止；系统无线调试设置没有改动。";
        super.onDestroy();
    }

    @Override public IBinder onBind(Intent intent) { return null; }
}
