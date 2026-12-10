package com.flowpick.app;

import android.Manifest;
import android.app.NotificationChannel;
import android.app.NotificationManager;
import android.app.PendingIntent;
import android.content.Context;
import android.content.Intent;
import android.content.pm.PackageManager;
import android.os.Build;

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
import java.util.Date;
import java.util.List;
import java.util.Locale;
import java.util.TimeZone;
import java.util.concurrent.ExecutorService;
import java.util.concurrent.Executors;

public final class BackendSyncHelper {
    public static final String BUDGET_CHANNEL_ID = "flowpick_budget_alerts";
    private static final ExecutorService SYNC_EXECUTOR = Executors.newSingleThreadExecutor();

    private BackendSyncHelper() {}

    public static String toIsoUtc(long epochMs) {
        SimpleDateFormat sdf = new SimpleDateFormat("yyyy-MM-dd'T'HH:mm:ss'Z'", Locale.US);
        sdf.setTimeZone(TimeZone.getTimeZone("UTC"));
        return sdf.format(new Date(epochMs));
    }

    public static String todayShanghaiKey() {
        SimpleDateFormat sdf = new SimpleDateFormat("yyyy-MM-dd", Locale.US);
        sdf.setTimeZone(TimeZone.getTimeZone("Asia/Shanghai"));
        return sdf.format(new Date());
    }

    public static void ensureNotificationChannel(Context context) {
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.O) {
            NotificationChannel channel = new NotificationChannel(
                BUDGET_CHANNEL_ID,
                "预算、定投与策略提醒",
                NotificationManager.IMPORTANCE_HIGH
            );
            channel.setDescription("预算预警、招行定投扣款失败及基金止盈/加仓触发通知");
            NotificationManager nm = context.getSystemService(NotificationManager.class);
            if (nm != null) {
                nm.createNotificationChannel(channel);
            }
        }
    }

    public static void showSystemNotification(
        Context context,
        String title,
        String body,
        int notificationId,
        int smallIcon
    ) {
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.TIRAMISU
            && ContextCompat.checkSelfPermission(context, Manifest.permission.POST_NOTIFICATIONS)
                != PackageManager.PERMISSION_GRANTED) {
            return;
        }
        ensureNotificationChannel(context);
        Intent launch = new Intent(context, MainActivity.class);
        launch.setFlags(Intent.FLAG_ACTIVITY_SINGLE_TOP | Intent.FLAG_ACTIVITY_CLEAR_TOP);
        PendingIntent pi = PendingIntent.getActivity(
            context,
            notificationId,
            launch,
            PendingIntent.FLAG_UPDATE_CURRENT | PendingIntent.FLAG_IMMUTABLE
        );

        NotificationCompat.Builder builder = new NotificationCompat.Builder(context, BUDGET_CHANNEL_ID)
            .setSmallIcon(smallIcon)
            .setContentTitle(title)
            .setContentText(body)
            .setStyle(new NotificationCompat.BigTextStyle().bigText(body))
            .setPriority(NotificationCompat.PRIORITY_HIGH)
            .setContentIntent(pi)
            .setAutoCancel(true);
        NotificationManagerCompat.from(context).notify(notificationId, builder.build());
    }

    public static synchronized boolean refreshTokenWithDeviceId(Context context) {
        String baseUrl = PaymentCaptureStore.getApiBaseUrl(context).replaceAll("/+$", "");
        String deviceId = PaymentCaptureStore.getDeviceId(context);
        if (baseUrl.isEmpty() || deviceId.isEmpty()) {
            return false;
        }
        HttpURLConnection conn = null;
        try {
            URL url = new URL(baseUrl + "/api/v1/auth/device-login");
            conn = (HttpURLConnection) url.openConnection();
            conn.setRequestMethod("POST");
            conn.setConnectTimeout(8000);
            conn.setReadTimeout(8000);
            conn.setDoOutput(true);
            conn.setRequestProperty("Content-Type", "application/json; charset=UTF-8");

            JSONObject body = new JSONObject();
            body.put("device_id", deviceId);
            try (OutputStream os = conn.getOutputStream()) {
                os.write(body.toString().getBytes(StandardCharsets.UTF_8));
            }
            if (conn.getResponseCode() >= 200 && conn.getResponseCode() < 300) {
                String respText = readStream(conn.getInputStream());
                JSONObject resp = new JSONObject(respText);
                String newToken = resp.optString("access_token", "");
                if (!newToken.isEmpty()) {
                    PaymentCaptureStore.saveAccessToken(context, newToken);
                    AppFileLogger.log(context, "SYNC", "device-login refresh=ok");
                    return true;
                }
            }
            AppFileLogger.log(context, "SYNC", "device-login refresh=fail code=" + conn.getResponseCode());
        } catch (Exception exc) {
            AppFileLogger.log(context, "SYNC", "device-login refresh=error msg=" + exc.getMessage());
        } finally {
            if (conn != null) {
                conn.disconnect();
            }
        }
        return false;
    }

    public static void uploadPaymentEventAsync(Context context, JSONObject event) {
        final Context appCtx = context.getApplicationContext();
        SYNC_EXECUTOR.execute(() -> uploadPaymentEventSync(appCtx, event));
    }

    public static void uploadScreenshotEventAsync(
        Context context,
        String sourceApp,
        String externalId,
        String base64Jpeg,
        long capturedAtMs
    ) {
        final Context appCtx = context.getApplicationContext();
        SYNC_EXECUTOR.execute(() -> {
            try {
                JSONObject body = new JSONObject();
                body.put("source_app", sourceApp);
                body.put("external_id", externalId);
                body.put("image_base64", base64Jpeg);
                body.put("mime_type", "image/jpeg");
                body.put("occurred_at", toIsoUtc(capturedAtMs));
                String respText = requestWithAutoRefresh(
                    appCtx,
                    "POST",
                    "/api/v1/pending/ingest-screenshot",
                    body
                );
                if (respText == null) {
                    AppFileLogger.log(appCtx, "SYNC", "upload_screenshot fail ext=" + externalId);
                } else {
                    JSONObject resp = new JSONObject(respText);
                    AppFileLogger.log(
                        appCtx,
                        "SYNC",
                        "upload_screenshot ok ext=" + externalId + " status=" + resp.optString("status", "")
                    );
                }
            } catch (Exception exc) {
                AppFileLogger.log(appCtx, "SYNC", "upload_screenshot error=" + exc.getMessage());
            }
        });
    }

    public static boolean uploadPaymentEventSync(Context context, JSONObject event) {
        String externalId = event.optString("externalId", "");
        String rawTitle = event.optString("rawTitle", "");
        String rawText = event.optString("rawText", rawTitle);
        String capturedAt = event.optString("capturedAt", toIsoUtc(System.currentTimeMillis()));

        try {
            JSONObject body = new JSONObject();
            body.put("source", "android_notify");
            body.put("external_id", externalId);
            body.put("raw_subject", rawTitle);
            body.put("raw_text", rawText.isEmpty() ? rawTitle : rawText);
            body.put("occurred_at", capturedAt);

            String respText = requestWithAutoRefresh(context, "POST", "/api/v1/pending/ingest", body);
            if (respText == null) {
                AppFileLogger.log(context, "SYNC", "upload_payment fail ext=" + externalId);
                return false;
            }
            AppFileLogger.log(context, "SYNC", "upload_payment ok ext=" + externalId);
            if (!externalId.isEmpty()) {
                PaymentCaptureStore.removeByExternalId(context, externalId);
            }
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
                        context,
                        title,
                        msg,
                        catId * 1000 + threshold,
                        android.R.drawable.ic_dialog_info
                    );
                }
            }
            return true;
        } catch (Exception ignored) {
            return false;
        }
    }

    public static void uploadDcaEventAsync(Context context, JSONObject dcaEvent) {
        final Context appCtx = context.getApplicationContext();
        PaymentCaptureStore.enqueueDcaEvent(appCtx, dcaEvent);
        SYNC_EXECUTOR.execute(() -> uploadDcaEventSync(appCtx, dcaEvent));
    }

    public static boolean uploadDcaEventSync(Context context, JSONObject dcaEvent) {
        String externalId = dcaEvent.optString("externalId", "");
        try {
            JSONObject body = new JSONObject();
            body.put("event_type", dcaEvent.optString("event_type", "DCA_SUCCESS"));
            body.put("raw_text", dcaEvent.optString("raw_text", ""));
            body.put("occurred_at", dcaEvent.optString("occurred_at", toIsoUtc(System.currentTimeMillis())));

            String respText = requestWithAutoRefresh(
                context,
                "POST",
                "/api/v1/invest/webhooks/dca-event",
                body
            );
            if (respText == null) {
                return false;
            }
            PaymentCaptureStore.removeDcaEvent(context, externalId);
            JSONObject resp = new JSONObject(respText);
            String alertTitle = resp.optString("alert_title", "");
            String alertBody = resp.optString("alert_body", "");
            if (!alertTitle.isEmpty() && !"null".equals(alertTitle)) {
                showSystemNotification(
                    context,
                    alertTitle,
                    alertBody,
                    (int) (System.currentTimeMillis() & 0x7fffffff),
                    android.R.drawable.ic_dialog_alert
                );
            }
            return true;
        } catch (Exception ignored) {
            return false;
        }
    }

    public static void flushAllAndCheckOverview(Context context) {
        Context appCtx = context.getApplicationContext();

        List<JSONObject> pendingPayments = PaymentCaptureStore.getEvents(appCtx);
        List<JSONObject> pendingDca = PaymentCaptureStore.getDcaEvents(appCtx);
        AppFileLogger.log(appCtx, "WORKER", "flush start payments=" + pendingPayments.size() + " dca=" + pendingDca.size());

        for (JSONObject evt : pendingPayments) {
            uploadPaymentEventSync(appCtx, evt);
        }

        for (JSONObject dca : pendingDca) {
            uploadDcaEventSync(appCtx, dca);
        }

        try {
            String respText = requestWithAutoRefresh(appCtx, "GET", "/api/v1/invest/overview", null);
            if (respText == null) {
                return;
            }
            JSONObject ov = new JSONObject(respText);
            String todayKey = todayShanghaiKey();

            int failedDca = ov.optInt("recent_failed_dca_count", 0);
            if (failedDca > 0 && !PaymentCaptureStore.wasNotifiedToday(appCtx, "dca_fail", todayKey)) {
                showSystemNotification(
                    appCtx,
                    "定投扣款异常提醒",
                    "近期有 " + failedDca + " 笔定投扣款失败，请检查银行卡余额。",
                    40001,
                    android.R.drawable.ic_dialog_alert
                );
                PaymentCaptureStore.markNotifiedToday(appCtx, "dca_fail", todayKey);
            }

            JSONObject plan = ov.optJSONObject("default_plan");
            if (plan != null) {
                String mode = plan.optString("mode", "NO_OP");
                if ("REBALANCE".equals(mode)
                    && !PaymentCaptureStore.wasNotifiedToday(appCtx, "rebalance", todayKey)) {
                    showSystemNotification(
                        appCtx,
                        "触发资产再平衡指令",
                        plan.optString("summary", "组合权重偏离阈值，请打开 FlowPick 查看高抛低吸方案。"),
                        40002,
                        android.R.drawable.ic_dialog_info
                    );
                    PaymentCaptureStore.markNotifiedToday(appCtx, "rebalance", todayKey);
                }
            }

            JSONArray rules = ov.optJSONArray("strategy_rules");
            if (rules != null) {
                for (int i = 0; i < rules.length(); i++) {
                    JSONObject rule = rules.optJSONObject(i);
                    if (rule == null || !rule.optBoolean("triggered", false)) {
                        continue;
                    }
                    int ruleId = rule.optInt("id", i + 1);
                    String key = "strategy_" + ruleId;
                    if (PaymentCaptureStore.wasNotifiedToday(appCtx, key, todayKey)) {
                        continue;
                    }
                    String fundName = rule.optString("fund_name", "基金策略");
                    String type = "TAKE_PROFIT".equals(rule.optString("rule_type"))
                        ? "止盈提醒"
                        : "加仓提醒";
                    showSystemNotification(
                        appCtx,
                        fundName + " · " + type,
                        rule.optString("trigger_message", "已达到预设收益率阈值"),
                        50000 + ruleId,
                        android.R.drawable.ic_dialog_info
                    );
                    PaymentCaptureStore.markNotifiedToday(appCtx, key, todayKey);
                }
            }
        } catch (Exception ignored) {
        }
    }

    private static String requestWithAutoRefresh(
        Context context,
        String method,
        String path,
        JSONObject jsonBody
    ) {
        String baseUrl = PaymentCaptureStore.getApiBaseUrl(context).replaceAll("/+$", "");
        if (baseUrl.isEmpty()) {
            return null;
        }
        String token = PaymentCaptureStore.getAccessToken(context);
        if (token.isEmpty()) {
            if (!refreshTokenWithDeviceId(context)) {
                return null;
            }
            token = PaymentCaptureStore.getAccessToken(context);
        }

        HttpResult res = executeHttp(baseUrl + path, method, token, jsonBody);
        AppFileLogger.log(context, "HTTP", method + " " + path + " -> " + res.code);
        if (res.code == 401 && refreshTokenWithDeviceId(context)) {
            token = PaymentCaptureStore.getAccessToken(context);
            res = executeHttp(baseUrl + path, method, token, jsonBody);
            AppFileLogger.log(context, "HTTP", method + " " + path + " retry -> " + res.code);
        }
        if (res.code >= 200 && res.code < 300) {
            return res.body;
        }
        return null;
    }

    private static class HttpResult {
        final int code;
        final String body;

        HttpResult(int code, String body) {
            this.code = code;
            this.body = body;
        }
    }

    private static HttpResult executeHttp(
        String fullUrl,
        String method,
        String token,
        JSONObject jsonBody
    ) {
        HttpURLConnection conn = null;
        try {
            URL url = new URL(fullUrl);
            conn = (HttpURLConnection) url.openConnection();
            conn.setRequestMethod(method);
            conn.setConnectTimeout(8000);
            conn.setReadTimeout(45000);
            conn.setRequestProperty("Authorization", "Bearer " + token);
            if (jsonBody != null) {
                conn.setDoOutput(true);
                conn.setRequestProperty("Content-Type", "application/json; charset=UTF-8");
                byte[] bytes = jsonBody.toString().getBytes(StandardCharsets.UTF_8);
                try (OutputStream os = conn.getOutputStream()) {
                    os.write(bytes);
                }
            }
            int code = conn.getResponseCode();
            if (code >= 200 && code < 300) {
                return new HttpResult(code, readStream(conn.getInputStream()));
            }
            return new HttpResult(code, "");
        } catch (Exception ignored) {
            return new HttpResult(-1, "");
        } finally {
            if (conn != null) {
                conn.disconnect();
            }
        }
    }

    private static String readStream(InputStream is) throws Exception {
        try (InputStream in = is; ByteArrayOutputStream baos = new ByteArrayOutputStream()) {
            byte[] buf = new byte[1024];
            int n;
            while ((n = in.read(buf)) != -1) {
                baos.write(buf, 0, n);
            }
            return baos.toString(StandardCharsets.UTF_8.name());
        }
    }
}
