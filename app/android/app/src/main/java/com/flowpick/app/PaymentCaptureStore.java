package com.flowpick.app;

import android.content.Context;
import android.content.SharedPreferences;
import android.provider.Settings;

import org.json.JSONArray;
import org.json.JSONObject;

import java.util.ArrayList;
import java.util.List;

public final class PaymentCaptureStore {
    private static final String PREF_NAME = "flowpick_payment_capture";
    private static final String KEY_API_BASE_URL = "api_base_url";
    private static final String KEY_ACCESS_TOKEN = "access_token";
    private static final String KEY_BG_UPLOAD = "bg_upload_enabled";
    private static final String KEY_EVENTS = "pending_events";
    private static final String KEY_DCA_EVENTS = "pending_dca_events";
    private static final String KEY_SHARED_IMG_B64 = "shared_image_base64";
    private static final String KEY_SHARED_IMG_MIME = "shared_image_mime";
    private static final String KEY_NOTIFIED_PREFIX = "notified_date_";
    private static final String KEY_BATTERY_PROMPT_TRIED = "battery_prompt_tried";
    private static final int MAX_EVENTS = 100;

    private PaymentCaptureStore() {}

    private static SharedPreferences prefs(Context context) {
        return context.getApplicationContext().getSharedPreferences(PREF_NAME, Context.MODE_PRIVATE);
    }

    public static synchronized void saveAuthConfig(
        Context context,
        String apiBaseUrl,
        String accessToken,
        boolean backgroundUploadEnabled
    ) {
        SharedPreferences.Editor ed = prefs(context).edit();
        if (apiBaseUrl != null && !apiBaseUrl.trim().isEmpty()) {
            ed.putString(KEY_API_BASE_URL, apiBaseUrl.trim());
        }
        if (accessToken != null && !accessToken.trim().isEmpty()) {
            ed.putString(KEY_ACCESS_TOKEN, accessToken.trim());
        }
        ed.putBoolean(KEY_BG_UPLOAD, backgroundUploadEnabled).apply();
    }

    public static synchronized void saveAccessToken(Context context, String accessToken) {
        if (accessToken != null && !accessToken.trim().isEmpty()) {
            prefs(context).edit().putString(KEY_ACCESS_TOKEN, accessToken.trim()).apply();
        }
    }

    public static synchronized String getApiBaseUrl(Context context) {
        return prefs(context).getString(KEY_API_BASE_URL, "http://8.156.43.67:8000");
    }

    public static synchronized String getAccessToken(Context context) {
        return prefs(context).getString(KEY_ACCESS_TOKEN, "");
    }

    public static synchronized boolean isBackgroundUploadEnabled(Context context) {
        return prefs(context).getBoolean(KEY_BG_UPLOAD, true);
    }

    public static String getDeviceId(Context context) {
        String androidId = Settings.Secure.getString(
            context.getApplicationContext().getContentResolver(),
            Settings.Secure.ANDROID_ID
        );
        return androidId == null ? "" : androidId;
    }

    public static synchronized void enqueueEvent(Context context, JSONObject event) {
        enqueueIntoKey(context, KEY_EVENTS, event);
    }

    public static synchronized void removeByExternalId(Context context, String externalId) {
        removeByIdFromKey(context, KEY_EVENTS, externalId);
    }

    public static synchronized List<JSONObject> getEvents(Context context) {
        return readListFromKey(context, KEY_EVENTS);
    }

    public static synchronized List<JSONObject> drainEvents(Context context) {
        List<JSONObject> list = readListFromKey(context, KEY_EVENTS);
        prefs(context).edit().putString(KEY_EVENTS, "[]").apply();
        return list;
    }

    public static synchronized void enqueueDcaEvent(Context context, JSONObject event) {
        enqueueIntoKey(context, KEY_DCA_EVENTS, event);
    }

    public static synchronized List<JSONObject> getDcaEvents(Context context) {
        return readListFromKey(context, KEY_DCA_EVENTS);
    }

    public static synchronized void removeDcaEvent(Context context, String externalId) {
        removeByIdFromKey(context, KEY_DCA_EVENTS, externalId);
    }

    public static synchronized void savePendingSharedImage(
        Context context,
        String base64,
        String mimeType
    ) {
        prefs(context).edit()
            .putString(KEY_SHARED_IMG_B64, base64 == null ? "" : base64)
            .putString(KEY_SHARED_IMG_MIME, mimeType == null ? "image/png" : mimeType)
            .apply();
    }

    public static synchronized JSONObject consumePendingSharedImage(Context context) {
        SharedPreferences sp = prefs(context);
        String b64 = sp.getString(KEY_SHARED_IMG_B64, "");
        if (b64 == null || b64.isEmpty()) {
            return null;
        }
        String mime = sp.getString(KEY_SHARED_IMG_MIME, "image/png");
        sp.edit().remove(KEY_SHARED_IMG_B64).remove(KEY_SHARED_IMG_MIME).apply();
        JSONObject obj = new JSONObject();
        try {
            obj.put("base64", b64);
            obj.put("mimeType", mime);
        } catch (Exception ignored) {
            return null;
        }
        return obj;
    }

    public static synchronized boolean wasNotifiedToday(Context context, String key, String todayKey) {
        return todayKey.equals(prefs(context).getString(KEY_NOTIFIED_PREFIX + key, ""));
    }

    public static synchronized void markNotifiedToday(Context context, String key, String todayKey) {
        prefs(context).edit().putString(KEY_NOTIFIED_PREFIX + key, todayKey).apply();
    }

    public static synchronized boolean hasTriedBatteryPrompt(Context context) {
        return prefs(context).getBoolean(KEY_BATTERY_PROMPT_TRIED, false);
    }

    public static synchronized void markBatteryPromptTried(Context context) {
        prefs(context).edit().putBoolean(KEY_BATTERY_PROMPT_TRIED, true).apply();
    }

    private static void enqueueIntoKey(Context context, String key, JSONObject event) {
        JSONArray current = readArray(context, key);
        String extId = event.optString("externalId", "");
        if (!extId.isEmpty()) {
            for (int i = 0; i < current.length(); i++) {
                JSONObject item = current.optJSONObject(i);
                if (item != null && extId.equals(item.optString("externalId", ""))) {
                    return;
                }
            }
        }
        current.put(event);
        while (current.length() > MAX_EVENTS) {
            current.remove(0);
        }
        prefs(context).edit().putString(key, current.toString()).apply();
    }

    private static void removeByIdFromKey(Context context, String key, String externalId) {
        if (externalId == null || externalId.isEmpty()) {
            return;
        }
        JSONArray current = readArray(context, key);
        JSONArray next = new JSONArray();
        for (int i = 0; i < current.length(); i++) {
            JSONObject item = current.optJSONObject(i);
            if (item != null && !externalId.equals(item.optString("externalId", ""))) {
                next.put(item);
            }
        }
        prefs(context).edit().putString(key, next.toString()).apply();
    }

    private static List<JSONObject> readListFromKey(Context context, String key) {
        JSONArray current = readArray(context, key);
        List<JSONObject> list = new ArrayList<>();
        for (int i = 0; i < current.length(); i++) {
            JSONObject item = current.optJSONObject(i);
            if (item != null) {
                list.add(item);
            }
        }
        return list;
    }

    private static JSONArray readArray(Context context, String key) {
        String raw = prefs(context).getString(key, "[]");
        try {
            return new JSONArray(raw);
        } catch (Exception e) {
            return new JSONArray();
        }
    }
}
