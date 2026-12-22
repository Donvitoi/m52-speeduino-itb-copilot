"""Operator-reviewed receipts. Kept in memory only, isolated from all ECU control."""

from dataclasses import dataclass, field

from .coach import ZONES, build_stages, switch_result

# Zero-based destination, not source. Anything not explicitly allowed must match.
TRANSITIONS = {
    1: set(),
    2: {
        "fuelLoadBins",
        "loadBinsAFR",
        "afrTable",
        "lambdaTable",
        "veTable",
        "m52ItbLoadEnable",
        "m52NlTpsEnable",
        "nlTpsRawBins",
        "nlTpsOutVals",
        "itbSwitchTps",
        "itbRpmBins",
        "itbSwitchLoad",
        "itbBlendBand",
        "itbBaroSwitchPct",
    },
    3: {"veTable"},
    4: {
        "egoAlgorithm",
        "egoLimit",
        "egoCount",
        "egoRPM",
        "egoTPSMax",
        "ego_min_lambda",
        "ego_max_lambda",
        "ego_min_afr",
        "ego_max_afr",
        "egoKP",
        "egoKI",
        "egoKD",
    },
    5: {
        "taeRates",
        "m52XTauEnable",
        "dfcoEnabled",
        "dfcoMinCLT",
        "m52ItbIgnVvtEnable",
        "mapBins1",
        "advTable1",
        "loadBinsVVT",
        "vvtTable",
        "rpmBinsVVT",
    },
}

CONFIRM = (
    "Revisei as proteções, a calibração da sonda e o funcionamento em bancada.",
    "Revisei as cinco medições em dinamômetro e salvei o mapa base. 7.000 RPM é só âncora.",
    "Salvei a base e revisei a conversão da carga, a grade e os valores das tabelas offline.",
    "Revisei a cobertura, os degraus e as áreas sem evidência. Validei a alta carga em dinamômetro.",
    "Revisei a resposta da sonda, o atraso e a estabilidade da lenta e do PID.",
    "Confirmei em bancada e dinamômetro a retomada, torque, detonação, atuação do VANOS e RAM livre ≥ 250 B. Arquivei o MSQ.",
)


def stop_reason(r):
    if r.guide.invalid:
        return r.guide.invalid
    if r.warnings:
        return r.warnings[0]
    if r.spark_issues:
        return "Confira o avanço em alta carga."
    if r.guide.bad_tip:
        return "Excursão de λ no transiente. Investigue antes de continuar."
    if r.guide.vanos:
        return "Comando do VANOS fora da janela do projeto. Confira o log."
    return ""


@dataclass
class Journey:
    demo: bool = False
    receipts: list = field(default_factory=list)
    readings: tuple = ()
    conversion: tuple = ()

    @property
    def active(self):
        return len(self.receipts)

    def stages(self, r):
        return build_stages(r, self.readings)

    def incompatible(self, r):
        if self.demo != r.demo:
            return "Treino e dados reais são separados."
        if self.active == 6:
            return "Roteiro encerrado. Reinicie para validar outro mapa."
        if not self.receipts:
            return ""
        last = self.receipts[-1][0]
        before = dict(last.calibration)
        after = dict(r.tune.calibration)
        diff = {k for k in before.keys() | after.keys() if before.get(k) != after.get(k)} - TRANSITIONS[
            self.active
        ]
        if diff or r.tune.version != last.version:
            return (
                "Mudou fora desta fase: "
                + (", ".join(sorted(diff)[:3]) or "versão")
                + ". Reabra a cópia correta ou reinicie o roteiro."
            )
        return ""

    def offline(self, r):
        return (
            self.active == 5
            and not self.conversion
            and dict(r.tune.calibration).get("m52ItbIgnVvtEnable", "").strip('"') == "Disabled"
        )

    def block(self, r):
        if reason := stop_reason(r) or self.incompatible(r):
            return reason
        i = self.active
        if r.waiting_for_log or r.at_tail or (r.total and not r.finalized):
            return "Encerre a leitura. Revise o resultado parado."
        if i == 2 and r.total:
            return "Abra a cópia offline do MSQ sem log para comparar os eixos."
        if i == 5 and not self.conversion:
            if not self.offline(r):
                return "Antes: abra a cópia offline reescalonada com ITB de ignição/VANOS desligado."
            checks = {g.title: g.ok for g in self.stages(r)[5].goals}
            if r.total or not all(
                checks[k]
                for k in (
                    "Conversão da ignição",
                    "Conversão do VANOS",
                    "Estratégia de transientes",
                    "Configuração DFCO",
                )
            ):
                return "Abra sem log a cópia offline com a ignição e o VANOS já reescalonados. Confira a interpolação e os dois eixos."
            return ""
        if i == 5:
            prepared = dict(self.conversion)
            after = dict(r.tune.calibration)
            if any(
                prepared.get(k) != after.get(k)
                for k in prepared.keys() | after.keys()
                if k != "m52ItbIgnVvtEnable"
            ):
                return "A cópia difere da conversão revisada. Compare os parâmetros antes de continuar."
        if self.stages(r)[i].next:
            return "Faltam verificações nesta fase."
        if i != 2 and not (r.total and r.finalized):
            return "Encerre a gravação e a leitura. Revise o resultado parado."
        if i != 2 and not self.demo and not r.matched_logs:
            return "Para confirmar, use MLG com MSQ incorporado e idêntico. Arquivos de texto são apenas para estudo."
        return ""

    def summary(self, r):
        lines = [f"ROTEIRO • {self.active}/6 confirmações manuais desta janela. Não autoriza gravação."]
        for n, (t, stage, source) in enumerate(self.receipts, 1):
            lines.append(
                f"{n}. {stage.title}  |  {t.path.name}  |  {source or 'MSQ offline'}  |  {t.sha}"
            )
        if self.readings:
            lines.append(
                "TPS linear medido (800 / 1500 / 2500 / 4000 / 5500 RPM): "
                + " / ".join(f"{v:.1f}%" for v in self.readings)
                + ". 7000 RPM não medido."
            )
        if self.active < 6:
            step = self.stages(r)[self.active]
            lines.extend(
                ["", f"Agora: {step.title}  |  {self.block(r) or 'Pronto para revisão manual'}"]
            )
            lines.extend(
                f"[{'OK' if g.ok else '—'}] {g.title} • {g.evidence} • {g.where}" for g in step.goals
            )
        if r.tune.itb:
            lines.extend(
                ["", "VE em malha aberta • cobertura observada (não significa ajuste de toda a tabela)"]
            )
            lines.extend(
                f"{g.title} • {g.evidence}" for g in self.stages(r)[3].goals if g.title in ZONES
            )
        return "\n".join(lines)

    def confirm(self, r, *, reviewed=False):
        if not reviewed or self.block(r):
            return False
        if self.offline(r):
            self.conversion = r.tune.calibration
            return True
        if self.active == 1:
            self.readings = tuple(switch_result(v) for v in r.guide.crossings[:5])
        self.receipts.append((r.tune, self.stages(r)[self.active], r.source))
        return True
