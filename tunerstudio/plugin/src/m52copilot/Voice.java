package m52copilot;

import java.util.concurrent.LinkedBlockingDeque;

/** Short local speech. Off until the operator turns it on; urgent lines replace whatever was queued. */
final class Voice {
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
        }
        queue.offer(text);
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
                Process p = new ProcessBuilder(c).redirectErrorStream(true).start();
                speaking = p;
                if (stdin) p.getOutputStream().write(text.getBytes("UTF-8"));
                p.getOutputStream().close();
                int code = p.waitFor();
                if (code != 0 && code < 128 && command.length > 1 && !stdin) {      // this voice is not installed: say it with the default one
                    command = new String[] {command[0]};
                    queue.offerFirst(text);
                }
            } catch (InterruptedException e) {
                return;
            } catch (Exception e) {
                on = false;         // no speech engine on this computer: the screen already shows the same text
            }
        }
    }
}
