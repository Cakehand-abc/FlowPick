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
        "验证码", "校验码", "动态密码", "立减", "满减", "抽奖", "领券",
        "优惠券", "积分", "年化", "额度", "账单已出", "最后还款日",
        "还款提醒", "即将到期", "昨日", "昨天", "上周", "上月",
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

    private void showDcaFailedNotification(String summary) {
        showSystemNotification(
            "招行定投扣款失败",
            summary.isEmpty() ? "请检查银行卡余额" : summary,
            (int) (System.currentTimeMillis() & 0x7fffffff),
            android.R.drawable.ic_dialog_alert
        );
    }

    private void showSystemNotification(String title, String body, int notificationId, int smallIcon) {
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.TIRAMISU
            && ContextCompat.checkSelfPermission(this, Manifest.permission.POST_NOTIFICATIONS)
                != PackageManager.PERMISSION_GRANTED) {
            return;
        }
        String channelId = "flowpick_budget_alerts";
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.O) {
            NotificationChannel channel = new NotificationChannel(
                channelId,
                "预算与定投提醒",
                NotificationManager.IMPORTANCE_HIGH
            );
            NotificationManager nm = getSystemService(NotificationManager.class);
            if (nm != null) {
                nm.createNotificationChannel(channel);
            }
        }
        NotificationCompat.Builder builder = new NotificationCompat.Builder(this, channelId)
            .setSmallIcon(smallIcon)
            .setContentTitle(title)
            .setContentText(body)
            .setStyle(new NotificationCompat.BigTextStyle().bigText(body))
            .setPriority(NotificationCompat.PRIORITY_HIGH)
            .setAutoCancel(true);
        NotificationManagerCompat.from(this).notify(notificationId, builder.build());
    }

    private void postDcaWebhookInBackground(String eventType, String rawText, long postTimeMillis) {
        final String baseUrl = PaymentCaptureStore.getApiBaseUrl(this).replaceAll("/+$", "");
        final String token = PaymentCaptureStore.getAccessToken(this);
        if (baseUrl.isEmpty() || token.isEmpty()) {
            return;
        }
        UPLOAD_EXECUTOR.execute(() -> {
            HttpURLConnection conn = null;
            try {
                SimpleDateFormat iso = new SimpleDateFormat("yyyy-MM-dd'T'HH:mm:ss'Z'", Locale.US);
                iso.setTimeZone(TimeZone.getTimeZone("UTC"));
                JSONObject body = new JSONObject();
                body.put("event_type", eventType);
                body.put("raw_text", rawText.isEmpty() ? eventType : rawText);
                body.put("occurred_at", iso.format(new Date(postTimeMillis)));

                URL url = new URL(baseUrl + "/api/v1/invest/webhooks/dca-event");
                conn = (HttpURLConnection) url.openConnection();
                conn.setRequestMethod("POST");
                conn.setConnectTimeout(5000);
                conn.setReadTimeout(5000);
                conn.setDoOutput(true);
                conn.setRequestProperty("Content-Type", "application/json; charset=UTF-8");
                conn.setRequestProperty("Authorization", "Bearer " + token);
                try (OutputStream os = conn.getOutputStream()) {
                    os.write(body.toString().getBytes(StandardCharsets.UTF_8));
                }
                conn.getResponseCode();
            } catch (Exception ignored) {
                // Best-effort background DCA webhook
            } finally {
                if (conn != null) {
                    conn.disconnect();
                }
            }
        });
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
                if ("DCA_FAILED".equals(dcaEventType)) {
                    showDcaFailedNotification(combined.trim());
                }
                postDcaWebhookInBackground(dcaEventType, combined.trim(), sbn.getPostTime());
                return;
            }
            if (isSmsPkg) {
                return;
            }
        }

        if ("com.tencent.mm".equals(pkg) && !isWechatPaymentTitle(rawTitle)) {
            return;
        }

        if (containsExcludedKeyword(combined)
            || !containsPaymentKeyword(combined)
            || !AMOUNT_PATTERN.matcher(combined).find()) {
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
        String capturedAt = toIsoUtc(postTime);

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
                uploadInBackground(externalId, rawTitle, rawText, capturedAt);
            }
        } catch (Exception ignored) {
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

    private String toIsoUtc(long epochMs) {
        SimpleDateFormat sdf = new SimpleDateFormat("yyyy-MM-dd'T'HH:mm:ss'Z'", Locale.US);
        sdf.setTimeZone(TimeZone.getTimeZone("UTC"));
        return sdf.format(new Date(epochMs));
    }

    private void uploadInBackground(
        String externalId,
        String rawTitle,
        String rawText,
        String capturedAt
    ) {
        final String baseUrl = PaymentCaptureStore.getApiBaseUrl(this);
        final String token = PaymentCaptureStore.getAccessToken(this);
        if (baseUrl.isEmpty() || token.isEmpty()) {
            return;
        }

        UPLOAD_EXECUTOR.execute(() -> {
            HttpURLConnection conn = null;
            try {
                String cleanBase = baseUrl.replaceAll("/+$", "");
                URL url = new URL(cleanBase + "/api/v1/pending/ingest");
                conn = (HttpURLConnection) url.openConnection();
                conn.setRequestMethod("POST");
                conn.setConnectTimeout(8000);
                conn.setReadTimeout(8000);
                conn.setDoOutput(true);
                conn.setRequestProperty("Content-Type", "application/json; charset=UTF-8");
                conn.setRequestProperty("Authorization", "Bearer " + token);

                JSONObject body = new JSONObject();
                body.put("source", "android_notify");
                body.put("external_id", externalId);
                body.put("raw_subject", rawTitle);
                body.put("raw_text", rawText.isEmpty() ? rawTitle : rawText);
                body.put("occurred_at", capturedAt);

                byte[] bytes = body.toString().getBytes(StandardCharsets.UTF_8);
                try (OutputStream os = conn.getOutputStream()) {
                    os.write(bytes);
                }

                int code = conn.getResponseCode();
                if (code >= 200 && code < 300) {
                    PaymentCaptureStore.removeByExternalId(getApplicationContext(), externalId);
                    try (InputStream is = conn.getInputStream();
                         ByteArrayOutputStream baos = new ByteArrayOutputStream()) {
                        byte[] buf = new byte[1024];
                        int n;
                        while ((n = is.read(buf)) != -1) {
                            baos.write(buf, 0, n);
                        }
                        String respText = baos.toString(StandardCharsets.UTF_8.name());
                        JSONObject resp = new JSONObject(respText);
                        JSONArray alerts = resp.optJSONArray("budget_alerts");
                        if (alerts != null) {
                            for (int i = 0; i < alerts.length(); i++) {
                                JSONObject item = alerts.optJSONObject(i);
                                if (item == null) {
                                    continue;
                                }
                                int catId = item.optInt("category_id", 0);
                                int threshold = item.optInt("threshold", 80);
                                String title = item.optString("title", "FlowPick 预算提醒");
                                String msg = item.optString("message", "");
                                showSystemNotification(
                                    title,
                                    msg,
                                    catId * 1000 + threshold,
                                    android.R.drawable.ic_dialog_info
                                );
                            }
                        }
                    } catch (Exception ignored) {
                    }
                }
            } catch (Exception ignored) {
            } finally {
                if (conn != null) {
                    conn.disconnect();
                }
            }
        });
    }
}
