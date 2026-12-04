package io.droidlatch.bridge;

import java.io.ByteArrayInputStream;
import java.nio.charset.StandardCharsets;
import java.security.cert.CertificateFactory;
import java.security.cert.X509Certificate;
import java.nio.file.Path;
import org.json.JSONObject;

final class Profile {
    final String host, token, proxy, secret, ca, pairingProxy, pairingSecret;
    final int serverPort, manualPort;

    private static String require(String s, String pattern) {
        if (!s.matches(pattern)) throw new IllegalArgumentException("设备配置格式错误");
        return s;
    }

    Profile(String host, String json, int manualPort) throws Exception {
        if (json.length() > 24000) throw new IllegalArgumentException("设备配置过大");
        JSONObject p = new JSONObject(json);
        this.host = require(host.trim(), "[A-Za-z0-9][A-Za-z0-9.-]{0,252}");
        serverPort = p.optInt("server_port", 7000);
        token = require(p.getString("token"), "[A-Za-z0-9_-]{32,128}");
        proxy = require(p.getString("proxy"), "[a-z0-9][a-z0-9_-]{0,47}");
        secret = require(p.getString("secret"), "[A-Za-z0-9_-]{32,128}");
        pairingProxy = p.has("pairing_proxy") ? require(p.getString("pairing_proxy"), "[a-z0-9][a-z0-9_-]{0,47}") : "";
        pairingSecret = pairingProxy.isEmpty() ? "" : require(p.getString("pairing_secret"), "[A-Za-z0-9_-]{32,128}");
        ca = p.getString("ca_pem");
        if (pairingProxy.equals(proxy) || (!pairingProxy.isEmpty() && pairingSecret.equals(secret)) ||
                ca.length() > 12000 || serverPort < 1024 || serverPort > 65535 ||
                (manualPort != 0 && (manualPort < 1024 || manualPort > 65535))) {
            throw new IllegalArgumentException("端口或 CA 格式错误");
        }
        X509Certificate certificate = (X509Certificate) CertificateFactory.getInstance("X.509").generateCertificate(
            new ByteArrayInputStream(ca.getBytes(StandardCharsets.US_ASCII)));
        if (certificate.getBasicConstraints() < 0) throw new IllegalArgumentException("需要公有 CA 证书");
        certificate.checkValidity();
        this.manualPort = manualPort;
    }

    String toml(Path caPath, int localPort, int pairingPort) {
        String path = caPath.toString().replace("\\", "\\\\").replace("\"", "\\\"");
        return "serverAddr = \"" + host + "\"\nserverPort = " + serverPort +
            "\nloginFailExit = false\nlog.level = \"warn\"\nauth.method = \"token\"\n" +
            "auth.token = \"" + token + "\"\ntransport.tls.enable = true\ntransport.tls.serverName = \"" + host +
            "\"\ntransport.tls.trustedCaFile = \"" + path + "\"\n" + proxyConfig(proxy, secret, localPort) +
            ((pairingPort != 0 && !pairingProxy.isEmpty()) ? proxyConfig(pairingProxy, pairingSecret, pairingPort) : "");
    }

    private static String proxyConfig(String name, String key, int port) {
        return "\n[[proxies]]\nname = \"" + name + "\"\ntype = \"stcp\"\nsecretKey = \"" + key +
            "\"\nlocalIP = \"127.0.0.1\"\nlocalPort = " + port + "\n";
    }
}
