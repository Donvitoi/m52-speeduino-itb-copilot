# Archive — Conteúdo Legado e Aposentado

Esta pasta concentra ferramentas, guias, sessões e protótipos que foram **substituídos** pela arquitetura atual (**M52 Co-Pilot** como plugin nativo do TunerStudio em [`tunerstudio/M52-CoPilot.jar`](../tunerstudio/M52-CoPilot.jar)).

Nada aqui deve ser usado para operar ou gravar a ECU no carro.

| Pasta | O que continha | Por que foi arquivado | O que substituiu |
| :--- | :--- | :--- | :--- |
| [`legacy_web_copilot/`](legacy_web_copilot/) | App web local em Python/FastAPI (`copilot/`, versões v3–v6.2) | A auditoria de 22/12/2026 mostrou escrita na linha errada da VE, deslocamento de eixo e Undo sobrescrito. Mantido apenas como espelho ABI de `Page 15` (`M52Page15Config`) para os Hard Gates 2 e 3, com porta serial bloqueada (`sim://`/`fake://`). | [`tunerstudio/M52-CoPilot.jar`](../tunerstudio/M52-CoPilot.jar) |
| [`colab/`](colab/) | Ponte experimental Mac ↔ Colab GPU via Tailscale (`colab/`, `.env.colab.example`) | Experimento de Fase 0 não utilizado no fluxo de acerto real no carro. | Execução 100% local dentro do TunerStudio |
| [`docs/`](docs/) | `GUIA_INSTALACAO_E_ACERTO_M52.md` e `GUIA_VEAL_AUTOTUNE_E_COPILOTO.md` | Guias anteriores ao plugin M52 Co-Pilot e à revisão de 22/12/2026 (incluíam fluxo do painel web e opção antiga de Ignição em ITB). | [`docs/CO_PILOT.md`](../docs/CO_PILOT.md) e [`docs/GUIA_SIMPLES_FLASH_E_ACERTO.md`](../docs/GUIA_SIMPLES_FLASH_E_ACERTO.md) |
| [`specs/`](specs/) | `c1_copilot_backend_ai_missions.md` e `c2_cockpit_hmi_60fps_audio.md` | Especificações do painel web aposentado (v6.2). As specs ativas do firmware (`w02..w12`, `xtau_dfco_hook`, `c3`, `c4`) continuam em [`docs/specs/`](../docs/specs/). | [`tunerstudio/plugin/`](../tunerstudio/plugin/) |
| [`handoffs/`](handoffs/) | `ANTIGRAVITY_HANDOFF.md` e `AGENT_CONTINUATION_HANDOFF.md` | Notas internas de continuidade de sessões de desenvolvimento. | [`README.md`](../README.md) e [`CHANGELOG.md`](../CHANGELOG.md) |
| [`sessions/`](sessions/) | Logs de depuração `uvicorn` de 14/12/2026 | Sessões de teste do antigo servidor web local. | Logs `.mlg` nativos do TunerStudio |

> **Nota sobre o VE Studio:** o antigo app desktop `ve_studio` foi removido no commit `f57b1d3` porque rejeitava 100% dos logs `.mlg` reais. Caso precise consultar o código histórico, ele permanece preservado nas tags Git [`v3.2.0-m52-202501.7`](../CHANGELOG.md) e `ve-studio-2026.12.21`.
