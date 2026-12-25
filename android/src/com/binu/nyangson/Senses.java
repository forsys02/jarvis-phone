package com.binu.nyangson;

import android.content.Context;
import android.content.Intent;
import android.content.pm.PackageManager;
import android.graphics.Bitmap;
import android.graphics.BitmapFactory;
import android.graphics.ImageFormat;
import android.graphics.Matrix;
import android.hardware.camera2.CameraCaptureSession;
import android.hardware.camera2.CameraCharacteristics;
import android.hardware.camera2.CameraDevice;
import android.hardware.camera2.CameraManager;
import android.hardware.camera2.CaptureRequest;
import android.media.Image;
import android.media.ImageReader;
import android.os.Handler;
import android.os.HandlerThread;
import android.util.Size;
import android.media.AudioAttributes;
import android.media.AudioFormat;
import android.media.AudioManager;
import android.media.AudioRecord;
import android.media.MediaPlayer;
import android.media.MediaRecorder;
import android.speech.tts.TextToSpeech;
import android.speech.tts.UtteranceProgressListener;
import android.util.Base64;

import org.json.JSONObject;

import java.io.ByteArrayOutputStream;
import java.io.File;
import java.io.FileOutputStream;
import java.nio.charset.StandardCharsets;
import java.nio.ByteBuffer;
import java.util.Arrays;
import java.util.Collections;
import java.util.Locale;
import java.util.concurrent.CountDownLatch;
import java.util.concurrent.TimeUnit;

/**
 * 눈귀손의 귀·입. 캡쳐(눈)는 HandService.screenshot, 구조·터치(손)는
 * 기존 접근성 액션이 맡고, 여기는 소리 재생(audio_play)과 소리
 * 듣기(audio_listen)와 실제 카메라 한 장(camera_capture)을 맡는다.
 *
 * audio_play: Muse가 만든 음성 파일(audio_base64, 예: 릴리 목소리
 * mp3)을 폰 스피커로 재생하거나, text를 기기 TTS로 읽는다.
 * audio_listen: 마이크로 짧은 구간(기본 5초, 최대 30초)만 녹음해
 * WAV base64로 돌려준다. 상시 녹음·백그라운드 청취는 없다.
 * 둘 다 실행은 감사 로그에 액션 이름만 남고 내용은 남지 않는다.
 */
final class Senses {
    private Senses() {}

    static final int MAX_AUDIO_BYTES = 3 * 1024 * 1024;
    static final int MAX_TEXT = 1000;

    private static MediaPlayer voicePlayer;
    private static File voiceFile;
    private static TextToSpeech tts;
    private static volatile boolean ttsReady;

    static JSONObject run(Context ctx, String action, JSONObject step,
                          JobExecutor.StopCheck stop) throws Exception {
        switch (action) {
            case "audio_play": return play(ctx, step);
            case "audio_listen": return listen(ctx, step, stop);
            case "audio_stop": return stopAll();
            case "camera_capture": return cameraCapture(ctx, step, stop);
            default: throw new IllegalArgumentException("unknown_sense_action: " + action);
        }
    }

    // ---- 소리 재생 (뮤즈 음성 / 기기 TTS) ----

    private static synchronized JSONObject play(Context ctx, JSONObject step)
            throws Exception {
        String text = step.optString("text", "").trim();
        String b64 = step.optString("audio_base64", "").trim();
        if (!text.isEmpty() && !b64.isEmpty()) {
            throw new IllegalArgumentException("audio_play_text_or_base64_not_both");
        }
        if (text.isEmpty() && b64.isEmpty()) {
            throw new IllegalArgumentException("audio_play_needs_text_or_audio_base64");
        }
        boolean wait = step.optBoolean("wait", false);
        stopVoiceLocked();
        if (!text.isEmpty()) return speak(ctx, step, text, wait);
        return playFile(ctx, step, b64, wait);
    }

    private static JSONObject playFile(Context ctx, JSONObject step,
                                       String b64, boolean wait) throws Exception {
        String format = step.optString("format", "mp3").trim().toLowerCase(Locale.ROOT);
        String ext;
        switch (format) {
            case "mp3": case "m4a": case "wav": case "ogg": case "aac":
            case "flac": ext = format; break;
            default: throw new IllegalArgumentException("bad_audio_format: " + format);
        }
        byte[] bytes;
        try {
            bytes = Base64.decode(b64, Base64.DEFAULT);
        } catch (IllegalArgumentException e) {
            throw new IllegalArgumentException("bad_audio_base64");
        }
        if (bytes.length == 0 || bytes.length > MAX_AUDIO_BYTES) {
            throw new IllegalArgumentException("audio_too_large: " + bytes.length);
        }
        File file = new File(ctx.getCacheDir(),
                "nyangson-voice-" + System.currentTimeMillis() + "." + ext);
        try (FileOutputStream out = new FileOutputStream(file)) {
            out.write(bytes);
        }
        MediaPlayer mp = new MediaPlayer();
        mp.setAudioAttributes(new AudioAttributes.Builder()
                .setUsage(AudioAttributes.USAGE_MEDIA)
                .setContentType(AudioAttributes.CONTENT_TYPE_SPEECH)
                .build());
        mp.setDataSource(file.getAbsolutePath());
        final CountDownLatch done = new CountDownLatch(1);
        mp.setOnCompletionListener(p -> done.countDown());
        mp.setOnErrorListener((p, what, extra) -> { done.countDown(); return true; });
        mp.prepare();
        int duration = mp.getDuration();
        mp.start();
        voicePlayer = mp;
        voiceFile = file;
        boolean finished = false;
        if (wait) {
            long cap = Math.min(Math.max(duration, 0) + 5000L, 180_000L);
            finished = done.await(cap, TimeUnit.MILLISECONDS);
            if (finished) stopVoiceLocked();
        }
        JSONObject o = ok("audio_play");
        o.put("source", "audio_base64");
        o.put("format", format);
        o.put("bytes", bytes.length);
        o.put("duration_ms", duration);
        o.put("playing", !finished && mp.isPlaying());
        o.put("finished", finished);
        o.put("verified", finished || mp.isPlaying());
        return o;
    }

    private static JSONObject speak(Context ctx, JSONObject step,
                                    String text, boolean wait) throws Exception {
        if (text.length() > MAX_TEXT) {
            throw new IllegalArgumentException("audio_text_too_long");
        }
        ensureTts(ctx);
        String language = step.optString("language", "ko-KR").trim();
        Locale locale = Locale.forLanguageTag(language.replace('_', '-'));
        int langResult = tts.setLanguage(locale);
        if (langResult == TextToSpeech.LANG_MISSING_DATA
                || langResult == TextToSpeech.LANG_NOT_SUPPORTED) {
            throw new IllegalStateException("tts_language_not_supported: " + language);
        }
        float rate = (float) Math.max(0.5, Math.min(2.0, step.optDouble("rate", 1.0)));
        float pitch = (float) Math.max(0.5, Math.min(2.0, step.optDouble("pitch", 1.0)));
        tts.setSpeechRate(rate);
        tts.setPitch(pitch);
        String utteranceId = "nyangson-" + System.currentTimeMillis();
        final CountDownLatch done = new CountDownLatch(1);
        final boolean[] error = {false};
        tts.setOnUtteranceProgressListener(new UtteranceProgressListener() {
            @Override public void onStart(String id) {}
            @Override public void onDone(String id) {
                if (utteranceId.equals(id)) done.countDown();
            }
            @Override public void onError(String id) {
                if (utteranceId.equals(id)) { error[0] = true; done.countDown(); }
            }
        });
        android.os.Bundle params = new android.os.Bundle();
        params.putInt(TextToSpeech.Engine.KEY_PARAM_STREAM,
                AudioManager.STREAM_MUSIC);
        int result = tts.speak(text, TextToSpeech.QUEUE_FLUSH, params, utteranceId);
        if (result != TextToSpeech.SUCCESS) {
            throw new IllegalStateException("tts_speak_failed");
        }
        boolean finished = false;
        if (wait) {
            finished = done.await(120, TimeUnit.SECONDS);
            if (error[0]) throw new IllegalStateException("tts_speak_error");
        }
        JSONObject o = ok("audio_play");
        o.put("source", "tts");
        o.put("language", language);
        o.put("chars", text.length());
        o.put("playing", !finished && tts.isSpeaking());
        o.put("finished", finished);
        o.put("verified", finished || tts.isSpeaking());
        return o;
    }

    private static void ensureTts(Context ctx) throws Exception {
        if (tts != null && ttsReady) return;
        final CountDownLatch latch = new CountDownLatch(1);
        final int[] status = {-1};
        tts = new TextToSpeech(ctx.getApplicationContext(), s -> {
            status[0] = s;
            ttsReady = s == TextToSpeech.SUCCESS;
            latch.countDown();
        });
        if (!latch.await(10, TimeUnit.SECONDS) || !ttsReady) {
            throw new IllegalStateException("tts_init_failed: " + status[0]);
        }
    }

    private static synchronized JSONObject stopAll() throws Exception {
        boolean wasPlaying = voicePlayer != null || (tts != null && tts.isSpeaking());
        stopVoiceLocked();
        if (tts != null) tts.stop();
        JSONObject o = ok("audio_stop");
        o.put("was_playing", wasPlaying);
        o.put("verified", true);
        return o;
    }

    private static void stopVoiceLocked() {
        if (voicePlayer != null) {
            try { voicePlayer.stop(); } catch (Exception ignored) {}
            voicePlayer.release();
            voicePlayer = null;
        }
        if (voiceFile != null) {
            //noinspection ResultOfMethodCallIgnored
            voiceFile.delete();
            voiceFile = null;
        }
    }

    // ---- 소리 듣기 (마이크, 짧은 구간만) ----

    private static JSONObject listen(Context ctx, JSONObject step,
                                     JobExecutor.StopCheck stop) throws Exception {
        if (ctx.checkSelfPermission(android.Manifest.permission.RECORD_AUDIO)
                != PackageManager.PERMISSION_GRANTED) {
            Intent i = new Intent(ctx, MainActivity.class)
                    .addFlags(Intent.FLAG_ACTIVITY_NEW_TASK
                            | Intent.FLAG_ACTIVITY_SINGLE_TOP)
                    .putExtra(MainActivity.EXTRA_REQUEST_SENSES, true);
            ctx.startActivity(i);
            throw new IllegalStateException(
                    "audio_listen_permission_needed_request_opened");
        }
        int durationMs = Math.max(1000, Math.min(30_000,
                step.optInt("duration_ms", 5000)));
        int sampleRate = step.optInt("sample_rate", 16000);
        if (sampleRate != 8000 && sampleRate != 16000
                && sampleRate != 44100 && sampleRate != 48000) {
            throw new IllegalArgumentException("bad_sample_rate: " + sampleRate);
        }
        int minBuffer = AudioRecord.getMinBufferSize(sampleRate,
                AudioFormat.CHANNEL_IN_MONO, AudioFormat.ENCODING_PCM_16BIT);
        if (minBuffer <= 0) throw new IllegalStateException("audio_record_unsupported");
        AudioRecord recorder = new AudioRecord(MediaRecorder.AudioSource.MIC,
                sampleRate, AudioFormat.CHANNEL_IN_MONO,
                AudioFormat.ENCODING_PCM_16BIT, Math.max(minBuffer, sampleRate));
        if (recorder.getState() != AudioRecord.STATE_INITIALIZED) {
            recorder.release();
            throw new IllegalStateException("audio_record_init_failed");
        }
        int targetBytes = sampleRate * 2 * durationMs / 1000;
        ByteArrayOutputStream pcm = new ByteArrayOutputStream(targetBytes);
        byte[] chunk = new byte[Math.max(1024, minBuffer)];
        long started = System.currentTimeMillis();
        try {
            recorder.startRecording();
            while (pcm.size() < targetBytes) {
                if (stop != null && stop.stopped()) {
                    throw new IllegalStateException("stopped_by_user");
                }
                int want = Math.min(chunk.length, targetBytes - pcm.size());
                int read = recorder.read(chunk, 0, want);
                if (read < 0) {
                    throw new IllegalStateException("audio_record_read_failed: " + read);
                }
                if (read == 0) {
                    Thread.sleep(10);
                    if (System.currentTimeMillis() - started > durationMs + 5000L) {
                        throw new IllegalStateException("audio_record_timeout");
                    }
                    continue;
                }
                pcm.write(chunk, 0, read);
            }
        } finally {
            try { recorder.stop(); } catch (Exception ignored) {}
            recorder.release();
        }
        byte[] pcmBytes = pcm.toByteArray();
        byte[] wav = wavWrap(pcmBytes, sampleRate);
        double sumSq = 0;
        int peak = 0;
        for (int i = 0; i + 1 < pcmBytes.length; i += 2) {
            int sample = (pcmBytes[i] & 0xFF) | (pcmBytes[i + 1] << 8);
            sumSq += (double) sample * sample;
            peak = Math.max(peak, Math.abs(sample));
        }
        int samples = pcmBytes.length / 2;
        double rms = samples > 0 ? Math.sqrt(sumSq / samples) : 0;
        JSONObject o = ok("audio_listen");
        o.put("mime", "audio/wav");
        o.put("format", "wav");
        o.put("sample_rate", sampleRate);
        o.put("channels", 1);
        o.put("duration_ms", samples * 1000 / sampleRate);
        o.put("bytes", wav.length);
        o.put("rms", Math.round(rms));
        o.put("peak", peak);
        o.put("captured_at", started);
        o.put("audio_base64", Base64.encodeToString(wav, Base64.NO_WRAP));
        return o;
    }


    // ---- 카메라 눈 (한 장만, 상시 촬영·동영상 없음) ----

    private static JSONObject cameraCapture(Context ctx, JSONObject step,
                                            JobExecutor.StopCheck stop)
            throws Exception {
        if (InstallMode.active(ctx)) {
            throw new SecurityException(
                    "install_mode_action_blocked: camera_capture");
        }
        if (ctx.checkSelfPermission(android.Manifest.permission.CAMERA)
                != PackageManager.PERMISSION_GRANTED) {
            Intent i = new Intent(ctx, MainActivity.class)
                    .addFlags(Intent.FLAG_ACTIVITY_NEW_TASK
                            | Intent.FLAG_ACTIVITY_SINGLE_TOP)
                    .putExtra(MainActivity.EXTRA_REQUEST_SENSES, true);
            ctx.startActivity(i);
            throw new IllegalStateException(
                    "camera_capture_permission_needed_request_opened");
        }
        String facing = step.optString("facing", "back").trim().toLowerCase(Locale.ROOT);
        int maxWidth = Math.max(320, Math.min(1920, step.optInt("max_width", 1280)));
        int quality = Math.max(40, Math.min(90, step.optInt("quality", 80)));
        int wantFacing = "front".equals(facing)
                ? CameraCharacteristics.LENS_FACING_FRONT
                : CameraCharacteristics.LENS_FACING_BACK;
        CameraManager cm = ctx.getSystemService(CameraManager.class);
        if (cm == null) throw new IllegalStateException("camera_unavailable");
        String cameraId = null;
        CameraCharacteristics chars = null;
        for (String id : cm.getCameraIdList()) {
            CameraCharacteristics c = cm.getCameraCharacteristics(id);
            Integer f = c.get(CameraCharacteristics.LENS_FACING);
            if (f != null && f == wantFacing) { cameraId = id; chars = c; break; }
        }
        if (cameraId == null) {
            throw new IllegalStateException("camera_not_found: " + facing);
        }
        Size[] sizes = chars.get(CameraCharacteristics.SCALER_STREAM_CONFIGURATION_MAP)
                .getOutputSizes(ImageFormat.JPEG);
        Size chosen = null;
        for (Size s : sizes) {
            if (s.getWidth() <= 1920 && s.getWidth() >= 640
                    && (chosen == null || s.getWidth() > chosen.getWidth())) {
                chosen = s;
            }
        }
        if (chosen == null) chosen = sizes[0];
        Integer sensorOrientation = chars.get(
                CameraCharacteristics.SENSOR_ORIENTATION);
        int rotation = sensorOrientation == null ? 0 : sensorOrientation;
        if (wantFacing == CameraCharacteristics.LENS_FACING_FRONT) {
            rotation = (360 - rotation) % 360;
        }

        HandlerThread thread = new HandlerThread("nyangson-camera");
        thread.start();
        Handler handler = new Handler(thread.getLooper());
        ImageReader reader = ImageReader.newInstance(chosen.getWidth(),
                chosen.getHeight(), ImageFormat.JPEG, 2);
        final byte[][] jpegBox = new byte[1][];
        final String[] errorBox = new String[1];
        final CountDownLatch imageLatch = new CountDownLatch(1);
        reader.setOnImageAvailableListener(r -> {
            try (Image image = r.acquireLatestImage()) {
                if (image != null) {
                    ByteBuffer buf = image.getPlanes()[0].getBuffer();
                    byte[] bytes = new byte[buf.remaining()];
                    buf.get(bytes);
                    jpegBox[0] = bytes;
                }
            } catch (Exception e) {
                errorBox[0] = String.valueOf(e.getMessage());
            } finally {
                imageLatch.countDown();
            }
        }, handler);
        final CameraDevice[] deviceBox = new CameraDevice[1];
        final CountDownLatch openLatch = new CountDownLatch(1);
        long started = System.currentTimeMillis();
        try {
            cm.openCamera(cameraId, new CameraDevice.StateCallback() {
                @Override public void onOpened(CameraDevice camera) {
                    deviceBox[0] = camera;
                    openLatch.countDown();
                }
                @Override public void onDisconnected(CameraDevice camera) {
                    errorBox[0] = "camera_disconnected";
                    camera.close();
                    openLatch.countDown();
                }
                @Override public void onError(CameraDevice camera, int error) {
                    errorBox[0] = "camera_error: " + error;
                    camera.close();
                    openLatch.countDown();
                }
            }, handler);
            if (!openLatch.await(10, TimeUnit.SECONDS) || deviceBox[0] == null) {
                throw new IllegalStateException(errorBox[0] != null
                        ? errorBox[0] : "camera_open_timeout");
            }
            CameraDevice camera = deviceBox[0];
            final CameraCaptureSession[] sessionBox = new CameraCaptureSession[1];
            final CountDownLatch sessionLatch = new CountDownLatch(1);
            camera.createCaptureSession(
                    Collections.singletonList(reader.getSurface()),
                    new CameraCaptureSession.StateCallback() {
                        @Override public void onConfigured(
                                CameraCaptureSession session) {
                            sessionBox[0] = session;
                            sessionLatch.countDown();
                        }
                        @Override public void onConfigureFailed(
                                CameraCaptureSession session) {
                            errorBox[0] = "camera_configure_failed";
                            sessionLatch.countDown();
                        }
                    }, handler);
            if (!sessionLatch.await(10, TimeUnit.SECONDS)
                    || sessionBox[0] == null) {
                throw new IllegalStateException(errorBox[0] != null
                        ? errorBox[0] : "camera_configure_timeout");
            }
            CaptureRequest.Builder req = camera.createCaptureRequest(
                    CameraDevice.TEMPLATE_STILL_CAPTURE);
            req.addTarget(reader.getSurface());
            req.set(CaptureRequest.CONTROL_AF_MODE,
                    CaptureRequest.CONTROL_AF_MODE_CONTINUOUS_PICTURE);
            req.set(CaptureRequest.CONTROL_AE_MODE,
                    CaptureRequest.CONTROL_AE_MODE_ON);
            req.set(CaptureRequest.JPEG_QUALITY, (byte) quality);
            sessionBox[0].capture(req.build(), null, handler);
            long deadline = System.currentTimeMillis() + 15_000L;
            while (!imageLatch.await(250, TimeUnit.MILLISECONDS)) {
                if (stop != null && stop.stopped()) {
                    throw new IllegalStateException("stopped_by_user");
                }
                if (System.currentTimeMillis() > deadline) {
                    throw new IllegalStateException("camera_capture_timeout");
                }
            }
            if (jpegBox[0] == null) {
                throw new IllegalStateException(errorBox[0] != null
                        ? errorBox[0] : "camera_no_image");
            }
        } finally {
            if (deviceBox[0] != null) deviceBox[0].close();
            reader.close();
            thread.quitSafely();
        }
        Bitmap bitmap = BitmapFactory.decodeByteArray(
                jpegBox[0], 0, jpegBox[0].length);
        if (bitmap == null) throw new IllegalStateException("camera_decode_failed");
        if (rotation != 0) {
            Matrix m = new Matrix();
            m.postRotate(rotation);
            Bitmap rotated = Bitmap.createBitmap(bitmap, 0, 0,
                    bitmap.getWidth(), bitmap.getHeight(), m, true);
            if (rotated != bitmap) { bitmap.recycle(); bitmap = rotated; }
        }
        if (bitmap.getWidth() > maxWidth) {
            int h = Math.max(1, bitmap.getHeight() * maxWidth / bitmap.getWidth());
            Bitmap scaled = Bitmap.createScaledBitmap(bitmap, maxWidth, h, true);
            if (scaled != bitmap) { bitmap.recycle(); bitmap = scaled; }
        }
        ByteArrayOutputStream out = new ByteArrayOutputStream();
        bitmap.compress(Bitmap.CompressFormat.JPEG, quality, out);
        byte[] jpeg = out.toByteArray();
        JSONObject o = ok("camera_capture");
        o.put("mime", "image/jpeg");
        o.put("format", "jpeg");
        o.put("facing", facing);
        o.put("width", bitmap.getWidth());
        o.put("height", bitmap.getHeight());
        o.put("bytes", jpeg.length);
        o.put("captured_at", started);
        o.put("image_base64", Base64.encodeToString(jpeg, Base64.NO_WRAP));
        bitmap.recycle();
        return o;
    }

    private static byte[] wavWrap(byte[] pcm, int sampleRate) throws Exception {
        ByteArrayOutputStream out = new ByteArrayOutputStream(44 + pcm.length);
        writeAscii(out, "RIFF");
        writeIntLe(out, 36 + pcm.length);
        writeAscii(out, "WAVEfmt ");
        writeIntLe(out, 16);            // fmt chunk size
        writeShortLe(out, 1);           // PCM
        writeShortLe(out, 1);           // mono
        writeIntLe(out, sampleRate);
        writeIntLe(out, sampleRate * 2); // byte rate
        writeShortLe(out, 2);           // block align
        writeShortLe(out, 16);          // bits per sample
        writeAscii(out, "data");
        writeIntLe(out, pcm.length);
        out.write(pcm);
        return out.toByteArray();
    }

    private static void writeAscii(ByteArrayOutputStream out, String s)
            throws Exception {
        out.write(s.getBytes(StandardCharsets.US_ASCII));
    }

    private static void writeIntLe(ByteArrayOutputStream out, int v) {
        out.write(v & 0xFF); out.write((v >> 8) & 0xFF);
        out.write((v >> 16) & 0xFF); out.write((v >> 24) & 0xFF);
    }

    private static void writeShortLe(ByteArrayOutputStream out, int v) {
        out.write(v & 0xFF); out.write((v >> 8) & 0xFF);
    }

    private static JSONObject ok(String action) throws Exception {
        JSONObject o = new JSONObject();
        o.put("ok", true);
        o.put(action, true);
        return o;
    }
}
