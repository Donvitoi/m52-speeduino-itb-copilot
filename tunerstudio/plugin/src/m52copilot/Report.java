package m52copilot;

/** Plain text summary for the clipboard: what was measured, what changed, and what this computer looks like to the plugin. */
final class Report {
    private Report() { }

    static String of(Session.View v, TsEcu ecu) {
        StringBuilder b = new StringBuilder("M52 Co-Pilot ").append(CoPilotPlugin.VERSION).append(" · Java ").append(System.getProperty("java.version")).append(" · ").append(System.getProperty("os.name")).append("\n");
        if (ecu != null) b.append("Projeto ").append(ecu.config).append(" · orientação ").append(ecu.layout).append(" · canais ausentes: ").append(ecu.missing.isEmpty() ? "nenhum" : ecu.missing).append("\n");
        if (v == null) return b.append("Sem sessão.\n").toString();
        b.append(String.format(Tuner.BR, "%s · %s · %s · fp:%s · %.1f registros/s · %.1f min · carga em %s%n", v.kind, v.source, v.caps.token, v.fingerprint, v.rate, v.minutes, v.itb ? "% ITB" : "kPa"));
        if (v.kind != Session.Kind.LOG) {
            b.append("Acerto: ").append(v.live ? "gravando" : v.armed ? "em pausa" : "desligado")
                    .append(v.hold.isEmpty() ? "" : " (" + v.hold + ")")
                    .append(" · faixa: ").append(Tuner.regionLabel(v.regionFocus))
                    .append(" · ").append(v.reason.isEmpty() ? "aprendendo" : v.reason)
                    .append(" · ").append(v.writes).append(" gravações em RAM\n");
            if (v.settings != null) b.append("Ajustes: ").append(v.settings.summary()).append("\n");
            if (v.burnState != Tuner.BurnState.IDLE || !v.burnMessage.isEmpty())
                b.append("Burn: ").append(v.burnState).append(v.burnMessage.isEmpty() ? "" : " — " + v.burnMessage).append("\n");
        }
        if (!v.logPath.isEmpty()) b.append("Log automático: ").append(v.logPath).append("\n");
        b.append("\n");
        for (int p = 0; p < Guide.PHASES.length; p++) {
            b.append(p + 1).append(". ").append(Guide.PHASES[p]).append("\n");
            for (Guide.Goal g : v.goals.get(p)) b.append("   [").append(g.state).append("] ").append(g.title).append(": ").append(g.value).append("\n");
        }
        b.append("\nVE: RPM / carga | início | agora | pede | tempo medido\n");
        int c = v.rpm.length;
        for (int k = 0; k < v.now.length; k++) if (v.now[k] != v.base[k] || v.seconds[k] >= .5 && Math.abs(v.need[k]) > .024)
            b.append(String.format(Tuner.BR, "   %d / %d | %.0f | %.0f | %.0f | %.1f s%n", (int) v.rpm[k % c], (int) v.load[k / c], v.base[k], v.now[k], v.now[k] * (1 + v.need[k]), v.seconds[k]));
        b.append("\nEventos\n");
        for (Tuner.Event e : v.events) b.append(String.format(Tuner.BR, "   %7.1f s  %s%n", e.t, e.text));
        return b.toString();
    }
}
