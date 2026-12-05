package com.flowpick.app;

import android.Manifest;
import android.app.NotificationChannel;
import android.app.NotificationManager;
import android.content.ComponentName;
import android.content.Intent;
import android.content.pm.PackageManager;
import android.os.Build;
import android.provider.Settings;
import android.text.TextUtils;

import androidx.core.app.NotificationCompat;
import androidx.core.app.NotificationManagerCompat;
import androidx.core.content.ContextCompat;

import com.getcapacitor.JSArray;
import com.getcapacitor.JSObject;
import com.getcapacitor.PermissionState;
import com.getcapacitor.Plugin;
import com.getcapacitor.PluginCall;
import com.getcapacitor.PluginMethod;
import com.getcapacitor.annotation.CapacitorPlugin;
import com.getcapacitor.annotation.Permission;
import com.getcapacitor.annotation.PermissionCallback;

import org.json.JSONException;
import org.json.JSONObject;

import java.util.List;

@CapacitorPlugin(
    name = "PaymentNotification",
    permissions = {
        @Permission(
            alias = "notifications",
            strings = { Manifest.permission.POST_NOTIFICATIONS }
        )
    }
)
public class PaymentNotificationPlugin extends Plugin {
    private static final String BUDGET_CHANNEL_ID = "flowpick_budget_alerts";
    private static volatile PaymentNotificationPlugin activeInstance;

    @Override
    public void load() {
        super.load();
        activeInstance = this;
        ensureBudgetNotificationChannel();
    }

    private void ensureBudgetNotificationChannel() {
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.O) {
            NotificationChannel channel = new NotificationChannel(
                BUDGET_CHANNEL_ID,
                "预算预警提醒",
                NotificationManager.IMPORTANCE_HIGH
            );
            channel.setDescription("当分类或月度总预算达到 80% / 100% 时弹出提醒");
            NotificationManager nm = getContext().getSystemService(NotificationManager.class);
            if (nm != null) {
                nm.createNotificationChannel(channel);
            }
        }
    }

    @Override
    protected void handleOnDestroy() {
        if (activeInstance == this) {
            activeInstance = null;
        }
        super.handleOnDestroy();
    }

    public static boolean isActive() {
        return activeInstance != null;
    }

    public static void emitEventIfActive(JSONObject event) {
        if (activeInstance == null) {
            return;
        }
        try {
            JSObject jsObj = JSObject.fromJSONObject(event);
            activeInstance.notifyListeners("paymentCaptured", jsObj);
        } catch (JSONException ignored) {
        }
    }

    @PluginMethod
    public void checkNotificationPermission(PluginCall call) {
        String flat = Settings.Secure.getString(
            getContext().getContentResolver(),
            "enabled_notification_listeners"
        );
        boolean granted = false;
        if (!TextUtils.isEmpty(flat)) {
            ComponentName cn = new ComponentName(
                getContext(),
                PaymentNotificationListenerService.class
            );
            granted = flat.contains(cn.flattenToString())
                || flat.contains(cn.flattenToShortString());
        }
        JSObject ret = new JSObject();
        ret.put("granted", granted);
        call.resolve(ret);
    }

    @PluginMethod
    public void openNotificationPermissionSettings(PluginCall call) {
        Intent intent = new Intent(Settings.ACTION_NOTIFICATION_LISTENER_SETTINGS);
        intent.addFlags(Intent.FLAG_ACTIVITY_NEW_TASK);
        getContext().startActivity(intent);
        call.resolve();
    }

    @PluginMethod
    public void syncAuthConfig(PluginCall call) {
        String apiBaseUrl = call.getString("apiBaseUrl", "");
        String accessToken = call.getString("accessToken", "");
        boolean bgUpload = Boolean.TRUE.equals(call.getBoolean("backgroundUploadEnabled", false));
        PaymentCaptureStore.saveAuthConfig(getContext(), apiBaseUrl, accessToken, bgUpload);
        call.resolve();
    }

    @PluginMethod
    public void drainPendingEvents(PluginCall call) {
        List<JSONObject> events = PaymentCaptureStore.drainEvents(getContext());
        JSArray arr = new JSArray();
        for (JSONObject obj : events) {
            try {
                arr.put(JSObject.fromJSONObject(obj));
            } catch (JSONException ignored) {
            }
        }
        JSObject ret = new JSObject();
        ret.put("events", arr);
        call.resolve(ret);
    }

    @PluginMethod
    public void removePendingEvent(PluginCall call) {
        String externalId = call.getString("externalId", "");
        PaymentCaptureStore.removeByExternalId(getContext(), externalId);
        call.resolve();
    }

    private boolean hasPostNotificationPermission() {
        if (Build.VERSION.SDK_INT < Build.VERSION_CODES.TIRAMISU) {
            return true;
        }
        return ContextCompat.checkSelfPermission(
            getContext(),
            Manifest.permission.POST_NOTIFICATIONS
        ) == PackageManager.PERMISSION_GRANTED;
    }

    @PluginMethod
    public void checkPostNotificationPermission(PluginCall call) {
        JSObject ret = new JSObject();
        ret.put("granted", hasPostNotificationPermission());
        call.resolve(ret);
    }

    @PluginMethod
    public void requestPostNotificationPermission(PluginCall call) {
        if (Build.VERSION.SDK_INT < Build.VERSION_CODES.TIRAMISU || hasPostNotificationPermission()) {
            JSObject ret = new JSObject();
            ret.put("granted", true);
            call.resolve(ret);
            return;
        }
        requestPermissionForAlias("notifications", call, "postNotificationPermCallback");
    }

    @PermissionCallback
    private void postNotificationPermCallback(PluginCall call) {
        boolean granted = getPermissionState("notifications") == PermissionState.GRANTED
            || hasPostNotificationPermission();
        JSObject ret = new JSObject();
        ret.put("granted", granted);
        call.resolve(ret);
    }

    @PluginMethod
    public void showBudgetNotification(PluginCall call) {
        JSObject ret = new JSObject();
        if (!hasPostNotificationPermission()) {
            ret.put("sent", false);
            call.resolve(ret);
            return;
        }
        String title = call.getString("title", "FlowPick 预算提醒");
        String body = call.getString("body", "");
        int notificationId = call.getInt("notificationId", 1001);

        NotificationCompat.Builder builder = new NotificationCompat.Builder(
            getContext(),
            BUDGET_CHANNEL_ID
        )
            .setSmallIcon(android.R.drawable.ic_dialog_info)
            .setContentTitle(title)
            .setContentText(body)
            .setStyle(new NotificationCompat.BigTextStyle().bigText(body))
            .setPriority(NotificationCompat.PRIORITY_HIGH)
            .setAutoCancel(true);

        NotificationManagerCompat.from(getContext()).notify(notificationId, builder.build());
        ret.put("sent", true);
        call.resolve(ret);
    }

    @PluginMethod
    public void getDeviceId(PluginCall call) {
        String androidId = Settings.Secure.getString(
            getContext().getContentResolver(),
            Settings.Secure.ANDROID_ID
        );
        JSObject ret = new JSObject();
        ret.put("deviceId", androidId == null ? "" : androidId);
        call.resolve(ret);
    }
}
