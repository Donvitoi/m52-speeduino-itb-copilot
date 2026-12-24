package m52copilot;

import java.io.File;
import java.util.concurrent.LinkedBlockingDeque;
import javax.sound.sampled.AudioFormat;
import javax.sound.sampled.AudioSystem;
import javax.sound.sampled.SourceDataLine;

/**
 * Short local speech + 2.5 kHz PCM earcon for urgent alerts. Strictly Java 8 compatible
 * (uses {@code Redirect.to(NUL|/dev/null)} instead of Java 9+ {@code Redirect.DISCARD}).
 */
final class Voice {
    private static final File DEV_NULL = new File(System.getProperty("os.name", "").toLowerCase().contains("win") ? "NUL" : "/dev/null");
    private final LinkedBlockingDeque<String> queue = new LinkedBlockingDeque<>(4);
    private String[] command;
    volatile boolean on;
    private volatile Process speaking;
    private String last = "";
    private long lastAt;

    Voice() {
        String os = System.getProperty("os.name", "").toLowerCase();
        if (os.contains("mac")) command = new String[] {"/usr/bin/say", "-v", "Luciana"};
        else if (os.contains("win")) command = new String[] {"powershell", "-NoProfile", "-Command", "Add-Type -AssemblyName System.Speech; $s=New-Object System.Speech.Synthesis.SpeechSynthesizer; $s.Speak([Console]::In.ReadToEnd())"};
        else command = new String[] {"spd-say", "-w", "-l", "pt-BR"};
        Thread t = new Thread(this::loop, "m52-voz");
        t.setDaemon(true);
        t.start();
    }

    void say(String text) { say(text, true); }

    void say(String text, boolean urgent) {
        if (!on || text == null || text.isEmpty()) return;
        long now = System.currentTimeMillis();
        if (text.equals(last) && now - lastAt < 15000 || !urgent && now - lastAt < 9000) return;
        last = text;
        lastAt = now;
        if (urgent) {
            queue.clear();
            Process p = speaking;
            if (p != null) p.destroy();
            earconAsync();
        }
        queue.offer(text);
    }

    /** Short 2.5 kHz PCM earcon (120 ms) on urgent alerts; silently skipped on headless machines. */
    private void earconAsync() {
        if (java.awt.GraphicsEnvironment.isHeadless()) return;
        Thread t = new Thread(() -> {
            try {
                float sr = 16000f;
                int samples = (int) (sr * 0.12f);
                byte[] buf = new byte[samples];
                for (int i = 0; i < samples; i++) {
                    double env = Math.min(1.0, Math.min(i / 160.0, (samples - i) / 320.0));
                    buf[i] = (byte) Math.round(96.0 * env * Math.sin(2.0 * Math.PI * 2500.0 * i / sr));
                }
                AudioFormat fmt = new AudioFormat(sr, 8, 1, true, false);
                SourceDataLine line = AudioSystem.getSourceDataLine(fmt);
                line.open(fmt, buf.length);
                line.start();
                line.write(buf, 0, buf.length);
                line.drain();
                line.close();
            } catch (Throwable ignored) {
                // audio output unavailable: visual alert + TTS already cover it
            }
        }, "m52-earcon");
        t.setDaemon(true);
        t.start();
    }

    void silence() {
        on = false;
        queue.clear();
        Process p = speaking;
        if (p != null) p.destroy();
    }

    private void loop() {
        while (true) {
            try {
                String text = queue.take();
                boolean stdin = command[0].equals("powershell");
                String[] c = java.util.Arrays.copyOf(command, command.length + (stdin ? 0 : 1));
                if (!stdin) c[c.length - 1] = text;
                ProcessBuilder pb = new ProcessBuilder(c)
                        .redirectOutput(ProcessBuilder.Redirect.to(DEV_NULL))
                        .redirectError(ProcessBuilder.Redirect.to(DEV_NULL));
                Process p = pb.start();
                speaking = p;
                if (stdin) p.getOutputStream().write(text.getBytes("UTF-8"));
                p.getOutputStream().close();
                int code = p.waitFor();
                if (code != 0 && code < 128 && command.length > 1 && !stdin) {
                    command = new String[] {command[0]};
                    queue.offerFirst(text);
                }
            } catch (InterruptedException e) {
                return;
            } catch (Exception e) {
                on = false;
            }
        }
    }
}
