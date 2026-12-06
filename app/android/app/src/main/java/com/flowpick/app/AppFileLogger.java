package com.flowpick.app;

import android.content.Context;

import java.io.BufferedReader;
import java.io.File;
import java.io.FileInputStream;
import java.io.FileOutputStream;
import java.io.InputStreamReader;
import java.nio.charset.StandardCharsets;
import java.text.SimpleDateFormat;
import java.util.ArrayList;
import java.util.Arrays;
import java.util.Date;
import java.util.LinkedList;
import java.util.List;
import java.util.Locale;
import java.util.TimeZone;
import java.util.concurrent.ExecutorService;
import java.util.concurrent.Executors;
import java.util.regex.Pattern;

/**
 * 30-day rolling diagnostic file logger stored under app private files/logs/.
 */
public final class AppFileLogger {
    private static final int RETENTION_DAYS = 30;
    private static final long RETENTION_MS = RETENTION_DAYS * 24L * 60L * 60L * 1000L;
    private static final Pattern DIGITS_10_PLUS = Pattern.compile("\\d{10,}");
    private static final Pattern BEARER_TOKEN = Pattern.compile("(?i)Bearer\\s+[A-Za-z0-9\\-._~+/]+=*");
    private static final ExecutorService LOG_EXECUTOR = Executors.newSingleThreadExecutor();
    private static final Object FILE_LOCK = new Object();
    private static volatile String lastCleanupDay = "";

    private AppFileLogger() {}

    public static String mask(String input) {
        if (input == null) {
            return "";
        }
        String noBearer = BEARER_TOKEN.matcher(input).replaceAll("Bearer ***");
        return DIGITS_10_PLUS.matcher(noBearer).replaceAll("***");
    }

    public static void log(Context context, String tag, String message) {
        if (context == null) {
            return;
        }
        final Context appCtx = context.getApplicationContext();
        final long nowMs = System.currentTimeMillis();
        final String safeTag = tag == null ? "APP" : tag;
        final String safeMsg = mask(message).replace('\r', ' ');

        LOG_EXECUTOR.execute(() -> {
            synchronized (FILE_LOCK) {
                try {
                    TimeZone tz = TimeZone.getTimeZone("Asia/Shanghai");
                    SimpleDateFormat dayFmt = new SimpleDateFormat("yyyy-MM-dd", Locale.US);
                    dayFmt.setTimeZone(tz);
                    SimpleDateFormat tsFmt = new SimpleDateFormat("yyyy-MM-dd HH:mm:ss.SSS", Locale.US);
                    tsFmt.setTimeZone(tz);

                    Date now = new Date(nowMs);
                    String dayKey = dayFmt.format(now);
                    String line = tsFmt.format(now) + " [" + safeTag + "] " + safeMsg + "\n";

                    File dir = new File(appCtx.getFilesDir(), "logs");
                    if (!dir.exists()) {
                        //noinspection ResultOfMethodCallIgnored
                        dir.mkdirs();
                    }
                    File target = new File(dir, "flowpick-" + dayKey + ".log");
                    try (FileOutputStream fos = new FileOutputStream(target, true)) {
                        fos.write(line.getBytes(StandardCharsets.UTF_8));
                    }

                    if (!dayKey.equals(lastCleanupDay)) {
                        lastCleanupDay = dayKey;
                        pruneOldLogs(dir, nowMs);
                    }
                } catch (Exception ignored) {
                }
            }
        });
    }

    public static List<String> readRecentLines(Context context, int maxLines) {
        List<String> empty = new ArrayList<>();
        if (context == null || maxLines <= 0) {
            return empty;
        }
        int limit = Math.min(maxLines, 500);
        synchronized (FILE_LOCK) {
            File dir = new File(context.getApplicationContext().getFilesDir(), "logs");
            if (!dir.isDirectory()) {
                return empty;
            }
            File[] files = dir.listFiles((d, name) -> name.startsWith("flowpick-") && name.endsWith(".log"));
            if (files == null || files.length == 0) {
                return empty;
            }
            Arrays.sort(files, (a, b) -> a.getName().compareTo(b.getName()));
            LinkedList<String> ring = new LinkedList<>();
            for (File f : files) {
                try (BufferedReader br = new BufferedReader(
                    new InputStreamReader(new FileInputStream(f), StandardCharsets.UTF_8)
                )) {
                    String row;
                    while ((row = br.readLine()) != null) {
                        if (ring.size() >= limit) {
                            ring.removeFirst();
                        }
                        ring.addLast(row);
                    }
                } catch (Exception ignored) {
                }
            }
            return new ArrayList<>(ring);
        }
    }

    private static void pruneOldLogs(File dir, long nowMs) {
        File[] files = dir.listFiles((d, name) -> name.startsWith("flowpick-") && name.endsWith(".log"));
        if (files == null) {
            return;
        }
        for (File f : files) {
            if (nowMs - f.lastModified() > RETENTION_MS) {
                //noinspection ResultOfMethodCallIgnored
                f.delete();
            }
        }
    }
}
