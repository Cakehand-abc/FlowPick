package com.flowpick.app;

import android.content.BroadcastReceiver;
import android.content.Context;
import android.content.Intent;
import android.os.Bundle;
import android.provider.Telephony;
import android.telephony.SmsMessage;

import org.json.JSONObject;

import java.util.Arrays;
import java.util.HashMap;
import java.util.List;
import java.util.Map;
import java.util.regex.Pattern;

public class SmsBroadcastReceiver extends BroadcastReceiver {
    private static final List<String> BANK_KEYWORDS = Arrays.asList(
        "招商银行", "招行", "工商银行", "工行", "建设银行", "建行",
        "农业银行", "农行", "中国银行", "中行", "交通银行", "交行",
        "邮储银行", "浦发银行", "中信银行", "平安银行", "光大银行",
        "民生银行", "兴业银行", "广发银行", "银行卡", "尾号"
    );

    private static final List<String> PAYMENT_KEYWORDS = Arrays.asList(
        "消费", "支出", "扣款", "付款", "支付", "入账", "存入",
        "转出", "转入", "动账", "代发", "工资", "退款", "银联", "快捷支付"
    );

    private static final List<String> EXCLUDE_KEYWORDS = Arrays.asList(
        "验证码", "校验码", "动态密码", "立减", "满减", "抽奖", "领券",
        "优惠券", "积分", "额度", "账单已出", "最后还款日", "还款提醒",
        "即将到期", "昨日", "昨天", "上周", "上月", "账单汇总", "消费汇总",
        "支出汇总", "周报", "月报", "年报", "累计消费", "共计消费", "共消费", "共支出"
    );

    private static final Pattern AMOUNT_PATTERN = Pattern.compile("\\d+(?:\\.\\d{1,2})?");

    @Override
    public void onReceive(Context context, Intent intent) {
        if (intent == null || !Telephony.Sms.Intents.SMS_RECEIVED_ACTION.equals(intent.getAction())) {
            return;
        }
        SmsMessage[] msgs = Telephony.Sms.Intents.getMessagesFromIntent(intent);
        if (msgs == null || msgs.length == 0) {
            return;
        }

        Map<String, StringBuilder> grouped = new HashMap<>();
        Map<String, Long> times = new HashMap<>();
        for (SmsMessage msg : msgs) {
            if (msg == null) continue;
            String sender = msg.getOriginatingAddress();
            String key = sender == null ? "sms" : sender;
            grouped.computeIfAbsent(key, k -> new StringBuilder()).append(msg.getMessageBody());
            times.put(key, msg.getTimestampMillis());
        }

        for (Map.Entry<String, StringBuilder> entry : grouped.entrySet()) {
            String sender = entry.getKey();
            String body = entry.getValue().toString().trim();
            long ts = times.containsKey(sender) ? times.get(sender) : System.currentTimeMillis();
            if (body.isEmpty()) continue;

            // Check CMB DCA SMS first
            if ((body.contains("招商银行") || body.contains("招行") || sender.contains("95555"))
                && (body.contains("定投") || body.contains("基金"))) {
                String dcaType = null;
                if (body.contains("失败") || body.contains("余额不足") || body.contains("暂停")) {
                    dcaType = "DCA_FAILED";
                } else if (body.contains("成功")) {
                    dcaType = "DCA_SUCCESS";
                }
                if (dcaType != null) {
                    AppFileLogger.log(context, "SMS", "route=dca type=" + dcaType + " sender=" + sender);
                    if ("DCA_FAILED".equals(dcaType)) {
                        BackendSyncHelper.showSystemNotification(
                            context,
                            "招行定投扣款失败",
                            body,
                            (int) (System.currentTimeMillis() & 0x7fffffff),
                            android.R.drawable.ic_dialog_alert
                        );
                    }
                    try {
                        JSONObject dca = new JSONObject();
                        dca.put("externalId", "dca-sms:" + ts + ":" + body.hashCode());
                        dca.put("event_type", dcaType);
                        dca.put("raw_text", body);
                        dca.put("occurred_at", BackendSyncHelper.toIsoUtc(ts));
                        BackendSyncHelper.uploadDcaEventAsync(context, dca);
                    } catch (Exception ignored) {
                    }
                    continue;
                }
            }

            if (containsAny(body, EXCLUDE_KEYWORDS)) {
                AppFileLogger.log(context, "SMS", "skip=exclude sender=" + sender);
                continue;
            }
            boolean isBankSms = sender.startsWith("955") || containsAny(body, BANK_KEYWORDS);
            if (!isBankSms || !containsAny(body, PAYMENT_KEYWORDS) || !AMOUNT_PATTERN.matcher(body).find()) {
                AppFileLogger.log(context, "SMS", "skip=non_payment sender=" + sender);
                continue;
            }

            String externalId = "sms:" + ts + ":" + body.hashCode();
            AppFileLogger.log(context, "SMS", "route=bank sender=" + sender + " ext=" + externalId);
            try {
                JSONObject event = new JSONObject();
                event.put("externalId", externalId);
                event.put("sourceApp", "bank");
                event.put("rawTitle", "银行短信提醒");
                event.put("rawText", body);
                event.put("capturedAt", BackendSyncHelper.toIsoUtc(ts));

                PaymentCaptureStore.enqueueEvent(context, event);
                PaymentNotificationPlugin.emitEventIfActive(event);
                if (!PaymentNotificationPlugin.isActive()
                    && PaymentCaptureStore.isBackgroundUploadEnabled(context)) {
                    BackendSyncHelper.uploadPaymentEventAsync(context, event);
                }
            } catch (Exception ignored) {
            }
        }
    }

    private static boolean containsAny(String text, List<String> keywords) {
        for (String kw : keywords) {
            if (text.contains(kw)) {
                return true;
            }
        }
        return false;
    }
}
