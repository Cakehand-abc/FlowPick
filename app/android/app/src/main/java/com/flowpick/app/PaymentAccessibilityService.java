package com.flowpick.app;

import android.accessibilityservice.AccessibilityService;
import android.accessibilityservice.AccessibilityServiceInfo;
import android.content.Intent;
import android.graphics.Bitmap;
import android.hardware.HardwareBuffer;
import android.os.Build;
import android.util.Base64;
import android.view.Display;
import android.view.accessibility.AccessibilityEvent;
import android.view.accessibility.AccessibilityNodeInfo;

import androidx.annotation.NonNull;

import org.json.JSONObject;

import java.io.ByteArrayOutputStream;
import java.util.ArrayList;
import java.util.Arrays;
import java.util.List;
import java.util.Locale;
import java.util.Map;
import java.util.concurrent.ConcurrentHashMap;
import java.util.concurrent.atomic.AtomicBoolean;
import java.util.regex.Matcher;
import java.util.regex.Pattern;

/**
 * Strictly READ-ONLY accessibility observer for WeChat / Alipay payment receipt screens.
 * Primary zero-touch capture channel (never performs clicks, scrolls, or gestures).
 */
public class PaymentAccessibilityService extends AccessibilityService {
    private static final List<String> RECEIPT_MARKERS = Arrays.asList(
        "支付成功", "付款成功", "向商家付款", "交易成功", "扣款成功",
        "付款完成", "转账成功", "支付完成", "充值成功", "使用零钱支付",
        "微信支付凭证", "实付", "付款方式"
    );
    private static final List<String> PRE_PAY_IGNORE_MARKERS = Arrays.asList(
        "输入支付密码", "立即支付", "确认付款", "付款码", "扫一扫"
    );
    private static final List<String> RECAP_IGNORE_MARKERS = Arrays.asList(
        "昨日支出", "昨日入账", "记账日报", "上周", "上月", "账单汇总", "消费汇总"
    );
    private static final List<String> STRONG_RECEIPT_MARKERS = Arrays.asList(
        "使用零钱支付", "微信支付凭证", "支付成功", "付款成功", "支付完成", "付款完成"
    );
    private static final Pattern YEN_AMOUNT_RE = Pattern.compile("(?:¥|￥)\\s*(\\d+(?:\\.\\d{1,2})?)");
    private static final Pattern YUAN_AMOUNT_RE = Pattern.compile("(\\d+(?:\\.\\d{1,2})?)\\s*元");
    private static final Pattern SIGNED_DECIMAL_RE = Pattern.compile("(?<![\\d.])-(\\d+\\.\\d{2})(?!\\d)");
    private static final List<String> PAY_HINT_MARKERS = Arrays.asList(
        "返回商家", "完成支付", "支付详情", "账单详情"
    );
    private static volatile boolean serviceRunning = false;

    private final Map<String, Long> recentDedup = new ConcurrentHashMap<>();
    private final Map<String, Long> lastProbeLogMs = new ConcurrentHashMap<>();
    private final Map<String, Long> lastScreenshotMs = new ConcurrentHashMap<>();
    private final AtomicBoolean screenshotInFlight = new AtomicBoolean(false);

    public static boolean isServiceRunning() {
        return serviceRunning;
    }

    @Override
    protected void onServiceConnected() {
        super.onServiceConnected();
        serviceRunning = true;
        AccessibilityServiceInfo info = getServiceInfo();
        String pkgs = (info != null && info.packageNames != null) ? Arrays.toString(info.packageNames) : "null";
        int flags = info != null ? info.flags : -1;
        AppFileLogger.log(this, "A11Y", "service_connected flags=" + flags + " pkgs=" + pkgs);
    }

    @Override
    public boolean onUnbind(Intent intent) {
        serviceRunning = false;
        AppFileLogger.log(this, "A11Y", "service_unbound");
        return super.onUnbind(intent);
    }

    @Override
    public void onDestroy() {
        serviceRunning = false;
        AppFileLogger.log(this, "A11Y", "service_destroyed");
        super.onDestroy();
    }

    @Override
    public void onAccessibilityEvent(AccessibilityEvent event) {
        if (event == null || event.getPackageName() == null) {
            return;
        }
        String pkg = event.getPackageName().toString();
        if (!"com.tencent.mm".equals(pkg)
            && !"com.eg.android.AlipayGphone".equals(pkg)) {
            return;
        }
        String className = event.getClassName() != null ? event.getClassName().toString() : "";

        AccessibilityNodeInfo root = getRootInActiveWindow();
        List<String> texts = new ArrayList<>();
        if (root != null) {
            collectTexts(root, texts, 0);
        }
        AccessibilityNodeInfo src = null;
        if (texts.isEmpty() || !containsAny(String.join("\n", texts), RECEIPT_MARKERS)) {
            src = event.getSource();
            if (src != null) {
                AccessibilityNodeInfo top = src;
                for (int i = 0; i < 20; i++) {
                    AccessibilityNodeInfo p = top.getParent();
                    if (p == null) {
                        break;
                    }
                    top = p;
                }
                List<String> fallbackTexts = new ArrayList<>();
                collectTexts(top, fallbackTexts, 0);
                if (!fallbackTexts.isEmpty()
                    && (texts.isEmpty() || containsAny(String.join("\n", fallbackTexts), RECEIPT_MARKERS))) {
                    texts = fallbackTexts;
                }
            }
        }
        String joined = String.join("\n", texts);
        if (texts.isEmpty() || !containsAny(joined, RECEIPT_MARKERS)) {
            long probeNow = System.currentTimeMillis();
            Long prevProbe = lastProbeLogMs.get(pkg);
            if (prevProbe == null || (probeNow - prevProbe) >= 3_000L) {
                lastProbeLogMs.put(pkg, probeNow);
                String flat = joined.replace('\n', ' ');
                String sample = flat.substring(0, Math.min(100, flat.length()));
                AppFileLogger.log(
                    this,
                    "A11Y",
                    "probe pkg=" + pkg
                        + " rootNull=" + (root == null)
                        + " srcNull=" + (src == null)
                        + " texts=" + texts.size()
                        + " cls=" + className
                        + " sample=" + sample
                );
            }
            if (texts.isEmpty()
                || isLikelyPaymentClass(className)
                || (YEN_AMOUNT_RE.matcher(joined).find() && containsAny(joined, PAY_HINT_MARKERS))) {
                maybeCaptureScreenshotFallback(pkg, className);
            }
            return;
        }
        if (containsAny(joined, PRE_PAY_IGNORE_MARKERS)) {
            AppFileLogger.log(this, "A11Y", "skip=prepay_ignore_marker pkg=" + pkg);
            return;
        }

        String effectiveText = joined;
        if (containsAny(joined, RECAP_IGNORE_MARKERS)) {
            int lastStrongIdx = -1;
            for (int i = texts.size() - 1; i >= 0; i--) {
                if (containsAny(texts.get(i), STRONG_RECEIPT_MARKERS)) {
                    lastStrongIdx = i;
                    break;
                }
            }
            if (lastStrongIdx < 0) {
                AppFileLogger.log(this, "A11Y", "skip=ignore_marker pkg=" + pkg);
                return;
            }
            int fromIdx = Math.max(0, lastStrongIdx - 5);
            int toIdx = Math.min(texts.size(), lastStrongIdx + 8);
            effectiveText = String.join("\n", texts.subList(fromIdx, toIdx));
        }

        String amount = extractAmount(effectiveText);
        if (amount == null) {
            AppFileLogger.log(this, "A11Y", "skip=no_amount pkg=" + pkg + " snippet=" + effectiveText.replace('\n', ' ').substring(0, Math.min(120, effectiveText.length())));
            if (isLikelyPaymentClass(className)) {
                maybeCaptureScreenshotFallback(pkg, className);
            }
            return;
        }

        long nowMs = System.currentTimeMillis();
        String dedupKey = pkg + ":" + amount;
        Long prevMs = recentDedup.get(dedupKey);
        if (prevMs != null && (nowMs - prevMs) < 30_000L) {
            AppFileLogger.log(this, "A11Y", "skip=dedup_30s key=" + dedupKey);
            return;
        }
        recentDedup.put(dedupKey, nowMs);

        String sourceApp = "wechat";
        String rawTitle = "微信支付成功页";
        String rawPrefix = "已支付 ";
        String extTag = "wechat";
        if ("com.eg.android.AlipayGphone".equals(pkg)) {
            sourceApp = "alipay";
            rawTitle = "支付宝付款成功页";
            extTag = "alipay";
        } else if ("com.chinamworld.main".equals(pkg)) {
            sourceApp = "bank";
            rawTitle = "建行转账成功页";
            rawPrefix = "转账成功 ";
            extTag = "ccb";
        }
        String summary = effectiveText.length() > 1200 ? effectiveText.substring(0, 1200) : effectiveText;
        String externalId = "a11y:" + extTag + ":" + (nowMs / 30_000L) + ":" + amount;

        AppFileLogger.log(this, "A11Y", "capture source=" + sourceApp + " amount=" + amount + " ext=" + externalId + " len=" + effectiveText.length());

        try {
            JSONObject obj = new JSONObject();
            obj.put("externalId", externalId);
            obj.put("sourceApp", sourceApp);
            obj.put("rawTitle", rawTitle);
            obj.put("rawText", rawPrefix + amount + " 元\n" + summary);
            obj.put("capturedAt", BackendSyncHelper.toIsoUtc(nowMs));

            PaymentCaptureStore.enqueueEvent(this, obj);
            PaymentNotificationPlugin.emitEventIfActive(obj);
            if (PaymentCaptureStore.isBackgroundUploadEnabled(this)) {
                BackendSyncHelper.uploadPaymentEventAsync(this, obj);
            }
        } catch (Exception exc) {
            AppFileLogger.log(this, "A11Y", "error=" + exc.getMessage());
        }
    }

    @Override
    public void onInterrupt() {
        // Read-only observer; no state cleanup required.
    }

    private static void collectTexts(AccessibilityNodeInfo node, List<String> out, int depth) {
        if (node == null || depth > 28 || out.size() >= 250) {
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
        for (int i = 0; i < childCount && out.size() < 250; i++) {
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
        Matcher m3 = SIGNED_DECIMAL_RE.matcher(text);
        if (m3.find()) {
            return m3.group(1);
        }
        return null;
    }

    private static boolean isLikelyPaymentClass(String cls) {
        if (cls == null || cls.isEmpty()) {
            return false;
        }
        String lower = cls.toLowerCase(Locale.US);
        if (lower.contains("pwd")
            || lower.contains("password")
            || lower.contains("paycode")
            || lower.contains("qrcode")
            || lower.contains("scan")) {
            return false;
        }
        return lower.contains("wallet")
            || lower.contains("pay")
            || lower.contains("order")
            || lower.contains("remittance")
            || lower.contains("bill")
            || lower.contains("receipt");
    }

    private void maybeCaptureScreenshotFallback(String pkg, String className) {
        if (Build.VERSION.SDK_INT < Build.VERSION_CODES.R) {
            return;
        }
        if (!PaymentCaptureStore.isBackgroundUploadEnabled(this)) {
            return;
        }
        long nowMs = System.currentTimeMillis();
        Long prev = lastScreenshotMs.get(pkg);
        if (prev != null && (nowMs - prev) < 12_000L) {
            return;
        }
        if (!screenshotInFlight.compareAndSet(false, true)) {
            return;
        }
        lastScreenshotMs.put(pkg, nowMs);
        final String sourceApp = "com.eg.android.AlipayGphone".equals(pkg) ? "alipay" : "wechat";
        final String extId = "vlm:" + sourceApp + ":" + (nowMs / 12_000L);
        try {
            takeScreenshot(
                Display.DEFAULT_DISPLAY,
                getMainExecutor(),
                new TakeScreenshotCallback() {
                    @Override
                    public void onSuccess(@NonNull ScreenshotResult screenshot) {
                        Bitmap wrapped = null;
                        Bitmap soft = null;
                        Bitmap scaled = null;
                        try {
                            HardwareBuffer buf = screenshot.getHardwareBuffer();
                            try {
                                wrapped = Bitmap.wrapHardwareBuffer(buf, screenshot.getColorSpace());
                            } finally {
                                buf.close();
                            }
                            if (wrapped == null) {
                                AppFileLogger.log(PaymentAccessibilityService.this, "A11Y", "screenshot_null pkg=" + pkg);
                                return;
                            }
                            soft = wrapped.copy(Bitmap.Config.ARGB_8888, false);
                            int w = soft.getWidth();
                            int h = soft.getHeight();
                            Bitmap target = soft;
                            if (w > 720) {
                                int newH = Math.max(1, Math.round(h * (720f / w)));
                                scaled = Bitmap.createScaledBitmap(soft, 720, newH, true);
                                target = scaled;
                            }
                            ByteArrayOutputStream baos = new ByteArrayOutputStream();
                            target.compress(Bitmap.CompressFormat.JPEG, 70, baos);
                            byte[] jpegBytes = baos.toByteArray();
                            String b64 = Base64.encodeToString(jpegBytes, Base64.NO_WRAP);
                            AppFileLogger.log(
                                PaymentAccessibilityService.this,
                                "A11Y",
                                "screenshot_ok pkg=" + pkg + " bytes=" + jpegBytes.length + " cls=" + className
                            );
                            BackendSyncHelper.uploadScreenshotEventAsync(
                                PaymentAccessibilityService.this,
                                sourceApp,
                                extId,
                                b64,
                                nowMs
                            );
                        } catch (Exception exc) {
                            AppFileLogger.log(PaymentAccessibilityService.this, "A11Y", "screenshot_err=" + exc.getMessage());
                        } finally {
                            if (scaled != null && scaled != soft) {
                                scaled.recycle();
                            }
                            if (soft != null) {
                                soft.recycle();
                            }
                            if (wrapped != null) {
                                wrapped.recycle();
                            }
                            screenshotInFlight.set(false);
                        }
                    }

                    @Override
                    public void onFailure(int errorCode) {
                        AppFileLogger.log(PaymentAccessibilityService.this, "A11Y", "screenshot_fail pkg=" + pkg + " code=" + errorCode);
                        screenshotInFlight.set(false);
                    }
                }
            );
        } catch (Exception exc) {
            AppFileLogger.log(this, "A11Y", "screenshot_call_err=" + exc.getMessage());
            screenshotInFlight.set(false);
        }
    }
}
