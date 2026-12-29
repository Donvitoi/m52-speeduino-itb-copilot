package m52copilot;

/** Turns the state of the session into one instruction that can be read at a glance. */
final class Coach {
    static final int CALM = 0, GO = 1, WARN = 2, STOP = 3;
    final int tone, cell;           // cell = table cell the instruction is about, or -1
    final String head, sub;
    final double part;              // how complete that cell is, 0..1

    private Coach(int tone, String head, String sub, int cell, double part) {
        this.tone = tone;
        this.head = head;
        this.sub = sub;
        this.cell = cell;
        this.part = part;
    }

    private static Coach say(int tone, String head, String sub) { return new Coach(tone, head, sub, -1, 0); }

    static String rpm(double r) { return String.format(Tuner.BR, "%,d", Math.round(r)); }

    static String unit(boolean itb) { return itb ? "%" : " kPa"; }

    static String point(Session.View v, int k) {
        return rpm(v.rpm[k % v.rpm.length]) + " RPM · " + Math.round(v.load[k / v.rpm.length]) + unit(v.itb);
    }

    static int nearest(double[] axis, double x) {
        int b = 0;
        for (int i = 1; i < axis.length; i++) if (Math.abs(axis[i] - x) < Math.abs(axis[b] - x)) b = i;
        return b;
    }

    static double part(Session.View v, int k) { return v.settled[k] ? 1 : Math.min(.95, v.seconds[k] * .6 + Math.max(0, 1 - v.sd[k] / Learner.PRIOR) * .4); }

    static Coach of(Session.View v, int phase) {
        Frame f = v.frame;
        if (v.kind == Session.Kind.LOG) {
            if (!v.finished) return new Coach(CALM, "Lendo o log", Math.round(v.played * 100) + "%", -1, v.played);
            return say(GO, v.pending + " células com sugestão", "Azul pede mais combustível, rosa pede menos. Use no acerto ao vivo ou exporte a tabela.");
        }
        Settings s = v.settings != null ? v.settings : new Settings();
        if (!v.connected || f == null) return say(CALM, "Sem dados da ECU", "Conecte pelo TunerStudio. Sem o carro por perto, toque em Treinar ou Abrir log.");
        if (f.clt >= s.criticalTemp) return say(STOP, "Temperatura crítica: " + Math.round(f.clt) + " °C", "Ar quente funciona e sem vapor: aqueça cabine no máx. a 1.500 RPM. Com vapor ou ≥" + s.criticalTemp + " °C, pare e desligue.");
        if (!f.running()) return say(CALM, "Motor parado", "Hora de conferir sensores e aplicar ajustes. Dê partida para eu começar a medir.");
        if (v.thermalPaused || f.clt >= s.pauseTemp) return say(STOP, "PAUSADO: Água a " + Math.round(f.clt) + " °C", "Aprendizado e gravação congelados até baixar de " + s.releaseTemp() + " °C (pausa em " + s.pauseTemp + " °C).");
        if (!v.hold.isEmpty()) {
            if (v.hold.startsWith("Conferindo a tabela: varie")) return say(CALM, "Conferindo tabela (" + v.proveHave + "/" + v.proveNeed + ")", "A VE bate. Dê leves aceleradas ou saia andando para confirmar a orientação.");
            if (v.hold.startsWith("Sonda presa")) {
                String rail = String.format(Tuner.BR, "%.2f", v.caps.railLambda());
                String hint = v.caps.canWideband ? "Confira a sonda CAN ou falta real de combustível." : "Confira a calibração ODG (0,2–4,8 V = 8,6–17,3 AFR) ou falta real de combustível.";
                return say(STOP, "DESARMADO: Sonda > " + rail + " λ", hint);
            }
            if (v.hold.startsWith("Sonda parada")) return say(STOP, "DESARMADO: Sonda parada", "A leitura não varia com o motor mexendo. Confira sensor, chicote e alimentação.");
            if (v.hold.startsWith("Falha de sensor")) return say(STOP, "DESARMADO: " + v.hold, "Confira sensores TPS/BARO/WBO no TunerStudio antes de religar.");
            if (!v.verified) return say(WARN, v.hold, "Só gravo quando a VE que a ECU usa bate com a do TunerStudio.");
            return say(WARN, "PAUSADO: " + v.hold, "Volto sozinho quando normalizar.");
        }
        if (!v.proven && v.verified) return say(CALM, "Conferindo tabela (" + v.proveHave + "/" + v.proveNeed + ")", "A VE bate. Dê leves aceleradas ou saia andando para confirmar a orientação.");
        if (!v.verified) return say(WARN, "Conferindo a tabela", "Só gravo quando a VE que a ECU usa bate com a do TunerStudio.");
        if (f.clt < s.minClt) return say(CALM, "Aquecendo: " + Math.round(f.clt) + " °C", "Começo a medir a VE a " + s.minClt + " °C. Dirija leve.");
        if (!v.armed && (phase == 0 || phase == 3) && v.kind == Session.Kind.LIVE) {
            String pref = v.regionFocus >= 0 ? "Faixa: " + Guide.REGIONS[v.regionFocus] + ". " : "";
            return say(GO, "Pronto para acertar", pref + "Toque em Ligar acerto. Por enquanto eu só meço: nada muda na ECU.");
        }
        if (phase == 1 && !v.itb) for (int i = 0; i < 5; i++) {
            SwitchFinder.Result r = v.knee[i];
            if (r.solid() || i == 0 || i == 4) continue;
            return new Coach(GO, "Perto de " + rpm(r.rpm) + " RPM", String.format(Tuner.BR, "Passe devagar por %s, ida e volta. Agora: %.1f%%.", Guide.sweep(r, i), v.pedal.linear(f.tps)), -1, Math.min(1, Math.min(r.below, 3) / 6.0 + Math.min(r.above, 3) / 6.0));
        }
        if (phase == 2) {
            if (v.itb) return say(GO, "Stage B (ITB) ativo", "Carga híbrida já está ligada. Volte para VE ao vivo para refinar o mapa.");
            if (!v.caps.linearTps()) return say(WARN, "Montar ITB bloqueado (" + v.caps.token + ")", "Exige FW v3.1 (M52v3.1-LTPS-AVR). Use a etapa VE ao vivo em Stage A (kPa).");
            return say(CALM, "Montar Stage B (ITB)", "Desligue o motor (só chave ligada) e toque em Montar Stage B ao lado.");
        }
        if (phase == 4) {
            if (v.goals != null && v.goals.size() > 4 && !v.goals.get(4).isEmpty()) {
                Guide.Goal ego = v.goals.get(4).get(0);
                if (!ego.action.isEmpty()) return say(CALM, "Malha fechada (EGO PID)", "Desligue o motor (KOEO) para aplicar EGO PID ao lado, ou volte para VE ao vivo.");
            }
            return say(GO, "Validar malha fechada", "Rode em cruzeiro constante e confirme a correção EGO entre 95% e 105%.");
        }
        if (phase == 5 && v.stabs < 4) return new Coach(GO, "Quatro pisadas rápidas", "Em 2ª ou 3ª, perto de 2.000 RPM, com espaço livre: abra de 5 para 25% num golpe e segure um segundo.", -1, v.stabs / 4.0);
        if (phase == 5) for (Guide.Goal g : v.goals.get(5)) if (g.title.equals("Pisadas rápidas"))
            return g.action.isEmpty() ? say(GO, "Aceleração medida", g.state == Guide.State.OK ? "A mistura acompanha o pedal. Nada a corrigir aqui." : "Veja Pisadas rápidas ao lado.") : say(WARN, "Um passo pronto para aplicar", "Pare, desligue o motor e toque em " + g.action + ".");
        if (v.regionFocus == 3 && !v.track) {
            return say(WARN, "Carga alta (só proteção na rua)", "Na rua não peço pé no fundo; se ocorrer, só acrescento combustível. Em pista/dino, ligue o Modo pista.");
        }
        int c = v.rpm.length, here = nearest(v.load, f.load) * c + nearest(v.rpm, f.rpm);
        boolean hereInFocus = v.regionFocus < 0 || v.region[here] == v.regionFocus;
        if (v.learning && hereInFocus && !v.settled[here]) return new Coach(GO, "Segure assim", point(v, here) + String.format(Tuner.BR, " · λ %.2f para %.2f", f.afr / v.stoich, f.target / v.stoich), here, part(v, here));
        if (v.next < 0 && v.limit > 0) return say(WARN, v.limit + " células pedem mais de 8%", "Quando puder parar, confira o mapa e toque em Gravar na ECU (Burn). Eu continuo dali.");
        if (v.next < 0 && v.regionFocus >= 0) return say(GO, Guide.REGIONS[v.regionFocus] + " concluída", "Esta faixa ficou pronta. Escolha outra faixa acima ou volte para Todas (Auto).");
        if (v.next < 0) return say(GO, "Dirija normalmente", "O que estava ao alcance ficou pronto. Varie giro e carga para eu achar o que falta.");
        double r = v.rpm[v.next % c], l = v.load[v.next / c], dr = r - f.rpm, dl = l - f.load;
        if (r < 1000 && l < 48) return new Coach(CALM, "Marcha lenta", f.tps < 1.5 ? "Deixe estabilizar sem tocar no pedal." + (v.reason.isEmpty() ? "" : " " + v.reason + ".") : "Quando parar, solte o pedal e deixe em lenta.", v.next, part(v, v.next));
        boolean okR = Math.abs(dr) <= Math.max(90, r * .06), okL = Math.abs(dl) <= 2.5;
        String way = okR && okL ? "Está no ponto: segure firme" : (v.settled[here] ? "Aqui está pronto. " : "") + (okR ? "Giro certo" : dr > 0 ? "Suba o giro" : "Baixe o giro") + (okL ? ", carga certa" : dl > 0 ? ", um pouco mais de pedal" : ", um pouco menos de pedal");
        return new Coach(CALM, point(v, v.next), way + "." + (v.reason.isEmpty() ? "" : " Agora: " + v.reason.toLowerCase(Tuner.BR) + "."), v.next, part(v, v.next));
    }
}
