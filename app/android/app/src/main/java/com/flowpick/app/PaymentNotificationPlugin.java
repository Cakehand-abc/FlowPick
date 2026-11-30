package com.flowpick.app;

import android.content.ComponentName;
import android.content.Intent;
import android.provider.Settings;
import android.text.TextUtils;

import com.getcapacitor.JSArray;
import com.getcapacitor.JSObject;
import com.getcapacitor.Plugin;
import com.getcapacitor.PluginCall;
import com.getcapacitor.PluginMethod;
import com.getcapacitor.annotation.CapacitorPlugin;

import org.json.JSONException;
import org.json.JSONObject;

import java.util.List;

@CapacitorPlugin(name = "PaymentNotification")
public class PaymentNotificationPlugin extends Plugin {
    private static volatile PaymentNotificationPlugin activeInstance;

    @Override
    public void load() {
        super.load();
        activeInstance = this;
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
}
