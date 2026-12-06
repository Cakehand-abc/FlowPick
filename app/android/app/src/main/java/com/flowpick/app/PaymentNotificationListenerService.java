package com.flowpick.app;

import android.Manifest;
import android.app.Notification;
import android.app.NotificationChannel;
import android.app.NotificationManager;
import android.content.pm.PackageManager;
import android.os.Build;
import android.os.Bundle;
import android.service.notification.NotificationListenerService;
import android.service.notification.StatusBarNotification;

import androidx.core.app.NotificationCompat;
import androidx.core.app.NotificationManagerCompat;
import androidx.core.content.ContextCompat;

import org.json.JSONArray;
import org.json.JSONObject;

import java.io.ByteArrayOutputStream;
import java.io.InputStream;
import java.io.OutputStream;
import java.net.HttpURLConnection;
import java.net.URL;
import java.nio.charset.StandardCharsets;
import java.text.SimpleDateFormat;
import java.util.Arrays;
import java.util.Date;
import java.util.HashSet;
import java.util.List;
import java.util.Locale;
import java.util.Set;
import java.util.TimeZone;
import java.util.concurrent.ExecutorService;
import java.util.concurrent.Executors;
import java.util.regex.Pattern;

public class PaymentNotificationListenerService extends NotificationListenerService {
    private static final Set<String> ALLOWED_PACKAGES = new HashSet<>(Arrays.asList(
        "com.tencent.mm",
        "com.eg.android.AlipayGphone",
        "com.unionpay",
        "com.icbc",
        "com.chinamworld.main",
        "com.android.bankabc",
        "com.chinamworld.bocmbci",
        "com.bankcomm.Bankcomm",
        "com.yitong.mbank.psbc",
        "cmb.pb",
        "com.cmbchina.ccd.pluto.cmbActivity",
        "cn.com.spdb.mobilebank.per",
        "com.ecitic.bank.mobile",
        "com.pingan.paces.ccms",
        "com.pingan.pocketbank",
        "com.cebbank.mobile.cemb",
        "cn.com.cmbc.newmbank",
        "com.cib.cibmb",
        "com.cgbchina.xpt"
    ));

    private static final Set<String> SMS_PACKAGES = new HashSet<>(Arrays.asList(
        "com.android.mms",
        "com.google.android.apps.messaging",
        "com.hihonor.mms",
        "com.huawei.mms",
        "com.miui.sms",
        "com.oneplus.mms",
        "com.coloros.mms"
    ));

    private static final List<String> PAYMENT_KEYWORDS = Arrays.asList(
        "微信支付", "付款", "收款", "已支付", "支付", "消费", "支出", "收入", "扣款",
        "入账", "存入", "转出", "转入", "转账", "动账", "变动", "交易",
        "退款", "代发", "还款", "余额宝", "银联"
    );

    private static final List<String> EXCLUDE_KEYWORDS = Arrays.asList(
        "验证码", "校验码", "动态密码", "积分兑换", "签到领积分", "抽奖", "领券",
        "优惠券", "年化", "额度", "小荷包", "余额宝转入", "余额宝转出", "零钱通转入", "零钱通转出",
        "账单已出", "最后还款日", "还款提醒", "即将到期", "昨日", "昨天", "上周", "上月",
        "账单汇总", "消费汇总", "支出汇总", "周报", "月报", "年报",
        "累计消费", "共计消费", "共消费", "共支出"
    );

    private static final Pattern AMOUNT_PATTERN = Pattern.compile("\\d+(?:\\.\\d{1,2})?");
    private static final ExecutorService UPLOAD_EXECUTOR = Executors.newSingleThreadExecutor();

    private static String detectCmbDcaEventType(String pkg, String text) {
        boolean hasFund = text.contains("定投") || text.contains("基金");
        boolean isCmb = "cmb.pb".equals(pkg) || text.contains("招商银行") || text.contains("招行");
        if (!hasFund || !isCmb) {
            return null;
        }
        if (text.contains("失败") || text.contains("余额不足") || text.contains("暂停")) {
            return "DCA_FAILED";
        }
        if (text.contains("成功")) {
            return "DCA_SUCCESS";
        }
        return null;
    }

    private void postDcaWebhookInBackground(String eventType, String rawText, long postTimeMillis) {
        try {
            JSONObject dca = new JSONObject();
            String safeText = rawText.isEmpty() ? eventType : rawText;
            dca.put("externalId", "dca-notify:" + postTimeMillis + ":" + safeText.hashCode());
            dca.put("event_type", eventType);
            dca.put("raw_text", safeText);
            dca.put("occurred_at", BackendSyncHelper.toIsoUtc(postTimeMillis));
            BackendSyncHelper.uploadDcaEventAsync(this, dca);
        } catch (Exception ignored) {
        }
    }

    private void showDcaFailedNotification(String summary) {
        BackendSyncHelper.showSystemNotification(
            this,
            "招行定投扣款失败",
            summary.isEmpty() ? "请检查银行卡余额" : summary,
            (int) (System.currentTimeMillis() & 0x7fffffff),
            android.R.drawable.ic_dialog_alert
        );
    }

    @Override
    public void onNotificationPosted(StatusBarNotification sbn) {
        if (sbn == null) {
            return;
        }
        String pkg = sbn.getPackageName();
        boolean isSmsPkg = pkg != null && SMS_PACKAGES.contains(pkg);
        if (pkg == null || (!ALLOWED_PACKAGES.contains(pkg) && !isSmsPkg)) {
            return;
        }
        Notification notification = sbn.getNotification();
        if (notification == null || notification.extras == null) {
            return;
        }
        if ((notification.flags & Notification.FLAG_GROUP_SUMMARY) != 0) {
            return;
        }

        Bundle extras = notification.extras;
        CharSequence titleSeq = extras.getCharSequence(Notification.EXTRA_TITLE);
        CharSequence bigTextSeq = extras.getCharSequence(Notification.EXTRA_BIG_TEXT);
        CharSequence textSeq = extras.getCharSequence(Notification.EXTRA_TEXT);
        String rawTitle = titleSeq == null ? "" : titleSeq.toString().trim();
        String bigText = bigTextSeq == null ? "" : bigTextSeq.toString().trim();
        String rawText = !bigText.isEmpty()
            ? bigText
            : (textSeq == null ? "" : textSeq.toString().trim());

        String combined = rawTitle + " " + rawText;

        if ("cmb.pb".equals(pkg) || isSmsPkg) {
            String dcaEventType = detectCmbDcaEventType(pkg, combined);
            if (dcaEventType != null) {
                AppFileLogger.log(this, "NOTIFY", "dca=" + dcaEventType + " pkg=" + pkg + " text=" + combined.substring(0, Math.min(100, combined.length())));
                if ("DCA_FAILED".equals(dcaEventType)) {
                    showDcaFailedNotification(combined.trim());
                }
                postDcaWebhookInBackground(dcaEventType, combined.trim(), sbn.getPostTime());
                return;
            }
        }

        if ("com.tencent.mm".equals(pkg)
            && !isWechatPaymentTitle(rawTitle)
            && !combined.contains("微信支付")
            && !combined.contains("微信收款助手")) {
            return;
        }

        if (containsExcludedKeyword(combined)
            || !containsPaymentKeyword(combined)
            || !AMOUNT_PATTERN.matcher(combined).find()) {
            AppFileLogger.log(this, "NOTIFY", "skip pkg=" + pkg + " title=" + rawTitle);
            return;
        }

        String sourceApp = "bank";
        if ("com.tencent.mm".equals(pkg)) {
            sourceApp = "wechat";
        } else if ("com.eg.android.AlipayGphone".equals(pkg)) {
            sourceApp = "alipay";
        }

        long postTime = sbn.getPostTime();
        String externalId = "android:" + pkg + ":" + postTime + ":" + combined.hashCode();
        String capturedAt = BackendSyncHelper.toIsoUtc(postTime);
        AppFileLogger.log(this, "NOTIFY", "capture source=" + sourceApp + " pkg=" + pkg + " title=" + rawTitle + " ext=" + externalId);

        try {
            JSONObject event = new JSONObject();
            event.put("externalId", externalId);
            event.put("sourceApp", sourceApp);
            event.put("rawTitle", rawTitle);
            event.put("rawText", rawText);
            event.put("capturedAt", capturedAt);

            PaymentCaptureStore.enqueueEvent(this, event);
            PaymentNotificationPlugin.emitEventIfActive(event);

            if (!PaymentNotificationPlugin.isActive()
                && PaymentCaptureStore.isBackgroundUploadEnabled(this)) {
                BackendSyncHelper.uploadPaymentEventAsync(this, event);
            }
        } catch (Exception exc) {
            AppFileLogger.log(this, "NOTIFY", "error=" + exc.getMessage());
        }
    }

    private boolean isWechatPaymentTitle(String title) {
        return title.contains("微信支付")
            || title.contains("微信收款助手")
            || title.contains("服务通知");
    }

    private boolean containsExcludedKeyword(String text) {
        for (String kw : EXCLUDE_KEYWORDS) {
            if (text.contains(kw)) {
                return true;
            }
        }
        return false;
    }

    private boolean containsPaymentKeyword(String text) {
        for (String kw : PAYMENT_KEYWORDS) {
            if (text.contains(kw)) {
                return true;
            }
        }
        return false;
    }
}
