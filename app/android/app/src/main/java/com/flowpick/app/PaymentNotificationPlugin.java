package com.flowpick.app;

import android.Manifest;
import android.app.NotificationChannel;
import android.app.NotificationManager;
import android.content.ComponentName;
import android.content.Context;
import android.content.Intent;
import android.content.pm.PackageManager;
import android.media.AudioFormat;
import android.media.AudioRecord;
import android.media.MediaRecorder;
import android.net.Uri;
import android.os.Build;
import android.os.PowerManager;
import android.provider.Settings;
import android.text.TextUtils;
import android.util.Base64;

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

import java.io.ByteArrayOutputStream;
import java.util.List;

@CapacitorPlugin(
    name = "PaymentNotification",
    permissions = {
        @Permission(
            alias = "notifications",
            strings = { Manifest.permission.POST_NOTIFICATIONS }
        ),
        @Permission(
            alias = "sms",
            strings = {
                Manifest.permission.RECEIVE_SMS,
                Manifest.permission.READ_SMS
            }
        ),
        @Permission(
            alias = "microphone",
            strings = { Manifest.permission.RECORD_AUDIO }
        )
    }
)
public class PaymentNotificationPlugin extends Plugin {
    private static final String BUDGET_CHANNEL_ID = "flowpick_budget_alerts";
    private static final int VOICE_SAMPLE_RATE = 16000;
    private static final int MAX_VOICE_PCM_BYTES = VOICE_SAMPLE_RATE * 2 * 60;
    private static volatile PaymentNotificationPlugin activeInstance;

    private final Object voiceLock = new Object();
    private AudioRecord audioRecord;
    private ByteArrayOutputStream pcmBuffer;
    private Thread recordingThread;
    private volatile boolean isRecording = false;
    private long recordingStartMs = 0L;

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
        stopVoiceCaptureInternal();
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

    public static void emitSharedImageIfActive(String base64, String mimeType) {
        if (activeInstance == null || base64 == null || base64.isEmpty()) {
            return;
        }
        JSObject jsObj = new JSObject();
        jsObj.put("base64", base64);
        jsObj.put("mimeType", mimeType == null ? "image/png" : mimeType);
        activeInstance.notifyListeners("sharedImageReceived", jsObj);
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

    private boolean hasSmsPermission() {
        return ContextCompat.checkSelfPermission(getContext(), Manifest.permission.RECEIVE_SMS)
            == PackageManager.PERMISSION_GRANTED
            && ContextCompat.checkSelfPermission(getContext(), Manifest.permission.READ_SMS)
            == PackageManager.PERMISSION_GRANTED;
    }

    @PluginMethod
    public void checkSmsPermission(PluginCall call) {
        JSObject ret = new JSObject();
        ret.put("granted", hasSmsPermission());
        call.resolve(ret);
    }

    @PluginMethod
    public void requestSmsPermission(PluginCall call) {
        if (hasSmsPermission()) {
            JSObject ret = new JSObject();
            ret.put("granted", true);
            call.resolve(ret);
            return;
        }
        requestPermissionForAlias("sms", call, "smsPermCallback");
    }

    @PermissionCallback
    private void smsPermCallback(PluginCall call) {
        boolean granted = getPermissionState("sms") == PermissionState.GRANTED
            || hasSmsPermission();
        JSObject ret = new JSObject();
        ret.put("granted", granted);
        call.resolve(ret);
    }

    private boolean isBatteryOptimizationIgnored() {
        if (Build.VERSION.SDK_INT < Build.VERSION_CODES.M) {
            return true;
        }
        PowerManager pm = getContext().getSystemService(PowerManager.class);
        return pm != null && pm.isIgnoringBatteryOptimizations(getContext().getPackageName());
    }

    @PluginMethod
    public void checkBatteryOptimizationIgnored(PluginCall call) {
        JSObject ret = new JSObject();
        ret.put("granted", isBatteryOptimizationIgnored());
        call.resolve(ret);
    }

    private String openBatteryOptimizationSettingsScreen(String pkg) {
        try {
            Intent intent = new Intent(Settings.ACTION_IGNORE_BATTERY_OPTIMIZATION_SETTINGS);
            intent.addFlags(Intent.FLAG_ACTIVITY_NEW_TASK);
            getContext().startActivity(intent);
            return "settings";
        } catch (Exception ignored) {
            try {
                Intent details = new Intent(Settings.ACTION_APPLICATION_DETAILS_SETTINGS);
                details.setData(Uri.parse("package:" + pkg));
                details.addFlags(Intent.FLAG_ACTIVITY_NEW_TASK);
                getContext().startActivity(details);
                return "app_details";
            } catch (Exception ignored2) {
                return "failed";
            }
        }
    }

    @PluginMethod
    public void requestIgnoreBatteryOptimization(PluginCall call) {
        JSObject ret = new JSObject();
        if (Build.VERSION.SDK_INT < Build.VERSION_CODES.M) {
            ret.put("granted", true);
            ret.put("opened", "already_granted");
            call.resolve(ret);
            return;
        }
        Context ctx = getContext();
        String pkg = ctx.getPackageName();
        if (isBatteryOptimizationIgnored()) {
            String opened = openBatteryOptimizationSettingsScreen(pkg);
            ret.put("granted", true);
            ret.put("opened", opened);
            call.resolve(ret);
            return;
        }
        if (!PaymentCaptureStore.hasTriedBatteryPrompt(ctx)) {
            PaymentCaptureStore.markBatteryPromptTried(ctx);
            try {
                Intent intent = new Intent(Settings.ACTION_REQUEST_IGNORE_BATTERY_OPTIMIZATIONS);
                intent.setData(Uri.parse("package:" + pkg));
                intent.addFlags(Intent.FLAG_ACTIVITY_NEW_TASK);
                ctx.startActivity(intent);
                ret.put("granted", false);
                ret.put("opened", "dialog");
                call.resolve(ret);
                return;
            } catch (Exception ignored) {
                // Fall through to system settings screen below
            }
        }
        String opened = openBatteryOptimizationSettingsScreen(pkg);
        ret.put("granted", isBatteryOptimizationIgnored());
        ret.put("opened", opened);
        call.resolve(ret);
    }

    @PluginMethod
    public void checkAccessibilityPermission(PluginCall call) {
        String enabledServices = Settings.Secure.getString(
            getContext().getContentResolver(),
            Settings.Secure.ENABLED_ACCESSIBILITY_SERVICES
        );
        boolean granted = false;
        if (!TextUtils.isEmpty(enabledServices)) {
            ComponentName cn = new ComponentName(getContext(), PaymentAccessibilityService.class);
            granted = enabledServices.contains(cn.flattenToString())
                || enabledServices.contains(cn.flattenToShortString());
        }
        JSObject ret = new JSObject();
        ret.put("granted", granted);
        ret.put("running", PaymentAccessibilityService.isServiceRunning());
        call.resolve(ret);
    }

    @PluginMethod
    public void openAccessibilitySettings(PluginCall call) {
        Intent intent = new Intent(Settings.ACTION_ACCESSIBILITY_SETTINGS);
        intent.addFlags(Intent.FLAG_ACTIVITY_NEW_TASK);
        getContext().startActivity(intent);
        call.resolve();
    }

    @PluginMethod
    public void consumeSharedImage(PluginCall call) {
        JSONObject obj = PaymentCaptureStore.consumePendingSharedImage(getContext());
        JSObject ret = new JSObject();
        if (obj != null) {
            ret.put("hasImage", true);
            ret.put("base64", obj.optString("base64", ""));
            ret.put("mimeType", obj.optString("mimeType", "image/png"));
        } else {
            ret.put("hasImage", false);
        }
        call.resolve(ret);
    }

    @PluginMethod
    public void getRecentLogs(PluginCall call) {
        int maxLines = call.getInt("maxLines", 200);
        List<String> lines = AppFileLogger.readRecentLines(getContext(), maxLines);
        JSArray arr = new JSArray();
        for (String line : lines) {
            arr.put(line);
        }
        JSObject ret = new JSObject();
        ret.put("lines", arr);
        call.resolve(ret);
    }

    private boolean hasMicrophonePermission() {
        return ContextCompat.checkSelfPermission(getContext(), Manifest.permission.RECORD_AUDIO)
            == PackageManager.PERMISSION_GRANTED;
    }

    @PluginMethod
    public void checkMicrophonePermission(PluginCall call) {
        JSObject ret = new JSObject();
        ret.put("granted", hasMicrophonePermission());
        call.resolve(ret);
    }

    @PluginMethod
    public void requestMicrophonePermission(PluginCall call) {
        if (hasMicrophonePermission()) {
            JSObject ret = new JSObject();
            ret.put("granted", true);
            call.resolve(ret);
            return;
        }
        requestPermissionForAlias("microphone", call, "microphonePermCallback");
    }

    @PermissionCallback
    private void microphonePermCallback(PluginCall call) {
        boolean granted = getPermissionState("microphone") == PermissionState.GRANTED
            || hasMicrophonePermission();
        JSObject ret = new JSObject();
        ret.put("granted", granted);
        call.resolve(ret);
    }

    @PluginMethod
    public void startVoiceRecording(PluginCall call) {
        if (!hasMicrophonePermission()) {
            call.reject("缺少麦克风录音权限");
            return;
        }
        synchronized (voiceLock) {
            if (isRecording) {
                call.resolve();
                return;
            }
            int minBuf = AudioRecord.getMinBufferSize(
                VOICE_SAMPLE_RATE,
                AudioFormat.CHANNEL_IN_MONO,
                AudioFormat.ENCODING_PCM_16BIT
            );
            int bufSize = Math.max(minBuf, 4096);
            try {
                AudioRecord rec = new AudioRecord(
                    MediaRecorder.AudioSource.MIC,
                    VOICE_SAMPLE_RATE,
                    AudioFormat.CHANNEL_IN_MONO,
                    AudioFormat.ENCODING_PCM_16BIT,
                    bufSize
                );
                if (rec.getState() != AudioRecord.STATE_INITIALIZED) {
                    rec.release();
                    call.reject("无法初始化麦克风录音");
                    return;
                }
                pcmBuffer = new ByteArrayOutputStream(32768);
                audioRecord = rec;
                isRecording = true;
                recordingStartMs = System.currentTimeMillis();
                rec.startRecording();
                recordingThread = new Thread(() -> {
                    byte[] chunk = new byte[bufSize];
                    while (isRecording) {
                        int read = rec.read(chunk, 0, chunk.length);
                        if (read > 0) {
                            synchronized (voiceLock) {
                                if (pcmBuffer != null && pcmBuffer.size() < MAX_VOICE_PCM_BYTES) {
                                    pcmBuffer.write(chunk, 0, read);
                                }
                            }
                        }
                    }
                }, "FlowPickVoiceRec");
                recordingThread.start();
                call.resolve();
            } catch (SecurityException | IllegalArgumentException ex) {
                call.reject("启动录音失败: " + ex.getMessage());
            }
        }
    }

    private byte[] stopVoiceCaptureInternal() {
        AudioRecord rec;
        Thread th;
        ByteArrayOutputStream buf;
        synchronized (voiceLock) {
            isRecording = false;
            rec = audioRecord;
            th = recordingThread;
            buf = pcmBuffer;
            audioRecord = null;
            recordingThread = null;
            pcmBuffer = null;
        }
        if (rec != null) {
            try {
                rec.stop();
            } catch (IllegalStateException ignored) {
            }
            rec.release();
        }
        if (th != null) {
            try {
                th.join(600);
            } catch (InterruptedException ignored) {
            }
        }
        return buf == null ? new byte[0] : buf.toByteArray();
    }

    private static byte[] wrapPcmAsWav(byte[] pcm, int sampleRate) {
        int totalDataLen = pcm.length + 36;
        int byteRate = sampleRate * 2;
        byte[] header = new byte[44];
        header[0] = 'R'; header[1] = 'I'; header[2] = 'F'; header[3] = 'F';
        header[4] = (byte) (totalDataLen & 0xff);
        header[5] = (byte) ((totalDataLen >> 8) & 0xff);
        header[6] = (byte) ((totalDataLen >> 16) & 0xff);
        header[7] = (byte) ((totalDataLen >> 24) & 0xff);
        header[8] = 'W'; header[9] = 'A'; header[10] = 'V'; header[11] = 'E';
        header[12] = 'f'; header[13] = 'm'; header[14] = 't'; header[15] = ' ';
        header[16] = 16; header[17] = 0; header[18] = 0; header[19] = 0;
        header[20] = 1; header[21] = 0;
        header[22] = 1; header[23] = 0;
        header[24] = (byte) (sampleRate & 0xff);
        header[25] = (byte) ((sampleRate >> 8) & 0xff);
        header[26] = (byte) ((sampleRate >> 16) & 0xff);
        header[27] = (byte) ((sampleRate >> 24) & 0xff);
        header[28] = (byte) (byteRate & 0xff);
        header[29] = (byte) ((byteRate >> 8) & 0xff);
        header[30] = (byte) ((byteRate >> 16) & 0xff);
        header[31] = (byte) ((byteRate >> 24) & 0xff);
        header[32] = 2; header[33] = 0;
        header[34] = 16; header[35] = 0;
        header[36] = 'd'; header[37] = 'a'; header[38] = 't'; header[39] = 'a';
        header[40] = (byte) (pcm.length & 0xff);
        header[41] = (byte) ((pcm.length >> 8) & 0xff);
        header[42] = (byte) ((pcm.length >> 16) & 0xff);
        header[43] = (byte) ((pcm.length >> 24) & 0xff);
        byte[] wav = new byte[44 + pcm.length];
        System.arraycopy(header, 0, wav, 0, 44);
        System.arraycopy(pcm, 0, wav, 44, pcm.length);
        return wav;
    }

    @PluginMethod
    public void stopVoiceRecording(PluginCall call) {
        long durationMs = Math.max(0L, System.currentTimeMillis() - recordingStartMs);
        byte[] pcm = stopVoiceCaptureInternal();
        if (pcm.length == 0) {
            call.reject("未录到有效声音");
            return;
        }
        byte[] wav = wrapPcmAsWav(pcm, VOICE_SAMPLE_RATE);
        JSObject ret = new JSObject();
        ret.put("base64", Base64.encodeToString(wav, Base64.NO_WRAP));
        ret.put("mimeType", "audio/wav");
        ret.put("durationMs", durationMs);
        call.resolve(ret);
    }

    @PluginMethod
    public void requestAllRuntimePermissions(PluginCall call) {
        if (hasPostNotificationPermission() && hasSmsPermission() && hasMicrophonePermission()) {
            JSObject ret = new JSObject();
            ret.put("notifications", true);
            ret.put("sms", true);
            ret.put("microphone", true);
            call.resolve(ret);
            return;
        }
        String[] aliases = Build.VERSION.SDK_INT >= Build.VERSION_CODES.TIRAMISU
            ? new String[] { "notifications", "sms", "microphone" }
            : new String[] { "sms", "microphone" };
        requestPermissionForAliases(aliases, call, "allRuntimePermCallback");
    }

    @PermissionCallback
    private void allRuntimePermCallback(PluginCall call) {
        JSObject ret = new JSObject();
        ret.put("notifications", hasPostNotificationPermission());
        ret.put("sms", hasSmsPermission());
        ret.put("microphone", hasMicrophonePermission());
        call.resolve(ret);
    }

    @PluginMethod
    public void openAppLaunchManagement(PluginCall call) {
        Context ctx = getContext();
        String pkg = ctx.getPackageName();
        String[][] targets = new String[][] {
            { "com.hihonor.systemmanager", "com.hihonor.systemmanager.startupmgr.ui.StartupNormalAppListActivity" },
            { "com.huawei.systemmanager", "com.huawei.systemmanager.startupmgr.ui.StartupNormalAppListActivity" }
        };
        for (String[] target : targets) {
            try {
                Intent intent = new Intent();
                intent.setComponent(new ComponentName(target[0], target[1]));
                intent.addFlags(Intent.FLAG_ACTIVITY_NEW_TASK);
                ctx.startActivity(intent);
                JSObject ret = new JSObject();
                ret.put("opened", "startup_mgr");
                call.resolve(ret);
                return;
            } catch (Exception ignored) {
            }
        }
        try {
            Intent details = new Intent(Settings.ACTION_APPLICATION_DETAILS_SETTINGS);
            details.setData(Uri.parse("package:" + pkg));
            details.addFlags(Intent.FLAG_ACTIVITY_NEW_TASK);
            ctx.startActivity(details);
            JSObject ret = new JSObject();
            ret.put("opened", "app_details");
            call.resolve(ret);
        } catch (Exception ignored) {
            JSObject ret = new JSObject();
            ret.put("opened", "failed");
            call.resolve(ret);
        }
    }
}
