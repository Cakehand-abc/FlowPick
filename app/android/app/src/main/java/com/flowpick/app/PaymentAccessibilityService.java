package com.flowpick.app;

import android.accessibilityservice.AccessibilityService;
import android.view.accessibility.AccessibilityEvent;
import android.view.accessibility.AccessibilityNodeInfo;

import org.json.JSONObject;

import java.util.ArrayList;
import java.util.Arrays;
import java.util.List;
import java.util.Map;
import java.util.concurrent.ConcurrentHashMap;
import java.util.regex.Matcher;
import java.util.regex.Pattern;

/**
 * Strictly READ-ONLY accessibility observer for WeChat / Alipay payment receipt screens.
 * Never performs clicks, scrolls, or gestures; serves as fallback when notifications are muted.
 */
public class PaymentAccessibilityService extends AccessibilityService {
    private static final List<String> RECEIPT_MARKERS = Arrays.asList(
        "支付成功", "付款成功", "向商家付款", "交易成功", "扣款成功"
    );
    private static final List<String> IGNORE_MARKERS = Arrays.asList(
        "输入支付密码", "立即支付", "确认付款", "付款码", "扫一扫",
        "昨日", "昨天", "上周", "上月", "账单汇总", "消费汇总"
    );
    private static final Pattern YEN_AMOUNT_RE = Pattern.compile("(?:¥|￥)\\s*(\\d+(?:\\.\\d{1,2})?)");
    private static final Pattern YUAN_AMOUNT_RE = Pattern.compile("(\\d+\\.\\d{2})\\s*元");

    private final Map<String, Long> recentDedup = new ConcurrentHashMap<>();

    @Override
    public void onAccessibilityEvent(AccessibilityEvent event) {
        if (event == null || event.getPackageName() == null) {
            return;
        }
        String pkg = event.getPackageName().toString();
        if (!"com.tencent.mm".equals(pkg) && !"com.eg.android.AlipayGphone".equals(pkg)) {
            return;
        }

        AccessibilityNodeInfo root = getRootInActiveWindow();
        if (root == null) {
            return;
        }

        List<String> texts = new ArrayList<>();
        collectTexts(root, texts, 0);
        if (texts.isEmpty()) {
            return;
        }

        String joined = String.join(" ", texts);
        if (!containsAny(joined, RECEIPT_MARKERS) || containsAny(joined, IGNORE_MARKERS)) {
            return;
        }

        String amount = extractAmount(joined);
        if (amount == null) {
            return;
        }

        long nowMs = System.currentTimeMillis();
        String dedupKey = pkg + ":" + amount;
        Long prevMs = recentDedup.get(dedupKey);
        if (prevMs != null && (nowMs - prevMs) < 30_000L) {
            return;
        }
        recentDedup.put(dedupKey, nowMs);

        String sourceApp = "com.tencent.mm".equals(pkg) ? "wechat" : "alipay";
        String rawTitle = "wechat".equals(sourceApp) ? "微信支付已付款" : "支付宝已付款";
        String summary = joined.length() > 300 ? joined.substring(0, 300) : joined;
        String externalId = "a11y:" + sourceApp + ":" + (nowMs / 30_000L) + ":" + amount;

        try {
            JSONObject obj = new JSONObject();
            obj.put("externalId", externalId);
            obj.put("sourceApp", sourceApp);
            obj.put("rawTitle", rawTitle);
            obj.put("rawText", "已支付 " + amount + " 元 · " + summary);
            obj.put("capturedAt", BackendSyncHelper.toIsoUtc(nowMs));

            PaymentCaptureStore.enqueueEvent(this, obj);
            PaymentNotificationPlugin.emitEventIfActive(obj);
            if (!PaymentNotificationPlugin.isActive()
                && PaymentCaptureStore.isBackgroundUploadEnabled(this)) {
                BackendSyncHelper.uploadPaymentEventAsync(this, obj);
            }
        } catch (Exception ignored) {
        }
    }

    @Override
    public void onInterrupt() {
        // Read-only observer; no state cleanup required.
    }

    private static void collectTexts(AccessibilityNodeInfo node, List<String> out, int depth) {
        if (node == null || depth > 12 || out.size() >= 100) {
            return;
        }
        CharSequence txt = node.getText();
        if (txt != null) {
            String s = txt.toString().trim();
            if (!s.isEmpty()) {
                out.add(s);
            }
        } else {
            CharSequence desc = node.getContentDescription();
            if (desc != null) {
                String s = desc.toString().trim();
                if (!s.isEmpty()) {
                    out.add(s);
                }
            }
        }
        int childCount = node.getChildCount();
        for (int i = 0; i < childCount && out.size() < 100; i++) {
            AccessibilityNodeInfo child = node.getChild(i);
            if (child != null) {
                collectTexts(child, out, depth + 1);
            }
        }
    }

    private static boolean containsAny(String text, List<String> needles) {
        for (String n : needles) {
            if (text.contains(n)) {
                return true;
            }
        }
        return false;
    }

    private static String extractAmount(String text) {
        Matcher m1 = YEN_AMOUNT_RE.matcher(text);
        if (m1.find()) {
            return m1.group(1);
        }
        Matcher m2 = YUAN_AMOUNT_RE.matcher(text);
        if (m2.find()) {
            return m2.group(1);
        }
        return null;
    }
}
