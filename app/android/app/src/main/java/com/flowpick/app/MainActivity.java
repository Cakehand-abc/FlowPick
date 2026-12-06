package com.flowpick.app;

import android.content.Intent;
import android.net.Uri;
import android.os.Bundle;
import android.util.Base64;
import android.webkit.WebView;
import android.widget.Toast;

import androidx.activity.OnBackPressedCallback;

import com.getcapacitor.BridgeActivity;

import java.io.ByteArrayOutputStream;
import java.io.InputStream;

public class MainActivity extends BridgeActivity {
    private long lastBackPressMs = 0L;

    @Override
    public void onCreate(Bundle savedInstanceState) {
        registerPlugin(PaymentNotificationPlugin.class);
        super.onCreate(savedInstanceState);
        BackgroundSyncWorker.schedule(this);
        handleSendIntent(getIntent());

        getOnBackPressedDispatcher().addCallback(this, new OnBackPressedCallback(true) {
            @Override
            public void handleOnBackPressed() {
                WebView webView = getBridge() != null ? getBridge().getWebView() : null;
                if (webView == null) {
                    finish();
                    return;
                }
                webView.evaluateJavascript(
                    "(function(){return window.location.hash||'';})()",
                    value -> {
                        String hash = value == null ? "" : value.replace("\"", "").trim();
                        boolean isRootTab = hash.isEmpty()
                            || "#/".equals(hash)
                            || "#/stats".equals(hash)
                            || "#/invest".equals(hash)
                            || "#/settings".equals(hash)
                            || "#/login".equals(hash);
                        if (!isRootTab) {
                            webView.evaluateJavascript("window.history.back()", null);
                            return;
                        }
                        long now = System.currentTimeMillis();
                        if (now - lastBackPressMs < 2000L) {
                            finish();
                        } else {
                            lastBackPressMs = now;
                            Toast.makeText(
                                MainActivity.this,
                                "再滑一次退出 FlowPick",
                                Toast.LENGTH_SHORT
                            ).show();
                        }
                    }
                );
            }
        });
    }

    @Override
    protected void onNewIntent(Intent intent) {
        super.onNewIntent(intent);
        setIntent(intent);
        handleSendIntent(intent);
    }

    private void handleSendIntent(Intent intent) {
        if (intent == null || !Intent.ACTION_SEND.equals(intent.getAction())) {
            return;
        }
        String type = intent.getType();
        if (type == null || !type.startsWith("image/")) {
            return;
        }
        Uri imageUri = intent.getParcelableExtra(Intent.EXTRA_STREAM);
        if (imageUri == null) {
            return;
        }
        try (InputStream is = getContentResolver().openInputStream(imageUri);
             ByteArrayOutputStream baos = new ByteArrayOutputStream()) {
            if (is == null) return;
            byte[] buf = new byte[4096];
            int n;
            int total = 0;
            while ((n = is.read(buf)) != -1) {
                total += n;
                if (total > 8 * 1024 * 1024) {
                    Toast.makeText(this, "图片超过 8MB 限制", Toast.LENGTH_SHORT).show();
                    return;
                }
                baos.write(buf, 0, n);
            }
            String mime = getContentResolver().getType(imageUri);
            if (mime == null || mime.isEmpty()) mime = type;
            String b64 = Base64.encodeToString(baos.toByteArray(), Base64.NO_WRAP);
            PaymentCaptureStore.savePendingSharedImage(this, b64, mime);
            PaymentNotificationPlugin.emitSharedImageIfActive(b64, mime);
        } catch (Exception ignored) {
        }
    }
}
