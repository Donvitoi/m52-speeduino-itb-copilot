"""Translate the estimator's verdicts into one operator workflow. Never tune here."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from .analysis import MIN_VISITS, REGIONS, Cell, Report
from .coach import lam

# The same guidance is used for the result page, the live view and the text export.
GUIDANCE = {
    "Dados inválidos": "Exporte o log original em MLG v2 com todos os canais e confira as unidades.",
    "Tempo repetido / invertido": "Use arquivos originais separados, sem juntar trechos nem alterar a coluna Time.",
    "Sincronia": "Confira Sync status e Sync Loss #. Investigue o sinal antes da VE.",
    "Regime não estacionário": "A ECU indicou um regime diferente de funcionamento estável. Isso não equivale a perder sincronismo.",
    "Abaixo da primeira linha de carga": "Confira FuelLoad e as linhas de baixa carga. A ECU usa o extremo inferior; não invente novas células em desaceleração.",
    "Aguardando histórico da sonda": "O histórico ainda não cobre o atraso da sonda após uma interrupção. Não é uma falha de sonda por si só.",
    "Aquecimento / temperatura": "Confira CLT, IAT e Gwarm. Para VE base use um trecho já aquecido, sem enriquecimento de aquecimento.",
    "Temperatura alta": "Não compense temperatura com VE. Revise o arrefecimento; descartei leituras a partir de 100 °C.",
    "Transiente": "Separe mudanças de pedal, pressão e VANOS dos trechos estáveis. Não corrija a VE base por uma pisada.",
    "Alinhamento da sonda": "Confira o atraso da sonda, a frequência do log e lacunas na coluna Time. Compare patamares mais estáveis.",
    "Estabilização": "A leitura ainda estava na pausa após um corte, transiente ou interrupção do log.",
    "Corte / DFCO": "O corte altera a leitura da sonda. Compare um trecho com injeção ativa e sem proteção acionada.",
    "VE divergente": "Compare VE1 com o MSQ salvo na hora da coleta. Verifique o eixo de carga e desligue outros afinadores na coleta.",
    "Eixo incompatível": "Confira se a gravação e o MSQ usam a mesma carga: MAP em kPa ou ITB em %. Não misture os dois.",
    "Correção EGO saturada": "Confira calibração da wideband, pressão de combustível e vazamento no escape. Não aumente a autoridade do EGO para mascarar o erro.",
    "Erro excessivo: diagnosticar": "Desvio grande: confira escala da sonda, alvo, pressão e injetores antes de atribuir o erro à VE.",
    "Sonda / alvo": "Compare λ e alvo na mesma escala. Verifique a wideband aquecida e a calibração no TunerStudio.",
    "Enriquecimento / X-Tau": "Avalie transientes separadamente. Para a base, use trechos sem correção de aceleração ou filme.",
    "Entre células": "Abra Resolução e degraus. Os dados ajudam a avaliar a malha, mas não isolam um nó de VE.",
    "Reservado / diagnóstico": "A faixa fica fora do ajuste automático. Alta carga requer dinamômetro e monitoramento de detonação.",
    "Tensão ou RAM": "Verifique a alimentação e a RAM livre antes de avaliar o combustível.",
    "Falha TPS ou corte": "Verifique o sinal de TPS e os indicadores de proteção antes de recalibrar.",
    "Detonação indicada": "Interrompa a calibração e investigue a detonação com instrumentação adequada.",
    "Pressão / TPS inválido": "Confira MAP, barômetro e TPS no projeto. Não use a VE para corrigir sensores.",
    "Pulso / alívio": "Confira PW e Duty Cycle. Evite usar desaceleração ou pulso próximo do tempo morto como referência.",
    "Fora da tabela": "Confira os eixos do MSQ e a escala de FuelLoad no projeto.",
    "Fora da faixa de estudo": "A partida e o limitador não são usados para calibrar VE base.",
}


def pct(value, signed=False):
    if value is None:
        return "—"
    return (f"{value:+.1f}%" if signed else f"{value:.1f}%").replace(".", ",")


def location(cell, tune):
    return f"{cell.rpm} RPM / {cell.load} {tune.unit}"


def action_for(cell: Cell):
    if cell.state == "Proposta":
        return f"VE {cell.base} → {cell.new} ({pct(cell.delta, True)}). Compare com o original antes de salvar."
    if cell.state == "Na meta":
        return "Mantenha a VE nesta célula. A amostra atende aos critérios; isso não valida o mapa inteiro."
    if cell.state == "Coletando":
        if cell.visits:
            missing = MIN_VISITS - cell.visits
            return (
                f"Falta {missing} passagem válida."
                if missing == 1
                else f"Faltam {missing} passagens válidas."
            )
        if cell.count:
            return "Sem patamar válido. Confira se há 10 amostras consistentes ao longo de pelo menos 1,2 s, sem interrupção."
        if cell.discard:
            return GUIDANCE.get(cell.discard, cell.reason)
    return cell.reason


def finding(cell: Cell, blocked: bool):
    if blocked:
        return cell.discard or "Somente diagnóstico"
    if cell.state == "Proposta":
        return f"{cell.base} → {cell.new}  ({pct(cell.delta, True)})"
    if cell.state == "Coletando":
        if cell.visits:
            return "Falta 1 passagem" if cell.visits == 2 else "Faltam 2 passagens"
        return "Sem patamar" if cell.count else cell.discard or "Sem amostras"
    return {"Na meta": "Manter VE", "Reservado": "Só observar", "Revisar": "Investigar"}.get(
        cell.state, cell.state
    )


def ranked(report):
    # A cell with valid evidence beats a frequently occupied but rejected site.
    observed = [c for c in report.cells if c.seen or c.count]
    priority = {"Proposta": 0, "Revisar": 1, "Coletando": 2, "Na meta": 3, "Reservado": 4}
    if report.warnings or report.spark_issues or not report.accepted:
        return sorted(observed, key=lambda c: -c.seen)
    return sorted(
        observed,
        key=lambda c: (
            priority.get(c.state, 5),
            not c.count,
            -min(c.visits, 3),
            REGIONS.index(c.zone),
            -abs(c.error or 0),
            -c.count,
            -c.seen,
        ),
    )


def problems(report):
    notes = list(report.warnings)
    if report.spark_issues and not any(w.startswith("Ignição:") for w in notes):
        rpm, load, advance = report.spark_issues[0]
        notes.insert(
            0,
            f"Ignição: {len(report.spark_issues)} ponto(s) acima do teto do projeto. Primeiro: {rpm:g} RPM, carga {load:g}, {advance:g}°. Confira TPS / Ignição.",
        )

    def severity(message):
        if any(x in message for x in ("103", "Registro de detonação", "óleo")):
            return 0
        if any(x in message for x in ("Ignição:", "sob carga", "área reservada")):
            return 1
        return 2

    return sorted(notes, key=severity)


@dataclass(frozen=True)
class Plan:
    title: str
    detail: str
    action: str
    command: str


def make_plan(report: Report):
    if report.demo:
        return Plan(
            "Exemplo simulado • não é o seu mapa",
            "Selecione uma linha para ver como chegamos à proposta. Para começar de verdade, abra seu MSQ.",
            "Abrir meu mapa",
            "map",
        )
    if not report.total:
        notes = problems(report)
        return Plan(
            "Mapa carregado. Falta o log." if not notes else "Mapa para diagnóstico",
            notes[0]
            if notes
            else "Selecione a gravação feita com este MSQ. A análise começa automaticamente.",
            "Analisar logs",
            "logs",
        )
    if not report.finalized:
        return Plan(
            "Leitura em andamento", "Resultados provisórios. Aguarde o fim da leitura.", "", "wait"
        )
    blocked = problems(report)
    if blocked:
        return Plan(
            "Não altere a VE com esta sessão",
            blocked[0] + " Veja os motivos e como resolver.",
            "Ver bloqueios e soluções",
            "why",
        )
    if report.changed:
        first = ranked(report)[0]
        n = len(report.changed)
        return Plan(
            "1 alteração de VE para revisar" if n == 1 else f"{n} alterações de VE para revisar",
            f"{location(first, report.tune)}: {action_for(first)}",
            "Revisar e criar cópia MSQ",
            "copy",
        )
    if not report.accepted:
        reason, count = report.reasons.most_common(1)[0] if report.reasons else ("Dados inválidos", 0)
        return Plan(
            "Nenhuma amostra válida para mudar a VE",
            f"{reason}: {count} de {report.total}. " + GUIDANCE.get(reason, "Confira os descartes."),
            "Ver descartes e soluções",
            "why",
        )
    rows = ranked(report)
    if any(c.state == "Revisar" for c in rows):
        c = next(c for c in rows if c.state == "Revisar")
        return Plan(
            "Sem alteração confiável. Investigue este ponto.",
            location(c, report.tune) + ": " + c.reason,
            "Inspecionar ponto",
            "cell",
        )
    if any(c.state == "Coletando" and c.count for c in rows):
        c = next(c for c in rows if c.state == "Coletando" and c.count)
        return Plan(
            "Ainda faltam passagens independentes",
            f"{location(c, report.tune)}: {c.visits}/3 válidas. {action_for(c)} Junte outros logs do mesmo mapa.",
            "Adicionar logs",
            "add",
        )
    return Plan(
        "Mantenha os pontos verificados",
        f"{report.progress()[0]} pontos na meta. Não há mudança sustentada pelos dados. Confira as regiões não avaliadas.",
        "Ver cobertura",
        "axes",
    )


def explanation(report):
    lines = []
    if report.demo:
        lines.append("EXEMPLO SIMULADO. Não exporta MSQ.")
    for item in problems(report):
        lines.append("• " + item)
        if "VE1" in item or "FuelLoad" in item:
            lines.append(
                "Use o MSQ da data do log e confirme que VE Analyze Live e outras edições não estavam ativos. Não misture Stage A e Stage B."
            )
        elif (
            "Versão ausente" in item
            or "canais" in item
            or "estados de proteção" in item
            or "não finitas" in item
        ):
            lines.append(
                "Prefira o MLG v2 original do projeto M52, não um CSV resumido. Confira a definição INI e os canais na gravação."
            )
        elif "Firmware antigo" in item:
            lines.append(
                "Esta sessão é histórica. Para gerar uma cópia use apenas o MSQ e os registros correspondentes ao M52 2025.01.7."
            )
    if report.episodes:
        lines.append(
            "TRECHOS PARA INVESTIGAR • medianas descritivas, não correções. Os trechos brutos não têm compensação de atraso."
        )
        lines.extend(e.describe(report.tune.unit) for e in report.episodes)
    if report.peak_clt is not None:
        lines.append(f"Temperatura máxima registrada: {report.peak_clt:.1f} °C.")
    lines.append(
        f"\n{report.accepted} de {report.total} leituras passaram pelos filtros. Motivo principal de cada descarte:"
    )
    for reason, count in report.reasons.most_common():
        lines.append(
            f"• {reason} — {count} ({pct(100 * count / max(1, report.total))})\n{GUIDANCE.get(reason, 'Confira os canais no TunerStudio.')}"
        )
    lines.append(
        "\nUma visita exige ≥10 amostras consistentes em ≥1,2 s. Um patamar longo continua sendo uma visita. A proposta exige três visitas. A última verifica a estimativa. Não repita o mesmo arquivo."
    )
    if not problems(report):
        lines.append(
            "Erro com EGO positivo sugere falta relativa de combustível; negativo, excesso. É uma observação, não uma porcentagem para aplicar. Confirme a escala e o atraso da sonda. Não altere pontos sem evidência."
        )
    return "\n\n".join(lines)


def save_plan(report, path, *, guide=None):
    if not report.finalized and not report.demo:
        raise ValueError("Conclua a análise antes de salvar o plano.")
    path = Path(path)
    if path.suffix.lower() != ".txt":
        raise ValueError("Use um nome novo com extensão .txt.")
    plan = make_plan(report)
    lines = [
        "M52 Co-Pilot • Plano de acerto da VE",
        report.tune.path.name + "  /  " + report.tune.version,
        report.source,
        "MSQ SHA256: " + report.tune.sha,
        "",
        plan.title,
        plan.detail,
        "",
        explanation(report),
        "",
        "PONTOS OBSERVADOS • comparação offline, não gravada na ECU",
    ]
    if guide is not None:
        lines[-1:-1] = [guide.summary(report), ""]
    blocked = bool(problems(report))
    for c in ranked(report):
        error = "não avaliado" if blocked else pct(c.error, True)
        lines.append(
            f"{location(c, report.tune)} | {c.zone} | VE {c.base} | {c.count} amostras aceitas | {c.visits} visitas | erro com EGO {error} | {finding(c, blocked)}"
        )
        if not blocked and c.afr is not None:
            lines.append(f"  Mediana {lam(c.afr)} / alvo {lam(c.target)} | EGO {c.ego:.1f}%")
        if not blocked:
            lines.append("  " + action_for(c))
    with path.open("x", encoding="utf-8-sig") as stream:
        stream.write("\n".join(lines) + "\n")
