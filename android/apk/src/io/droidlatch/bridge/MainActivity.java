package io.droidlatch.bridge;

import android.Manifest;
import android.app.Activity;
import android.content.Intent;
import android.content.SharedPreferences;
import android.content.pm.PackageManager;
import android.os.Build;
import android.os.Bundle;
import android.os.Handler;
import android.os.Looper;
import android.provider.Settings;
import android.text.InputType;
import android.view.WindowManager;
import android.widget.Button;
import android.widget.EditText;
import android.widget.LinearLayout;
import android.widget.ScrollView;
import android.widget.TextView;

public final class MainActivity extends Activity {
    private final Handler main = new Handler(Looper.getMainLooper());
    private TextView status;
    private final Runnable tick = new Runnable() {
        @Override public void run() { status.setText(BridgeService.status); main.postDelayed(this, 750); }
    };

    @Override public void onCreate(Bundle state) {
        super.onCreate(state);
        getWindow().addFlags(WindowManager.LayoutParams.FLAG_SECURE);
        SharedPreferences prefs = getSharedPreferences("setup", MODE_PRIVATE);
        ScrollView scroll = new ScrollView(this);
        LinearLayout page = new LinearLayout(this);
        page.setOrientation(LinearLayout.VERTICAL);
        page.setPadding(40, 40, 40, 40);
        scroll.addView(page);
        setContentView(scroll);

        TextView name = new TextView(this);
        name.setText("DroidLatch · 无 Root 桥接");
        name.setTextSize(24);
        page.addView(name);
        TextView hint = new TextView(this);
        hint.setText("Android 11+。先由机主开启系统无线调试。应用只接入本机的加密 ADB，不会替你开启调试或批准其他电脑。请从可信渠道取得设备配置。");
        page.addView(hint);
        EditText host = new EditText(this);
        host.setHint("服务器 IPv4 或域名（不含 http://）");
        host.setSingleLine();
        host.setInputType(InputType.TYPE_CLASS_TEXT | InputType.TYPE_TEXT_VARIATION_URI);
        host.setText(prefs.getString("host", ""));
        page.addView(host);
        EditText port = new EditText(this);
        port.setHint("本机无线调试连接端口（留空自动发现）");
        port.setSingleLine();
        port.setInputType(InputType.TYPE_CLASS_NUMBER);
        if (prefs.getInt("manual", 0) != 0) port.setText(Integer.toString(prefs.getInt("manual", 0)));
        page.addView(port);
        EditText profile = new EditText(this);
        profile.setHint(prefs.contains("profile") ? "已保存设备配置；留空复用" : "粘贴设备配置 JSON（不是 VPS 密码）");
        profile.setInputType(InputType.TYPE_CLASS_TEXT | InputType.TYPE_TEXT_VARIATION_VISIBLE_PASSWORD | InputType.TYPE_TEXT_FLAG_MULTI_LINE);
        profile.setMaxLines(4);
        page.addView(profile);

        Button settings = new Button(this);
        settings.setText("打开开发者选项");
        settings.setOnClickListener(view -> {
            try { startActivity(new Intent(Settings.ACTION_APPLICATION_DEVELOPMENT_SETTINGS)); }
            catch (Exception error) { startActivity(new Intent(Settings.ACTION_SETTINGS)); }
        });
        page.addView(settings);
        Button start = new Button(this);
        start.setText("保存并开始桥接");
        page.addView(start);
        Button stop = new Button(this);
        stop.setText("停止桥接");
        page.addView(stop);
        Button autoPair = new Button(this);
        autoPair.setText("准备网页配对并打开开发者选项");
        autoPair.setOnClickListener(view -> {
            if (!prefs.contains("profile")) {
                BridgeService.status = "请先保存设备配置并开始桥接。";
                return;
            }
            startForegroundService(new Intent(this, BridgeService.class).setAction("auto-pairing"));
            settings.performClick();
        });
        page.addView(autoPair);
        EditText pairPort = new EditText(this);
        pairPort.setHint("可选：系统弹窗里的临时配对端口（不是配对码）");
        pairPort.setInputType(InputType.TYPE_CLASS_NUMBER);
        pairPort.setSingleLine();
        page.addView(pairPort);
        Button pairing = new Button(this);
        pairing.setText("开启临时配对桥接（90 秒）");
        page.addView(pairing);
        status = new TextView(this);
        page.addView(status);

        start.setOnClickListener(view -> {
            try {
                String supplied = profile.getText().toString().trim();
                String raw = supplied.isEmpty() ? prefs.getString("profile", "") : supplied;
                String fixed = port.getText().toString().trim();
                Profile checked = new Profile(host.getText().toString(), raw, fixed.isEmpty() ? 0 : Integer.parseInt(fixed));
                prefs.edit().putString("host", checked.host).putString("profile", raw).putInt("manual", checked.manualPort).apply();
                profile.setText("");
                if (Build.VERSION.SDK_INT >= 33 && checkSelfPermission(Manifest.permission.POST_NOTIFICATIONS) != PackageManager.PERMISSION_GRANTED) {
                    requestPermissions(new String[]{Manifest.permission.POST_NOTIFICATIONS}, 1);
                }
                startForegroundService(new Intent(this, BridgeService.class));
            } catch (Exception error) { BridgeService.status = "配置不正确：检查主机、端口、公有 CA 和设备凭据。"; }
        });
        stop.setOnClickListener(view -> stopService(new Intent(this, BridgeService.class)));
        pairing.setOnClickListener(view -> {
            try {
                int requested = Integer.parseInt(pairPort.getText().toString());
                if (requested < 1024 || requested > 65535 || requested == 5555 || requested == 5037) throw new IllegalArgumentException();
                startForegroundService(new Intent(this, BridgeService.class).setAction("pairing").putExtra("port", requested));
                pairPort.setText("");
            } catch (Exception error) { BridgeService.status = "请输入系统显示的临时配对端口。"; }
        });
    }

    @Override protected void onResume() { super.onResume(); main.post(tick); }
    @Override protected void onPause() { main.removeCallbacks(tick); super.onPause(); }
}
