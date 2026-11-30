package com.flowpick.app;

import android.content.Context;
import android.content.SharedPreferences;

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
        prefs(context).edit()
            .putString(KEY_API_BASE_URL, apiBaseUrl == null ? "" : apiBaseUrl.trim())
            .putString(KEY_ACCESS_TOKEN, accessToken == null ? "" : accessToken.trim())
            .putBoolean(KEY_BG_UPLOAD, backgroundUploadEnabled)
            .apply();
    }

    public static synchronized String getApiBaseUrl(Context context) {
        return prefs(context).getString(KEY_API_BASE_URL, "");
    }

    public static synchronized String getAccessToken(Context context) {
        return prefs(context).getString(KEY_ACCESS_TOKEN, "");
    }

    public static synchronized boolean isBackgroundUploadEnabled(Context context) {
        return prefs(context).getBoolean(KEY_BG_UPLOAD, false);
    }

    public static synchronized void enqueueEvent(Context context, JSONObject event) {
        JSONArray current = readArray(context);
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
        prefs(context).edit().putString(KEY_EVENTS, current.toString()).apply();
    }

    public static synchronized void removeByExternalId(Context context, String externalId) {
        if (externalId == null || externalId.isEmpty()) {
            return;
        }
        JSONArray current = readArray(context);
        JSONArray next = new JSONArray();
        for (int i = 0; i < current.length(); i++) {
            JSONObject item = current.optJSONObject(i);
            if (item != null && !externalId.equals(item.optString("externalId", ""))) {
                next.put(item);
            }
        }
        prefs(context).edit().putString(KEY_EVENTS, next.toString()).apply();
    }

    public static synchronized List<JSONObject> drainEvents(Context context) {
        JSONArray current = readArray(context);
        List<JSONObject> list = new ArrayList<>();
        for (int i = 0; i < current.length(); i++) {
            JSONObject item = current.optJSONObject(i);
            if (item != null) {
                list.add(item);
            }
        }
        prefs(context).edit().putString(KEY_EVENTS, "[]").apply();
        return list;
    }

    private static JSONArray readArray(Context context) {
        String raw = prefs(context).getString(KEY_EVENTS, "[]");
        try {
            return new JSONArray(raw);
        } catch (Exception e) {
            return new JSONArray();
        }
    }
}
