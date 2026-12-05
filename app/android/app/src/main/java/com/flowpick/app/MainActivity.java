package com.flowpick.app;

import android.os.Bundle;
import android.webkit.WebView;
import android.widget.Toast;

import androidx.activity.OnBackPressedCallback;

import com.getcapacitor.BridgeActivity;

public class MainActivity extends BridgeActivity {
    private long lastBackPressMs = 0L;

    @Override
    public void onCreate(Bundle savedInstanceState) {
        registerPlugin(PaymentNotificationPlugin.class);
        super.onCreate(savedInstanceState);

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
}
