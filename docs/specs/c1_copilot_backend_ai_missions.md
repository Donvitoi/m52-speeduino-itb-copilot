# Spec — `c1_copilot_backend_ai_missions` (Onda Consolidada C1: W13 + W14 + W15 + W16a, branch `feat/m52-20wave-safety-hardening`)

**Autor:** `game-designer` · **PRODUCTION_CODE_CHANGE: YES**
- **Modificados:** `copilot/m52_copilot_engine.py`, `copilot/m52_multitable_optimizer.py`, `copilot/web_app.py`.
- **Novos:** `copilot/m52_calibration_missions.py`, `copilot/m52_ai_tuner_brain.py`.
- **Firmware / `.ini` / `speeduino_protocol.py` / `serial_tcp_proxy.py` / `copilot/static/index.html`:** **NENHUMA alteração** nesta onda (UI/HUD fica para Onda C2).
- **Base:** HEAD `8313f9d` (Onda 12).
- **Invariantes de campanha:** `auto_burn = False` sempre; Burn EEPROM somente com confirmação booleana estrita, amostra fresca (`<= 2 s`) e `freeRAM >= 250 B`; nunca abrir porta serial física sem pedido explícito do usuário; catalisador protegido (`Fuel Only`, `6650/6800 RPM`, histerese `120 RPM`); VE `±8%` sobre `base_ve_table`; Ignição `[-4°, +1°]`, `[6°..42°]`, teto `<= 28°` em carga `>= 85%`; Page 15 bloqueada (HTTP `409`) fora de `2025.01.7` ou se apagada (`0x00`/`0xFF`); Zero Trust (zero segredos no repo/disco).

---

## 1. Contexto & Auditoria do Backend Atual

A Onda C1 consolida o endurecimento completo do backend Co-Pilot v6 (Pilares 1–3, ex-W13/W14/W15) com o novo sistema de **Calibração Gamificada em 7 Setores + Debug Ativo de Causa Raiz** e o **AI Master Tuner Brain** (Pilar 4, ex-W16a).

### 1.1 Achados — Pilar 1 (`copilot/m52_copilot_engine.py`)

| ID | Local | Sev. | Achado |
|---|---|---|---|
| **C1-E1** | `process_sample` L363, `snapshot_state` L755 | **Crítica (fail-open)** | `0 < s.free_ram_bytes < min_free_ram_bytes` **ignora `free_ram_bytes == 0`** (SRAM esgotada ou canal corrompido) e valores negativos/não-finitos — `low_ram` fica `False` no pior cenário. |
| **C1-E2** | `process_sample` L359, `snapshot_state` L753 | **Alta (térmica)** | Comparação estrita `s.clt > 100.0` perde o patamar exato `100.0 °C` e **não possui escalonamento crítico `>= 103.0 °C`** (no carro real, `2026-12-14_21.32.12.mlg` ficou 77,6% `>= 100 °C` com pico de `108 °C` e `fanEnable="Off"`). |
| **C1-E3** | `edit_ve_cell` L726 + `undo_ve` L296–304 | **Crítica (bypass `±8%`)** | `edit_ve_cell` reancora `base_ve_table[li][ri] = clamped`, mas `ve_snapshots` salva apenas `current_ve_table` (sem `base_ve_table`). Ao executar `edit_ve_cell(0,0,150)` seguido de `undo_ve()`, `current_ve_table[0][0]` volta a `50` enquanto `base_ve_table[0][0]` permanece `150` ⇒ no próximo Auto-Apply a trava `±8%` calcula `[138..162]` e **salta +176% de combustível**. |
| **C1-E4** | `process_sample` L344–483, `find_bracket` L186 | **Alta (`NaN`/`Inf`)** | Zero validação de finitude em `TelemetrySample`. `ev.afr_target = NaN` burla `ev.afr_target <= 10.0` (retorna `False`), envenena `phase_afr_errs` com `NaN` (travando convergência permanentemente) e `load = NaN` mapeia para `(15, 15)`. `s.t_sec < prev_t` (regressão temporal) deixa `(s.t_sec - self.last_cutoff_t) < 0.65` preso em `True` e silencia `VoiceCoach.speak()`. |
| **C1-E5** | `snapshot_state` L758–764 vs `process_sample` L384–391 | **Alta (divergência)** | `snapshot_state()["alerts"]["lean_danger"]` usa `s` desalinhado sem `clt >= 60.0` nem `has_sync`, divergindo do alarme alinhado por transport delay de `process_sample()`. Falta supressão explícita para `!has_sync`, `map_dot < -80 kPa/s`, `rpm_dot < -400/s && tps < 5%` e histerese de corte de giro (`soft_limit_rpm - rev_hysteresis_rpm = 6530 RPM`). |
| **C1-E6** | `VoiceCoach._last_spoken` L204; `push_snapshot` L292 | **Média (memória/baseline)** | `_last_spoken` é `dict` ilimitado; `ve_snapshots.pop(0)` descarta o `"ECU Baseline"` original após 25 snapshots em vez de preservar índice `0`. |
| **C1-E7** | `process_sample` L361; P7 da Onda 11 | **Média** | Sem detecção de subtensão severa em lenta (`< 11.5 V` @ `RPM >= 450`), sobretensão (`> 15.2 V`), nem aviso não-bloqueante quando `reset_prevent_active == False` (risco DTR ao conectar com motor girando, P7 Onda 11). |

### 1.2 Achados — Pilar 2 (`copilot/m52_multitable_optimizer.py`)

| ID | Local | Sev. | Achado |
|---|---|---|---|
| **C1-M1** | `_clamp_float` L46, `_clamp_int` L42, `_lin_slope_x_vs_y` L274 | **Crítica (`NaN`→teto)** | Em Python, `max(lo, min(hi, float('nan')))` devolve **`hi`**! Um `NaN` silenciosamente crava avanço máximo (`42°`) ou duty máximo (`100%`). `_clamp_int` lança `ValueError`/`OverflowError` em `NaN`/`Inf`. `_lin_slope_x_vs_y` não filtra pontos não-finitos. |
| **C1-M2** | `_propose_ign` L760–768 | **Alta (viola `[-4°,+1°]`)** | Knock simultâneo em uma célula e nos 4 vizinhos subtrai `-2 - 1 - 1 - 1 - 1 = -6°` numa única proposta, violando o passo `[-4°, +1°]`. |
| **C1-M3** | `_propose_ign` L782–787 | **Crítica (teto WOT `28°`)** | `if prop[li][ri] > 28 and cur[li][ri] <= 28:` **não reduz** células carregadas acima de `28°` em carga `>= 85%` (p.ex. `cur[15][ri] = 32°` na borda `li=15`, fora do laço `range(1,15)`). Nem valores `< 6°` ou `> 42°` são clampados em células intocadas. |
| **C1-M4** | `M52Page15Config.is_erased_or_uninitialized` L146–155 | **Alta (FP/FN)** | (a) **Falso positivo:** config válida com todas as 8 flags ligadas (`0xFF`) e `rev_soft_fine_rpm == 90` (máximo legal `9 × 10`) é classificada como EEPROM apagada (`>= 90`); (b) **Falso negativo:** curvas todas `0x00` ou `0xFF` (`25500 RPM`) com `m52_adv_flags != 0x00/0xFF` passam como válidas. |
| **C1-M5** | `clear_observations` L881–911, `edit_ign_cell` L912, `edit_vvt_cell` L922 | **Média (runaway/override)** | `clear_observations` ignora silenciosamente `"all"` e IDs inválidos; `edit_ign_cell`/`edit_vvt_cell` não zeram hits acumulados da célula editada (Auto-Apply imediato sobrescreve edição manual); `undo()` não limpa observações; `snapshots.pop(0)` descarta baseline; `observe_sample` conta VVT em KOEO (`rpm == 0`); `_propose_ego_delay` aceita `t1 - t0 < 0` como cruzamento; `_pending_trans` não expira entradas zumbis se `t_sec` regredir. |

### 1.3 Achados — Pilar 3 (`copilot/web_app.py`)

| ID | Local | Sev. | Achado |
|---|---|---|---|
| **C1-W1** | `BurnRequest` L59, `MultiBurnRequest` L71 | **Crítica (coerção Burn)** | `confirm: bool = False` no Pydantic v2 coage `{"confirm": 1}`, `{"confirm": "true"}`, `{"confirm": "yes"}`, `{"confirm": "on"}` para `True`, burlando a confirmação booleana estrita! |
| **C1-W2** | `burn_manual` L611, `burn_tables_manual` L317, `_run_live_auto_apply_tick` L796 | **Alta (`NaN`/`Inf` freeRAM)** | `float('nan') < 250` e `float('inf') < 250` são ambos **`False`**, deixando passar `NaN`/`Inf` no gate web (Auto-Apply escreve com `NaN`; Burn explode em `500 OverflowError` em vez de `409`). |
| **C1-W3** | `disconnect` L357, `get_status` L146, `_poll_loop` L490, `set_live_auto_apply` L768 | **Alta (concorrência)** | `api_disconnect()` chama `disconnect()` **sem `_op_lock`**, fechando a serial no meio de `apply_*`/`burn_*`; `_poll_loop` sem `_session_id` pode injetar amostra velha após `disconnect`/`connect`; `get_status()` lê `dirty_pages`/`recent_changes`/`live_auto_tables` fora de `_state_lock`; `set_live_auto_apply` muta estado sem lock e aceita `interval_sec = NaN`. |
| **C1-W4** | `undo_all_tables` L259–299 | **Crítica (split-brain)** | Escreve até 4 páginas (`2, 3, 7, 15`) incrementando `ram_write_count` a cada página; se Page 7 falhar após Page 2/3, a ECU fica meio restaurada enquanto o Co-Pilot mantém estado novo + `ram_write_count` incrementado — sem rollback atômico. |
| **C1-W5** | `apply_table_ram` L207, `edit_cell_ram` L733, `burn_tables_manual` L326, `_run_live_auto_apply_tick` L853 | **Alta (Page 15 / 409)** | Checam apenas o boolean em cache `page15_writable`, sem revalidar `"2025.01.7" in ecu_signature` nem `not page15_cfg.is_erased_or_uninitialized()` nem `och_m52_ok`; `BurnRefused` vindo de `write_m52_page15_ram` vira HTTP `500` em vez de `409`. |
| **C1-W6** | `edit_cell_ram` L651/680/708, `analyze_csv_bytes` L873 | **Média** | `float(req.value)` aceita `NaN`/`Inf`/`bool` em edições de célula; CSV upload sem limite de tamanho (DoS local) e nome `"."`/`".."` não sanitizado. |

---

## 2. Pilar 1 — Safety Alerts & Engine (`copilot/m52_copilot_engine.py`)

### 2.1 Configurações (`EngineConfig`)
Adicionar / garantir defaults (compatíveis com todos os testes existentes):
- `max_clt_alert_c: float = 100.0` (alerta `overheat` em `clt >= 100.0`).
- `critical_clt_alert_c: float = 103.0` (alerta crítico `overheat_critical` em `clt >= 103.0`; pausa Auto-Apply RAM).
- `min_battery_v: float = 12.2` (com `rpm > 1000.0`); `critical_idle_battery_v: float = 11.5` (com `rpm >= 450.0`); `max_battery_v: float = 15.2`.
- `min_free_ram_bytes: int = 250` (piso inviolável: qualquer validação usa `max(250, int(self.cfg.min_free_ram_bytes))`).
- `lean_alert_load_min: float = 65.0`, `lean_alert_delta_afr: float = 1.1`, `lean_alert_max_afr: float = 19.5` (cobre mistura extremamente pobre sob carga até o rail open-air `>= 19.5`, continuando suprimida durante DFCO/cutoff/rev-cut).
- `cutoff_holdoff_sec: float = 0.65`.

### 2.2 Validação de Finitude e Monotonicidade (`process_sample`)
1. Criar helper `_sample_is_finite(s: TelemetrySample) -> bool` verificando `math.isfinite()` em todos os campos numéricos (`t_sec`, `rpm`, `map_kpa`, `baro_kpa`, `tps`, `afr`, `afr_target`, `clt`, `iat`, `load`, `ve_current`, `pw_ms`, `ego_corr`, `accel_enrich`, `vvt_duty`, `battery_v`, `tps_dot`, `map_dot`, `rpm_dot`, `advance_deg`, `ign_load`, `knock_retard`, `m52_itb_load`, `m52_charge_temp`, `m52_xtau_corr_pct`) e rejeitando `isinstance(s.free_ram_bytes, bool)` ou `not math.isfinite(s.free_ram_bytes)`.
2. Se `_sample_is_finite(s)` for `False`: incrementar `self.dropped_invalid_samples += 1`, definir `self.last_gate_ok = False`, `self.last_gate_reason = "Amostra inválida (NaN/Inf)"` e **retornar sem tocar** em `history`, `prev_sample`, acumuladores VE, `multitable` ou `missions`.
3. Se `prev_t is not None and s.t_sec < prev_t`: tratar regressão temporal sem travar holdoff nem calar voz (`dt_step = 0.0`, resetar `self.last_cutoff_t = -10.0` se `s.t_sec < self.last_cutoff_t`, não sobrescrever derivadas).
4. Em `VoiceCoach.speak()`: se `now_sec < last` (reset de relógio), permitir disparo tratando `(now_sec - last) < 0` como expirado; limitar `self._last_spoken` a **no máximo 256 chaves** (removendo a mais antiga se exceder).
5. Em `interp1d()` e `find_bracket()`: se `not math.isfinite(val)` ou `bins` vazio, levantar `ValueError` (ou no `find_bracket` proteger `span <= 0` contra div/0).

### 2.3 Alertas Prioritários e Supressão Exata de Mistura Pobre
1. **CLT duas camadas (`C1-E2`)**:
   - `overheat = (s.clt >= self.cfg.max_clt_alert_c)` → `voice.speak("overheat", ..., cooldown=15.0, priority=True)`.
   - `overheat_critical = (s.clt >= self.cfg.critical_clt_alert_c)` → `voice.speak("overheat_critical", f"CRITICO! Agua em {s.clt:.0f} graus! Pare ou alivie imediatamente e cheque ventoinha.", s.t_sec, 8.0, priority=True)`.
2. **Tensão (`C1-E7`)**:
   - `low_batt = (s.battery_v < self.cfg.min_battery_v and s.rpm > 1000.0) or (s.battery_v < self.cfg.critical_idle_battery_v and s.rpm >= 450.0)` → `voice.speak("lowbatt", ..., cooldown=20.0, priority=True)`.
   - `high_batt = (s.battery_v > self.cfg.max_battery_v)` → `voice.speak("highbatt", ..., cooldown=20.0, priority=True)`.
3. **`freeRAM` fail-closed (`C1-E1`)**:
   - `min_ram = max(250, int(self.cfg.min_free_ram_bytes))`
   - `low_ram = (int(s.free_ram_bytes) < min_ram)` — **SEM `0 <`!** `0 B` e negativos disparam `low_ram` imediatamente (`voice.speak("low_ram", ..., cooldown=30.0, priority=True)`).
4. **Reset Prevent (P7 Onda 11)**:
   - `reset_prevent_warning = (not bool(s.reset_prevent_active))` (exposto em `alerts["reset_prevent_warning"]`; não dispara áudio em loop, apenas aviso de painel/Setor 0).
5. **Supressão Exata DFCO / Cutoff / Decel / Rev-Cut (`C1-E5`)**:
   - Em `_is_cutoff_or_lift(s)`:
     ```python
     in_rev_hyst = self._rev_cut_latched and (s.rpm >= (self.cfg.soft_limit_rpm - self.cfg.rev_hysteresis_rpm))
     return (
         bool(s.dfco_active)
         or (not bool(s.has_sync))
         or (s.pw_ms <= 0.15)
         or (s.tps < 2.0 and s.rpm > 1300.0)
         or (s.tps_dot < -25.0)
         or (s.map_dot < -80.0)
         or (s.rpm_dot < -400.0 and s.tps < 5.0)
         or bool(s.soft_limit_active)
         or bool(s.hard_limit_active)
         or (s.rpm >= self.cfg.soft_limit_rpm)
         or in_rev_hyst
     )
     ```
   - Latch de histerese de corte de giro: `if s.soft_limit_active or s.hard_limit_active or s.rpm >= self.cfg.soft_limit_rpm: self._rev_cut_latched = True`; solta apenas quando `s.rpm < (self.cfg.soft_limit_rpm - self.cfg.rev_hysteresis_rpm)` (`< 6530 RPM`).
   - Holdoff anti-regressivo: `holdoff_active = (0.0 <= (s.t_sec - self.last_cutoff_t) < self.cfg.cutoff_holdoff_sec)`.
   - Condição única de `lean_danger` (armazenada em `self._last_lean_danger: bool` e espelhada em `snapshot_state()["alerts"]["lean_danger"]`):
     ```python
     lean_danger = (
         (not in_cutoff_holdoff)
         and bool(s.has_sync)
         and (ev.rpm >= 450.0)
         and (ev.load > self.cfg.lean_alert_load_min)
         and (ev.tps >= 15.0)
         and (s.afr > (ev.afr_target + self.cfg.lean_alert_delta_afr))
         and (s.afr < self.cfg.lean_alert_max_afr)
         and (s.clt >= 60.0)
     )
     ```
   - Quando `ev is None`, `self._last_lean_danger = False`.

### 2.4 Trava VE `±8%` Sem Efeito Elástico & Snapshots (`C1-E3`, `C1-E6`)
1. `load_ve_table()`: validar `16×16`, rejeitar `NaN`/`Inf`/`bool`, clampar cada célula para `[1..255]`, inicializar `ve_snapshots = [{"ts": ..., "label": "ECU Baseline", "table": copy(base), "base_table": copy(base)}]`.
2. `push_snapshot()`: salvar `"table": copy(current_ve_table)` **e** `"base_table": copy(base_ve_table)`. Ao atingir `> 25` entradas, fazer `self.ve_snapshots.pop(1)` preservando `"ECU Baseline"` em `self.ve_snapshots[0]`!
3. `undo_ve()`: restaurar `self.current_ve_table` **e** `self.base_ve_table` (se `"base_table"` presente no snapshot) e zerar `weight_sum`/`ratio_wsum`/`sample_cnt` nas células cujo `base_ve_table` mudou. Elimina `C1-E3` sem alterar semântica de `undo_ve()`.
4. `edit_ve_cell(li, ri, new_val)`: rejeitar `bool` ou `not math.isfinite(float(new_val))` com `ValueError`.
5. `apply_ve_to_local_state(target_table, ...)`: validar `16×16` e valores inteiros em `[1..255]`; manter referência relativa `base_rel_mult = ve_mult * (cur_v / base_v)` (zero efeito elástico) e validar `ego_corr` dentro de `[70.0..135.0]` no cálculo de `ve_mult` (evita divisão/multiplicação absurda por telemetria corrompida).
6. Expor em `snapshot_state()`:
   - `alerts`: manter todas as chaves atuais + adicionar `"overheat_critical"`, `"high_batt"`, `"reset_prevent_warning"`.
   - `limits`: manter todas as chaves atuais + adicionar `"critical_clt_alert_c"`, `"min_free_ram_bytes"`.
   - `missions`: `self.missions.snapshot_state()` (Pilar 4A).
   - `dropped_invalid_samples`: `int`.
7. Adicionar `self.ecu_signature: str = ""` e método `set_ecu_meta(ecu_signature: str, page15_writable: bool)` chamado por `CopilotController.connect()` para que `CalibrationMissionManager` audite o Setor 0.

---

## 3. Pilar 2 — Multi-Table Optimizer (`copilot/m52_multitable_optimizer.py`)

### 3.1 Proteção `NaN`/`Inf`/`div0`/`bool` (`C1-M1`)
1. `_clamp_int(v, lo, hi)` e `_clamp_float(v, lo, hi)`:
   ```python
   def _require_finite(v: Any, name: str = "value") -> float:
       if isinstance(v, bool):
           raise ValueError(f"{name} must be numeric, not bool")
       fv = float(v)
       if not math.isfinite(fv):
           raise ValueError(f"{name} must be finite, got {v!r}")
       return fv
   ```
   `_clamp_int` e `_clamp_float` chamam `_require_finite(v)` antes de arredondar/clampar — **impossível** converter `NaN` no teto `hi`!
2. `_find_bracket(val, bins)`: se `not math.isfinite(val)` ou `not bins`, retorna `(0, 0, 0.0)` de forma segura (ou levanta `ValueError` em caminhos de edição); sempre checa `span > 0` antes de dividir.
3. `_lin_slope_x_vs_y(pts)`: filtrar apenas pares `(x, y)` com `math.isfinite(x) and math.isfinite(y)`; se `len(clean) < 2` ou `den < 1e-6` ou resultado não-finito, retornar `(0.0, 0.0)`.
4. `observe_sample(s, ev, is_steady)`: validar finitude dos campos usados em `s` (e `ev` se presente) logo na entrada; se não-finito, ignorar amostra sem poluir nenhum deque/matriz.
5. `M52Page15Config.to_bytes()`: validar comprimentos exatos de todas as 15 listas (`8, 8, 6, 6, 6, 6, 6, 6, 4, 4, 4, 4, 4, 6, 6`) antes de empacotar (levanta `ValueError` se divergente) e manter os **94 bytes** e escalas **100% idênticos** ao Gate 2!
6. `M52Page15Config.apply_field_edit()`: exceto em `field == "flag_bit"`, rejeitar `bool`, `NaN` e `Inf` com `ValueError`. Em `flag_bit`, aceitar apenas `bool` ou strings explícitas `("1", "true", "on", "yes", "0", "false", "off", "no")` ou `0`/`1` inteiros.

### 3.2 Ignição Page 3 (`C1-M2`, `C1-M3`)
Em `_propose_ign()`:
1. **Knock retard**: calcular `knock_ret[li][ri]` acumulado e aplicar com passo clamped em **`[-4°, 0°]`** por célula (nunca `-6°` quando múltiplos vizinhos têm knock!).
2. **Suavização de picos isolados**: para células visitadas (`visits >= 15`, não retardadas por knock) em `li in 1..14, ri in 1..14`, se `abs(cur[li][ri] - avg_n) >= 4.0`, delta em `[-4°, +1°]`.
3. **Invariante global obrigatório em TODAS as 256 células (`li in 0..15, ri in 0..15`)**:
   - `max_ceil = 28 if self.ign_load_bins[li] >= 85.0 else 42`
   - Se `cur[li][ri]` já está em `[6, max_ceil]`: garantir `max(6, cur[li][ri] - 4) <= prop[li][ri] <= min(max_ceil, cur[li][ri] + 1)`.
   - Se `cur[li][ri] > max_ceil` (tabela carregada com avanço ilegal `> 28°` em carga `>= 85%` ou `> 42°`) ou `cur[li][ri] < 6`: clampar `prop[li][ri]` **incondicionalmente** para `[6, max_ceil]` (teto rígido `<= 28°` em WOT vence sempre, inclusive na linha `li=15`!).
4. `edit_ign_cell(li, ri, value)`: chamar `_require_finite(value)`, clampar em `[6, 28]` se `ign_load_bins[li] >= 85.0` senão `[6, 42]`, zerar `self.ign_knock_hits[li][ri] = 0` e `self.ign_visits[li][ri] = 0`.
5. `load_tables()`: validar `ign_table` `16×16` e `vvt_table` `8×8` (rejeitar dimensões inválidas ou valores não-finitos com `ValueError`).

### 3.3 VANOS Page 7 (`C1-M5`)
1. Em `observe_sample`: auditar VANOS em lenta apenas com motor girando (`400.0 <= s.rpm < 1400.0 and s.tps < 4.0`) e em alta (`s.rpm >= 4900.0`).
2. `edit_vvt_cell(li, ri, value)`: chamar `_require_finite(value)`, clampar `[0.0..100.0]` em passos `0.5%`, zerar `self.vvt_idle_on_hits[li][ri] = 0` e `self.vvt_hi_on_hits[li][ri] = 0`.

### 3.4 Guarda Page 15 `0x00`/`0xFF` (`C1-M4`)
Substituir `M52Page15Config.is_erased_or_uninitialized()` por:
```python
def is_erased_or_uninitialized(self) -> bool:
    all_zero_curves = (
        max(self.itb_rpm_bins) == 0
        and max(self.ct_rpm_bins) == 0
        and max(self.xtau_rpm_bins) == 0
        and max(self.ego_delay_rpm_bins) == 0
    )
    erased_ff_curves = (
        (self.m52_adv_flags == 0xFF and self.rev_soft_fine_rpm > 90)
        or (
            min(self.itb_rpm_bins) >= 25500
            and min(self.ct_rpm_bins) >= 25500
            and min(self.ego_delay_rpm_bins) >= 25500
        )
        or (
            self.itb_baro_switch_pct >= 255
            and self.rev_soft_fine_rpm >= 2550
            and self.rev_hard_hyst_rpm >= 2550
        )
    )
    return all_zero_curves or erased_ff_curves
```
Verifica-se:
- `M52Page15Config()` → `False`; `M52Page15Config(m52_adv_flags=0xFF, rev_soft_fine_rpm=90)` (config válida com todas as 8 flags ligadas e fine soft limit = 90 RPM) → `False`!
- `from_bytes(b"\x00" * 94)` → `True`; `from_bytes(b"\xff" * 94)` → `True`; curvas zeradas ou `0xFF` mesmo com `m52_adv_flags` alterado → `True`!

### 3.5 `clear_observations()` Anti-Runaway, EGO Delay & X-Tau TTL (`C1-M5`)
1. `clear_observations(table_id: str)`:
   - Aceitar `{"itb_switch", "nl_tps", "charge_temp", "xtau", "ego_delay", "all_m52", "ign", "vvt", "all"}`.
   - Levantar `ValueError` para `table_id` desconhecido.
   - `"all"` limpa todos os 7 buffers + `_last_knock_count = None`.
   - `"ign"` zera `ign_knock_hits`, `ign_visits` e `_last_knock_count = None`.
2. `undo()`: chamar `self.clear_observations("all")` após restaurar snapshot (impede que Auto-Apply reaplique imediatamente dados obsoletos pós-Undo).
3. `push_snapshot()`: quando `len(self.snapshots) > 25`, fazer `self.snapshots.pop(1)` preservando `"ECU Baseline"` em `[0]`.
4. `_propose_ego_delay()`: exigir `0.0 < (t1 - t0) <= 1.0` ao contar cruzamentos por zero (rejeita amostras fora de ordem temporal).
5. `_pending_trans` (X-Tau): descartar entradas com `s.t_sec < tr["t_eval"] - 5.0` (regressão de relógio) ou `s.t_sec > tr["t_eval"] + 5.0` (expiradas).

---

## 4. Pilar 3 — WebApp Concurrency & Safety (`copilot/web_app.py`)

### 4.1 Compatibilidade Obrigatória com Testes Estáticos W11-T7 e Zero-Trust
- **W11-T7 (`tests/test_copilot_suite.py:1135–1143`)**:
  - `copilot/web_app.py` DEVE manter **exatamente 1** chamada `.burn_page_manual`, **exatamente 1** chamada `.burn_ve_page_manual`, e **exatamente 2** ocorrências literais de `confirm=True,` (exclusivamente nos dois handlers de Burn manual — nunca adicionar outra ocorrência de `confirm=True,` nem em comentários ou rotas AI/missions!).
  - Nenhum arquivo em `copilot/*.py` exceto `speeduino_protocol.py` pode conter os literais `b"b"` ou `b'b'`.
- **Zero-Trust (`scripts/git_stage_commit.py:51`)**:
  - Nenhum identificador/string nos arquivos novos ou modificados pode casar com o regex `m52_[A-Za-z0-9_-]{24,}` (mantendo todos os nomes `m52_*` com sufixo `< 24` caracteres).

### 4.2 Modelo de Locks e Ciclo de Vida (`C1-W3`) — Sem Deadlock com W11-T10
1. Adicionar `self._session_id: int = 0` em `CopilotController.__init__`.
2. **Hierarquia de locks (sempre nesta ordem para evitar deadlock):**
   - `self._op_lock` (`asyncio.Lock`): serializa **todas** as operações mutáveis e de ciclo de vida: `connect`, `disconnect`, `set_mode`, `apply_ve_ram`, `apply_table_ram`, `edit_cell_ram`, `undo_ve`, `undo_all_tables`, `burn_manual`, `burn_tables_manual`, `_run_live_auto_apply_tick`, `set_live_auto_apply`, `apply_ai_action`.
   - `self._state_lock` (`threading.RLock`): serializa toda leitura/escrita de estado em memória (`copilot`, `missions`, `connected`, `ecu_signature`, `dirty_pages`, `ram_write_count`, `burn_count`, `live_auto_apply`, `live_auto_tables`, `live_auto_interval_sec`, `_last_sample_mono`, `last_error`, `recent_changes`, `_session_id`, `_last_csv_*`).
   - `SpeeduinoCRCClient._lock` (`threading.Lock`): serializa quadros CRC32 no fio.
3. **`disconnect()` sob `_op_lock`**:
   - Criar helper privado `async def _disconnect_locked(self) -> None` (chamado por `connect()`, `set_mode()` e `disconnect()`, todos segurando `_op_lock`).
   - Em `_disconnect_locked()`:
     1. Sob `_state_lock`: `self._session_id += 1`, `self.connected = False`, `self.live_auto_apply = False`, `self._last_sample_mono = None`, `self.dirty_pages.clear()`, capturar `poll_task, proxy, client` e zerar referências no controller.
     2. Cancelar `poll_task` com prazo limitado (`await asyncio.wait({poll_task}, timeout=2.0)`).
     3. Parar `proxy` (`await proxy.stop()`) e fechar `client` (`client.close()`).
4. **`_poll_loop()` sem deadlock com W11-T10**:
   - **NÃO** segurar `self._op_lock` durante `await asyncio.to_thread(client.read_live_data, t_sec)` (W11-T10 congela `read_live_data` intencionalmente enquanto chama `/api/ve/burn`, `/api/tables/burn` e `_run_live_auto_apply_tick`).
   - Capturar `(session_id, client)` sob `_state_lock`.
   - Após `read_live_data`, sob `_state_lock`: se `session_id != self._session_id or not self.connected`, descartar amostra e sair! Caso contrário, processar amostra, atualizar `_last_sample_mono = time.monotonic()`, e se `not getattr(client, "och_m52_ok", False)` forçar `self.copilot.multitable.page15_writable = False`.
   - Em `SpeeduinoDisconnected` ou 5 falhas consecutivas: verificar `session_id == self._session_id` sob `_state_lock` antes de setar `connected = False`, `live_auto_apply = False`, `last_error = "ECU desconectada"` e fechar `client`.
5. **`get_status()`**: capturar **todos** os campos (`copilot.snapshot_state()`, `mode`, `port`, `connected`, `dirty_pages`, `recent_changes`, `live_auto_*`, `tcp_proxy`, `ai_tuner`, etc.) dentro de `with self._state_lock:`.
6. **`set_live_auto_apply()`**: adquirir `_op_lock` + `_state_lock`; validar `req.interval_sec` finito e não-bool (rejeitar `NaN`/`Inf`/`bool` com HTTP `400`).

### 4.3 `confirm` Estritamente Booleano (`C1-W1`) Preservando W11-T10
Em `BurnRequest` e `MultiBurnRequest` (e `AIApplyActionRequest`):
```python
class BurnRequest(BaseModel):
    confirm: Any = False

    @field_validator("confirm", mode="before")
    @classmethod
    def _reject_null_no_coercion(cls, v: Any) -> Any:
        if v is None:
            raise ValueError("confirm cannot be null")
        return v


class MultiBurnRequest(BaseModel):
    confirm: Any = False
    pages: Optional[List[StrictInt]] = None

    @field_validator("confirm", mode="before")
    @classmethod
    def _reject_null_no_coercion(cls, v: Any) -> Any:
        if v is None:
            raise ValueError("confirm cannot be null")
        return v
```
E nos handlers `burn_manual(confirm)` e `burn_tables_manual(confirm, pages)`:
```python
if type(confirm) is not bool or confirm is not True:
    raise HTTPException(status_code=400, detail="Manual EEPROM burn requires strict boolean confirm=true")
```
Matriz de resultados verificada contra C1 e W11-T10:
- `{"confirm": True}` → aceito para os gates seguintes (`Mode 2`, amostra fresca, `freeRAM >= 250 B`).
- `{"confirm": 1}`, `{"confirm": "true"}`, `{"confirm": "True"}`, `{"confirm": "yes"}`, `{"confirm": "on"}`, `{"confirm": "1"}`, `{"confirm": [True]}` → **HTTP 400** (rejeita coerção Pydantic!).
- `{}`, `{"confirm": False}`, `{"confirm": 0}`, `{"confirm": "false"}` → **HTTP 400** (compatível com W11-T10 L1301–1303!).
- `{"confirm": None}` → **HTTP 422** (compatível com W11-T10 L1304!).
- `pages: [True]` ou `["2"]` → **HTTP 422** (`StrictInt`).

### 4.4 `free_ram_bytes` Finito & Gate Único (`C1-W2`)
Criar helper único `_validate_fresh_ram(last_s, last_mono, cfg_min_ram) -> Tuple[int, float]`:
```python
def _validate_fresh_ram(
    last_s: Optional[TelemetrySample],
    last_mono: Optional[float],
    cfg_min_ram: int,
) -> Tuple[int, float]:
    if last_s is None or last_mono is None:
        raise HTTPException(status_code=409, detail="Refused: requires a fresh liveData sample (<= 2 s)")
    age = time.monotonic() - last_mono
    if (not math.isfinite(age)) or age < 0.0 or age > SAMPLE_MAX_AGE_S:
        raise HTTPException(status_code=409, detail="Refused: requires a fresh liveData sample (<= 2 s)")
    raw_ram = getattr(last_s, "free_ram_bytes", None)
    if raw_ram is None or isinstance(raw_ram, bool) or not isinstance(raw_ram, (int, float)) or not math.isfinite(raw_ram):
        raise HTTPException(status_code=409, detail="Refused: ECU freeRAM is non-finite or invalid")
    ram_int = int(raw_ram)
    min_ram = max(MIN_FREE_RAM_BYTES, int(cfg_min_ram))
    if ram_int < min_ram:
        raise HTTPException(status_code=409, detail=f"Refused: ECU freeRAM too low ({ram_int} B < {min_ram} B)")
    return ram_int, age
```
Usado em `burn_manual`, `burn_tables_manual`, `_run_live_auto_apply_tick` (capturando `HTTPException` e retornando `0`), e `apply_ai_action`.
Adicionalmente, `_run_live_auto_apply_tick` também recusa escrever se `last_s.clt >= self.copilot.cfg.critical_clt_alert_c` (`103.0 °C`)!

### 4.5 Trava HTTP 409 de Assinatura `2025.01.7` e Page 15 Apagada (`C1-W5`)
Criar helper `_assert_page15_writable_locked(self, candidate: Optional[M52Page15Config] = None) -> None`:
- Verifica (quando `self.connected` ou em Burn da Page 15):
  1. `"2025.01.7" in self.ecu_signature`
  2. `self.copilot.multitable.page15_writable is True`
  3. `not self.copilot.multitable.page15_cfg.is_erased_or_uninitialized()`
  4. Se `candidate is not None`: `not candidate.is_erased_or_uninitialized()`
- Qualquer violação ⇒ `raise HTTPException(status_code=409, detail=...)`.
- Chamado em `apply_table_ram`, `edit_cell_ram`, `burn_tables_manual` (quando `15 in target_pages`) e `apply_ai_action`.
- Capturar `BurnRefused` vindo de `client.write_m52_page15_ram(...)` em **todos** esses handlers e converter em `HTTPException(status_code=409, detail=str(exc))`.
- Em `_run_live_auto_apply_tick`: só incluir `all_m52` se todas as 4 condições + `getattr(self.client, "och_m52_ok", False)` forem verdadeiras.

### 4.6 Rollback Atômico em Falha de Escrita (`C1-W4`, `C1-W6`)
1. **`undo_all_tables()`**:
   - Capturar sob `_state_lock` tanto o alvo a restaurar (`ve_restored`, `mt_snap`) quanto o estado atual pré-undo (`pre_ve`, `pre_ign`, `pre_vvt`, `pre_p15`, `ign_loaded`, `vvt_loaded`, `p15_can_write`).
   - Nota: `p15_can_write` exige `p15_writable and "2025.01.7" in self.ecu_signature and not mt_snap["page15"].is_erased_or_uninitialized() and getattr(self.client, "och_m52_ok", True)`.
   - Executar escritas ECU na lista `ops = [("ve", ...), ...]` registrando `written: List[Tuple[str, Any]] = []`. **Não** alterar `ram_write_count`, `dirty_pages`, `copilot` ou `multitable` durante o laço!
   - Se ocorrer exceção em qualquer página:
     - Se `isinstance(exc, SpeeduinoDisconnected)`: sob `_state_lock`, marcar `connected = False`, `live_auto_apply = False`, `last_error = "ECU desconectada"`, fechar `client`.
     - Caso contrário (ex.: `WriteVerifyError` ou `SpeeduinoProtocolError`): executar rollback best-effort em `reversed(written)` reescrevendo os valores `pre_*` de volta na RAM da ECU (enrolado em `try/except`), manter estado local/contadores/snapshots **100% intactos**.
     - Se `isinstance(exc, BurnRefused)`: `raise HTTPException(status_code=409, detail=str(exc))`; senão re-raise (preserva `500` + `local_state() == before` exigido por W11-T6!).
   - Somente se TODAS as páginas forem gravadas e verificadas com sucesso: atualizar `ram_write_count`, `copilot.undo_ve()`, `copilot.multitable.undo()` atomicamente sob `_state_lock`.
2. **`apply_ve_ram()`, `apply_table_ram()`, `edit_cell_ram()`, `undo_ve()`**:
   - Pré-validar todas as entradas (`NaN`/`Inf`/`bool`/limites) antes de qualquer I/O.
   - Executar escrita ECU verificada primeiro; em `BurnRefused` ⇒ `HTTP 409`; em `SpeeduinoDisconnected` ⇒ marcar desconectado (`live_auto_apply = False`), fechar cliente e re-raise; em `WriteVerifyError`/`SpeeduinoProtocolError` ⇒ zero mutação local e re-raise.
   - Somente após escrita verificada: atualizar `ram_write_count`, `dirty_pages`, estado local e `recent_changes` atomicamente sob `_state_lock`.
3. **`_run_live_auto_apply_tick()`**:
   - Cada página (`ve`, `ign`, `vvt`, `all_m52`) atualiza estado local/contadores **somente** após sua escrita ECU verificada; `BurnRefused`/`WriteVerifyError`/`SpeeduinoProtocolError` registra `last_error` sem corromper estado local nem matar `_poll_loop`; `SpeeduinoDisconnected` desconecta imediatamente e retorna.
4. **Sem auto-conexão serial**:
   - Garantir que importação de `web_app`, `lifespan` startup, `GET /api/status`, `GET /api/ports`, `WS /ws/telemetry`, `POST /api/csv/upload`, `/api/missions/*` e `/api/ai-tuner/*` **jamais** abrem porta serial nem chamam `connect()`.
5. **Upload CSV (`analyze_csv_bytes`)**: limitar payload a `<= 20 MiB` (`HTTP 413` acima), sanitizar nome de arquivo (fallback `"log.csv"` se `name in ("", ".", "..")`) e proteger `_last_csv_*` sob `_state_lock`.

---

## 5. Pilar 4A — Gamificação Sequencial 7 Setores + Debug Ativo (`copilot/m52_calibration_missions.py`)

Módulo novo puro-Python (stdlib apenas, zero rede, zero I/O serial), instanciado dentro de `M52TunerCoPilot` como `self.missions = CalibrationMissionManager()`.

### 5.1 Sequência dos 7 Setores + Mapa Final (`0..7`)

| Setor | `key` | Título | `target_gear` | Janela Alvo (`rpm`, `tps`, `load`, `hold_s`) | Critério Estrito de Conclusão |
|---:|---|---|---|---|---|
| **0** | `koeo_sensors` | KOEO & Diagnóstico de Sensores | `N (KOEO)` | `RPM 0..1200`, `TPS 0..2%` (ou sweep KOEO), `Load 0..105%`, `5.0 s` | `baro ∈ [70..105]`, `|MAP-Baro| <= 6` (se `RPM==0`), `tps_adc ∈ [min..max]` e sem `TPS_FAIL`, `CLT/IAT ∈ [-10..105]`, `batt >= 11.8 V`, `freeRAM >= 250 B`, sem falha crítica por `5.0 s`. |
| **1** | `wue_warmup` | WUE & Aquecimento Controlado | `N` | `RPM 650..1300`, `TPS 0..2%`, `Load 15..50%`, `8.0 s` (`5.0 s` se já `CLT >= 75°C`) | `75.0 <= CLT < 100.0 °C`, `has_sync == True`, `batt >= 12.2 V`, `hold >= req_hold`; audita erro AFR por faixa CLT (`<40`, `40-55`, `55-70`, `70-75°C`) e gera diagnóstico WUE/DFCO (`dfcoMinCLT >= 55°C`). |
| **2** | `idle_stability` | Marcha Lenta & Debug de Oscilação | `N` | `RPM 650..1050`, `TPS 0..1.5%`, `Load 15..50%`, `15.0 s` | `hold >= 15.0 s`, `>= 1` célula de lenta preenchida, `mean |AFR-target| <= 0.35`, `max ΔVE <= 2.5%`, `std(RPM) <= 45 RPM`, `CLT < 100 °C`, sem VANOS em lenta. |
| **3** | `open_loop_ve_itb` | Malha Aberta VE + ITB Switchpoint + ChargeTemp | `3ª / N` | Dinâmico por célula não-convergida dentro de `RPM 1800..4800`, `TPS 3..45%`, `Load 25..75%`, `30.0 s` acumulados (`8.0 s`/célula) | `hold >= 30.0 s`, `>= 6` células convergidas na faixa, `>= 2` buckets de switchpoint ITB (~90% Baro) medidos (ou `itb_switch` convergido), `mean |AFR-target| <= 0.35`, `max ΔVE <= 2.5%`. |
| **4** | `ego_pid_closed_loop` | PID Wideband / EGO Delay & Malha Fechada (`egoCorrection`) | `3ª / 4ª` | `RPM 1500..4500`, `TPS 4..35%`, `Load 28..68%`, `25.0 s` | `hold >= 25.0 s`, `>= 4` células convergidas com `>= 20` amostras EGO ativo, **`|mean(ego_corr - 100)| <= 2.5%`**, `mean |AFR-target| <= 0.30`, taxa de hunting `< 2.5 cruzamentos/3s`, `ego_delay` estável. |
| **5** | `xtau_dfco` | Transientes X-Tau (Tip-In/Out) & DFCO | `2ª / 3ª` | `RPM 1800..5000`, `TPS 5..65%`, `Load 25..85%`, `12.0 s` + manobras | `tipin_count >= 3`, `tipout_count >= 3`, `|tipin_avg_err| <= 0.45`, `|tipout_avg_err| <= 0.50`, `dfco_verified_count >= 1` (DFCO com `in_cutoff_suppression == True` e zero `lean_danger` falso). |
| **6** | `ign_vanos_wot` | Ignição / VANOS / WOT Seguro (Catalisador) | `3ª` | `RPM 2800..6400`, `TPS 55..100%`, `Load 68..100%`, `20.0 s` | `hold >= 20.0 s`, `>= 4` células alta carga/WOT convergidas, `mean |AFR-target| <= 0.35`, `max ΔVE <= 2.5%`, `knock_pending == 0`, `wot_ign_violations == 0` (`<= 28° @ >=85%`), `vvt_bad_cells == 0`, zero `lean_danger`, `CLT < 100 °C`. |
| **7** | `final_map_ready` | Mapa Final — Pronto para Revisão & Burn Manual | `N (Revisão)` | Estado terminal de revisão (`auto_burn = False`) | Todos os Setores `0..6` concluídos; exibe checklist final de Burn manual (`dirty_pages`, `freeRAM >= 250 B`, `CLT < 100 °C`, score global). |

### 5.2 Gamificação Baseada em Precisão
1. **`TargetZone` (dict serializado)**:
   ```python
   {
       "label": str,
       "target_rpm": float, "rpm_min": float, "rpm_max": float,
       "target_tps": float, "tps_min": float, "tps_max": float,
       "target_load": float, "load_min": float, "load_max": float,
       "target_gear": str,
       "hold_seconds": float,
       "hold_progress_sec": float,
       "target_cell": {"load_idx": int, "rpm_idx": int, "load_bin": float, "rpm_bin": float} | None,
   }
   ```
   - Nos setores `2, 3, 4, 6`, `target_cell` escolhe deterministicamente a primeira célula ainda não-convergida dentro do retângulo `(load_range, rpm_range)` do setor (priorizando a mais próxima do ponto de operação atual), e ajusta `target_rpm` / `target_load` ao centro dessa célula mantendo `rpm_min..rpm_max` / `load_min..load_max` na janela do setor!
2. **`active_cell`**:
   ```python
   {"load_idx": int, "rpm_idx": int, "load_bin": float, "rpm_bin": float, "in_target_zone": bool}
   ```
3. **`sync_score` (`0.0..100.0`)**:
   - `rpm_pts` (`0..25`), `tps_pts` (`0..20`), `load_pts` (`0..20`), `stability_pts` (`0..20`), `precision_pts` (`0..15`, usando `|AFR - target|`, e no Setor 4 combinando `0.5 * afr_term + 0.5 * ego_delta_term` onde `ego_delta_term` premia `|ego_corr - 100| <= 2.5%`).
   - **Clamp de segurança:** se `overheat_critical`, `lean_danger` ou `low_ram` ativo ⇒ `sync_score = 0.0` imediatamente e quebra streak sem tolerância.
   - `sync_score_ema`: EMA (`alpha = 0.25`) sempre em `[0.0..100.0]`.
4. **`streak_sec` & `combo_multiplier` & `precision_points`**:
   - Incrementa `streak_sec += dt_step` e `hold_progress_sec += dt_step` quando `in_target_zone` e `sync_score >= 70.0` (com tolerância `1.5 s` fora da zona antes de zerar `streak_sec`, exceto em alerta crítico que zera imediatamente).
   - Multiplicador determinístico: `<3s → 1.0x`, `3..6s → 1.5x`, `6..10s → 2.0x`, `10..15s → 2.5x`, `>=15s → 3.0x`.
   - `precision_points` (int acumulado, nunca negativo/NaN).

### 5.3 Loop de Persistência + Debug Ativo de Causa Raiz
Quando o motorista permanece na célula/região alvo sem convergir (`cell_stuck_sec[li][ri] >= 6.0 s` ou `hold_progress_sec >= hold_seconds` sem critérios de AFR/EGO/RPM satisfeitos):
- `persistence.status` transita `"tracking"` → `"insisting"` (`>= 6.0 s`) → `"debug_active"` (`>= 10.0 s` ou `>= 2` ciclos pós-apply sem convergir).
- O setor **bloqueia o avanço automático** e solicita ajuste/investigação na célula travada (`stuck_cell = (load_bin, rpm_bin)`).
- Executa `diagnose_root_causes(s, ev, copilot)` retornando lista ordenada por severidade (`critical > high > medium > info`) dos **11 diagnosticadores determinísticos**:
  1. `clt_overheat` (`clt >= 100°C` / `critical` em `>= 103°C`)
  2. `low_ecu_ram` (`free_ram_bytes < 250`)
  3. `lean_under_load` (`lean_danger == True`)
  4. `voltage_drop` (`battery_v < 12.2 V` @ `RPM > 1000`, `< 11.5 V` @ `RPM >= 450`, ou `std(batt) > 0.45 V` em lenta)
  5. `ve_steep_gradient` (diferença `>= 12` VE com vizinho ortogonal, ou `>= 8` no Setor 2 de lenta)
  6. `ego_pid_hunting` (taxa de cruzamentos `>= 2.5 / 3s` com amplitude `>= 0.30 AFR` ou `std(ego_corr) >= 4.0%`)
  7. `ego_pid_saturated` (`|ego_corr - 100.0| >= 9.0%` batendo em `egoLimit=10%`)
  8. `ego_pid_sluggish` (Setor 4: `|AFR - target| >= 0.50` mantido `>= 3 s` com `|ego_corr - 100.0| < 1.0%`, `RPM >= 1000`, `CLT >= 70°C`)
  9. `heat_soak_charge_temp` (`IAT >= 45°C` com deriva pobre `AFR > target + 0.30`, ou proposta `charge_temp` pendente)
  10. `itb_switchpoint_step` (`0.85 <= MAP/Baro <= 0.95` com `|AFR - target| >= 0.45` ou variância alta perto de `itb_switch_tps_pct`)
  11. `xtau_transient_error` (`|tipin_avg_err| > 0.45` ou `|tipout_avg_err| > 0.50` ou pico pós-`tps_dot`) + `vanos_misplaced` (`vvt_duty >= 40%` em lenta `<1400 RPM` ou `>=4900 RPM`) + `ve_clamp_ceiling` (célula saturada na trava `±8%`).
- **Memória limitada:** todas as matrizes fixas `16×16` e todos os `deque` com `maxlen <= 200` (`recent_rpm`, `recent_afr_err`, `recent_ego`, `recent_batt`, `recent_adv`, `debug_history`).
- **Integração com `apply_ve_to_local_state` / `apply_table_ram`:** expor `missions.notify_ram_apply(table_id)` para incrementar `apply_cycles` do setor atual e reavaliar persistência após o ajuste!

---

## 6. Pilar 4B — AI Master Tuner Brain (`copilot/m52_ai_tuner_brain.py`) & Rotas Web

### 6.1 Motor Especialista 100% Offline (`OfflineMasterTunerEngine`)
- Zero dependências externas, zero rede, funciona dentro do carro sem internet.
- Consome `(copilot_snapshot, mission_snapshot, controller_meta, question: Optional[str])`.
- Gera resposta JSON determinística estruturada contendo:
  - `provider: "offline_expert"`, `model: "m52-deterministic-v6"`, `generated_at: float`
  - `sector_id: int`, `sector_title: str`, `safety_status: "SAFE" | "CAUTION" | "BLOCKED"`
  - `summary: str`, `driver_instruction: str` (baseada no setor ativo, `target_zone` e `question` se enviada)
  - `safety_warnings: List[str]`, `root_causes: List[Dict[str, Any]]`
  - `proposed_actions: List[Dict[str, Any]]` (apenas ações válidas como `apply_table` para tabelas com propostas prontas, `edit_cell` conservadoras dentro das travas, `set_sector`, `tuning_advice`, `safety_stop` — **JAMAIS** `burn`)
  - `next_target_zone: Dict[str, Any]`, `burn_allowed: False`, `llm_fallback_used: False`, `llm_error: None`.

### 6.2 Conector LLM Opcional Plugável (`LLMConfig` + `PluggableLLMClient`)
- **Provedores permitidos:** `"offline"` (padrão), `"ollama"`, `"gemini"`, `"openai"`. Qualquer outro ⇒ `ValueError` (`HTTP 400`).
- **Configuração Zero-Trust (somente env ou sessão em RAM — NUNCA gravar em disco/repo):**
  - Variáveis de ambiente suportadas:
    - `M52_AI_PROVIDER` (default `"offline"`)
    - `M52_OLLAMA_URL` (default `"http://127.0.0.1:11434"`), `M52_OLLAMA_MODEL` (default `"qwen2.5:7b"`)
    - `M52_GEMINI_API_KEY` ou `GEMINI_API_KEY`, `M52_GEMINI_MODEL` (default `"gemini-2.5-flash"`)
    - `M52_OPENAI_API_URL` (default `"https://api.openai.com/v1"`), `M52_OPENAI_API_KEY`, `M52_OPENAI_MODEL` (default `"gpt-4o-mini"`)
  - `base_url`: aceitar **somente** `http://` ou `https://` sem credenciais embutidas (`parsed.username is None and parsed.password is None`). Rejeitar `file://`, `ftp://`, URLs vazias ou malformadas (`HTTP 400`).
  - `timeout_sec`: finito em `[2.0..30.0]` (default `12.0`).
  - `public_config()` / `GET /api/ai-tuner/config`: **NUNCA** retorna `api_key` — retorna apenas `api_key_configured: bool`, `provider`, `model`, `base_url`, `timeout_sec`.
  - **Prompt Master ECU Tuner (`MASTER_ECU_TUNER_SYSTEM_PROMPT`)**: constante no módulo com especificações do M52B28 ITB (`202501.7` M52 v3, Pazi88 6+3, catalisador `Fuel Only 6650/6800`, Baro ~92 kPa, TPS invertido `240..45`, sequência de 7 setores, proibição absoluta de Burn automático, exigência de retorno JSON estrito).
  - Chamada HTTP via `httpx.Client` (já instalado no venv `0.29.0`) com leitura limitada a `<= 65536 B` de resposta.
  - Em qualquer erro de rede/timeout/HTTP/JSON inválido/chave ausente: **fallback automático transparente** para `OfflineMasterTunerEngine` com `llm_fallback_used = True` e `llm_error` **sanitizado** (garantindo que nenhuma substring de `api_key` apareça na mensagem!).

### 6.3 Sanitizador Obrigatório Subordinado às Travas do Backend (`sanitize_ai_advisory`)
**TODA** resposta (offline OU LLM) passa obrigatoriamente por `sanitize_ai_advisory(advisory, copilot, mode, connected, ecu_signature)`:
1. Forçar `advisory["burn_allowed"] = False` sempre.
2. Verificar estado global de bloqueio: se `free_ram < 250` ou `clt >= 103.0` ⇒ `safety_status = "BLOCKED"` e **rejeitar** qualquer ação que escreva em RAM.
3. Para cada ação em `proposed_actions` (limitado a `<= 10` ações por resposta):
   - `type` permitido: `{"apply_table", "edit_cell", "set_sector", "tuning_advice", "safety_stop"}`. Qualquer outro (`burn`, `eeprom_burn`, `connect`, `shell`, etc.) ⇒ `safety_checked = False`, `rejected = True`, `clamped_or_rejected_reason = "Ação proibida pela política de segurança (Burn/Serial somente manual)"`.
   - `apply_table` / `edit_cell` com `mode != 2` ⇒ rejeitada (Modo 1 é passivo).
   - `edit_cell` em `ve`: exigir `0 <= li < 16`, `0 <= ri < 16`, `value` finito; clampar estritamente em `[max(1, ceil(base_ve*0.92)), min(255, floor(base_ve*1.08))]` (trava `±8%` sobre `base_ve_table`!).
   - `edit_cell` em `ign`: exigir `0 <= li < 16`, `0 <= ri < 16`, `value` finito; clampar em `[-4°, +1°]` sobre `ign_table[li][ri]`, `[6°..42°]` e **`<= 28°` quando `ign_load_bins[li] >= 85.0`**!
   - `edit_cell` em `vvt`: exigir `0 <= li < 8`, `0 <= ri < 8`, `value` finito `[0..100]` passo `0.5%`; rejeitar `value > 0` em células de lenta (`vvt_rpm_bins[ri] < 1400` e `vvt_load_bins[li] <= 30`) ou alta (`vvt_rpm_bins[ri] >= 4900`).
   - `apply_table` / `edit_cell` em Page 15 (`page15`, `itb_switch`, `nl_tps`, `charge_temp`, `xtau`, `ego_delay`, `all_m52`): rejeitar se conectado sem `"2025.01.7" in ecu_signature`, ou `not page15_writable`, ou `page15_cfg.is_erased_or_uninitialized()`; em `edit_cell` testar `apply_field_edit` em clone e rejeitar se resultar em config apagada ou `ValueError`.
   - Atribuir `action_id` determinístico e `requires_user_approval = True` em todas as ações mutáveis.

### 6.4 Novas Rotas em `copilot/web_app.py`

| Método & Rota | Payload / Retorno | Regras de Segurança |
|---|---|---|
| `GET /api/missions/state` | Snapshot completo dos 7 setores + gamificação + debug ativo | Somente leitura, sob `_state_lock`. |
| `POST /api/missions/select-sector` | `{"sector_id": StrictInt}` (`0..6`) | Valida `0 <= sector_id <= 6` (`HTTP 400` fora). Broadcast WS. |
| `POST /api/missions/reset-sector` | `{"sector_id": Optional[StrictInt]}` | Reseta progresso e persistência do setor. Broadcast WS. |
| `POST /api/missions/reset-all` | `{}` | Reseta campanha para Setor 0. Broadcast WS. |
| `POST /api/missions/ack-koeo` | `{"confirm_sensors": StrictBool}` | Exige `confirm_sensors is True` **e** checks de sensor KOEO verdes (`HTTP 409` se sensor em falha). |
| `GET /api/ai-tuner/config` | Config pública (`api_key_configured`, nunca o segredo) | Somente leitura. |
| `POST /api/ai-tuner/config` | `{"provider", "model", "base_url", "api_key", "timeout_sec"}` | Somente em RAM; valida provider/URL/timeout (`400`); nunca grava arquivo. |
| `POST /api/ai-tuner/advise` | `{"question": Optional[str], "include_llm": bool = True}` | **Somente leitura** (nunca escreve na ECU!); passa por `sanitize_ai_advisory()`; fallback offline automático; histórico `deque(maxlen=20)`. |
| `POST /api/ai-tuner/apply-action` | `{"action_id": str, "confirm": Any = False}` | Exige `type(confirm) is bool and confirm is True` (`400`), ação existente e `safety_checked == True` (`404`/`409`), amostra fresca + `freeRAM >= 250 B` + `CLT < 103 °C` (`409`), Modo 2 (`400`), reexecuta via `apply_ve_ram`/`apply_table_ram`/`edit_cell_ram` sob `_op_lock`. **NUNCA chama Burn!** |
| `GET /api/ai-tuner/history` | Últimos `<= 20` advisories sanitizados | Somente leitura. |

---

## 7. Invariantes da Onda C1

- **C1-I1 (Alertas críticos fail-closed):** `CLT >= 100.0 °C` dispara `overheat`; `CLT >= 103.0 °C` dispara `overheat_critical` e bloqueia Auto-Apply/AI RAM writes; `free_ram_bytes < 250` (incl. `0`, negativo, `NaN`, `Inf`, `bool`) dispara `low_ram` e bloqueia Burn/Auto-Apply.
- **C1-I2 (Supressão exata de mistura pobre):** `lean_danger` nunca dispara durante DFCO, `PW <= 0.15 ms`, `TPS < 2% && RPM > 1300`, `TPSdot < -25%/s`, `MAPdot < -80 kPa/s`, `RPMdot < -400/s && TPS < 5%`, corte `>= 6650 RPM` (com histerese até `6530 RPM`), holdoff `650 ms` (imune a regressão temporal), `!has_sync` ou `CLT < 60 °C`; `snapshot_state()["alerts"]["lean_danger"]` coincide exatamente com o alarme alinhado de `process_sample()`.
- **C1-I3 (Trava VE `±8%` inviolável):** `compute_target_ve_table()` sempre respeita `±8%` sobre `base_ve_table` sem efeito elástico; `edit_ve_cell()` seguido de `undo_ve()` restaura `base_ve_table` junto com `current_ve_table` (zero bypass de `±8%`).
- **C1-I4 (Ignição Page 3 inviolável):** toda célula proposta ou editada satisfaz `6 <= deg <= (28 if load >= 85 else 42)`; propostas em células previamente válidas respeitam passo `[-4°, +1°]` mesmo sob knock em células adjacentes.
- **C1-I5 (Page 15 `0x00`/`0xFF` & `2025.01.7`):** `is_erased_or_uninitialized()` retorna `True` para buffers/curvas zeradas ou `0xFF` e `False` para configs válidas (incl. `m52_adv_flags == 0xFF, rev_soft_fine_rpm == 90`); escrita/edição/Burn de Page 15 retorna **HTTP 409** se assinatura não contiver `2025.01.7`, se Page 15 estiver apagada, ou se driver recusar (`BurnRefused`).
- **C1-I6 (Zero `NaN`/`Inf`/`div0`):** amostras ou parâmetros HTTP com `NaN`/`Inf`/`bool` nunca cravam valores no teto, nunca envenenam acumuladores e nunca passam em gates de segurança.
- **C1-I7 (Anti-runaway):** `clear_observations()` limpa buffers pós-aplicação e pós-`undo()`, suporta `"all"`, rejeita `table_id` inválido; edições manuais de célula limpam hits da célula editada.
- **C1-I8 (Concorrência & sem deadlock):** `_op_lock` + `_state_lock` + `_session_id` impedem races entre polling, Auto-Apply, Manual Apply, Edit, Undo, Burn e Disconnect, mantendo W11-T10 livre de deadlock.
- **C1-I9 (`confirm` estritamente booleano):** `/api/ve/burn`, `/api/tables/burn` e `/api/ai-tuner/apply-action` rejeitam `1`, `"true"`, `"yes"`, `"on"`, `"1"`, `[True]` com HTTP `400` (e `None` com `422` em Burn), mantendo `auto_burn == False` e invariantes estáticos W11-T7.
- **C1-I10 (Rollback atômico):** falha parcial em `undo_all_tables()` reverte páginas já escritas na ECU e mantém estado local/contadores/snapshots idênticos ao estado anterior; falha em `apply_*`/`edit_cell` deixa estado local intacto.
- **C1-I11 (Sem auto-conexão serial):** nenhuma rota/startup/reconexão abre serial sem `POST /api/connect` explícito.
- **C1-I12 (Memória limitada):** todas as coleções de `M52TunerCoPilot`, `VoiceCoach`, `MultiTableOptimizer`, `CalibrationMissionManager` e `AITunerBrain` têm teto fixo e sobrevivem a `>= 72.000` amostras sem crescimento.
- **C1-I13 (Sequência 7 Setores + Persistência):** avanço sequencial `0→1→2→3→4→5→6→7` exige convergência real (incl. `|mean(ego_corr-100)| <= 2.5%` no Setor 4); célula não-estabilizada entra em `insisting`/`debug_active` com diagnóstico local de causa raiz e não avança automaticamente.
- **C1-I14 (AI Brain offline + subordinado):** funciona 100% offline sem rede; conector LLM faz fallback limpo sem vazar chaves; `sanitize_ai_advisory()` bloqueia Burn e impõe todas as travas do backend sobre qualquer saída de LLM maliciosa; `/api/ai-tuner/advise` jamais escreve na ECU.
- **C1-I15 (ABI & Firmware intactos):** 0 bytes alterados em firmware/`.ini`; Gates 1, 2 e 4 100% verdes.

---

## 8. Orçamento & Fronteiras

- **Firmware ATmega2560:** Δ SRAM `0 B`, Δ Flash `0 B`, Δ ciclos `0` (nenhum arquivo C/C++/`.ini` tocado).
- **Python Co-Pilot:** complexidade `O(1)` por amostra em `process_sample()` + `missions.observe_sample()` (mesmo orçamento de 10 Hz / 72k amostras em `< 3 s`); zero dependências pip novas (usa apenas stdlib + `fastapi`/`pydantic`/`httpx` já presentes no venv).
- **Não tocar:** `firmware/`, `speeduino-m52-adv/`, `dist/`, `tunerstudio/`, `copilot/speeduino_protocol.py`, `copilot/serial_tcp_proxy.py`, `copilot/static/index.html`, `scripts/gates/`.

---

## 9. Testes Obrigatórios — `sil-eng` (lista fechada, `tests/test_copilot_suite.py`, Gate 3)

Todos os testes rodam 100% em memória / `FakeSerial` / `SimulatedSpeeduinoECU` / mock HTTP local (zero porta serial física, zero chamadas de rede reais):

| ID | Pilar | Cenário & Critério de Aceite |
|---|---|---|
| **C1-T1** | P1 | **CLT 100/103°C, tensão, `freeRAM == 0` fail-closed & `reset_prevent`:** `clt=99.9` (off), `100.0` (`overheat`), `103.0`/`108.0` (`overheat` + `overheat_critical`); `free_ram=0` e `-1` disparam `low_ram`; `batt=11.4 @ 800 RPM` e `15.5 V` disparam `low_batt`/`high_batt`; `reset_prevent_active=False` liga `reset_prevent_warning`. |
| **C1-T2** | P1 | **Supressão exata de `lean_danger` + paridade `snapshot_state()`:** DFCO, `PW=0.10`, `TPS=1% @ 2000 RPM`, `TPSdot=-30`, `MAPdot=-90`, `RPMdot=-450 & TPS=3%`, rev-cut `6650/6800` + queda dentro da histerese `6550 RPM`, `!has_sync`, `CLT=50°C`, regressão de `t_sec` (não trava holdoff!) ⇒ 0 falsos alarmes; carga real `>65%` pós-holdoff ⇒ `lean_danger == True` idêntico em `voice.alert_keys` e `snapshot_state()["alerts"]`. |
| **C1-T3** | P1 | **Anti-bypass VE `±8%` em `edit_ve_cell` + `undo_ve` & memória limitada:** `edit_ve_cell(0,0,150)` + `undo_ve()` restaura `base_ve_table[0][0]` e mantém `±8%` real; 40 snapshots preservam `"ECU Baseline"` em `[0]` com `len <= 25`; 500 chaves dinâmicas em `VoiceCoach` respeitam `len(_last_spoken) <= 256`. |
| **C1-T4** | P1+P2 | **Fuzz de `NaN`/`Inf`/`div0`/`bool`:** injetar `NaN`/`±Inf` em `TelemetrySample` (todos os campos), `edit_ve_cell`, `edit_ign_cell`, `edit_vvt_cell`, `apply_field_edit`, `_clamp_float`/`_clamp_int`, `_lin_slope_x_vs_y`, `_propose_ego_delay` (timestamps regressivos) ⇒ zero crash, zero teto `42°`/`100%` por `NaN`, acumuladores limpos, HTTP `400` nas rotas de edição. |
| **C1-T5** | P2 | **Ignição Page 3 (`[-4°,+1°]`, `<=28° @ >=85%`, `[6°..42°]`):** knock simultâneo na célula + 4 vizinhos retarda no máximo `-4°` (não `-6°`); tabela carregada com `34°` na borda `li=15` (`100% Load`) é clampada `<= 28°`; valor `< 6°` ou `> 42°` clampado em `[6°..42°]`. |
| **C1-T6** | P2 | **Page 15 `0x00`/`0xFF` guard + `clear_observations()` + VANOS:** `M52Page15Config(m52_adv_flags=0xFF, rev_soft_fine_rpm=90).is_erased_or_uninitialized() is False`; `0x00*94`, `0xFF*94` e curvas parciais `0x00`/`0xFF` com flag alterada retornam `True`; `clear_observations("all")` zera todos; `clear_observations("invalido")` levanta `ValueError`; `edit_ign_cell`/`edit_vvt_cell` limpam hits da célula; VANOS em KOEO (`RPM=0`) não gera hit de lenta. |
| **C1-T7** | P3 | **`confirm` estritamente booleano + `free_ram_bytes` não-finito:** `/api/ve/burn` e `/api/tables/burn` rejeitam `1`, `"true"`, `"True"`, `"yes"`, `"on"`, `"1"`, `[True]` com `400`, `{}`/`False`/`0`/`"false"` com `400`, `None` com `422`, `pages: [True]` com `422`; `free_ram_bytes ∈ {NaN, +Inf, -Inf, True, None}` retorna `409` em Burn e `0` escritas em Auto-Apply; `clt=103.5` pausa Auto-Apply. |
| **C1-T8** | P3 | **HTTP 409 Page 15 (assinatura `!= 2025.01.7` / apagada / `BurnRefused`):** testar `apply-ram`, `edit-cell`, `tables/burn` quando `ecu_signature="Speeduino 2025.01.6"`, quando `page15_cfg` está zerada (`0x00`) ou `0xFF`, e quando driver lança `BurnRefused` (`och_m52_ok=False`) ⇒ todos retornam `409` sem escrever na ECU. |
| **C1-T9** | P3 | **Rollback atômico multi-página & concorrência (`disconnect`/polling/auto-apply/undo/burn):** injetar falha na 3ª página de `undo_all_tables()` ⇒ páginas 1 e 2 já escritas na ECU são revertidas aos valores pré-undo, estado local + `ram_write_count` + snapshots permanecem 100% intactos; testar `disconnect` concorrente com polling/auto-apply (zero sample-leak após reconexão via `_session_id`) e ausência total de auto-conexão serial no startup. |
| **C1-T10** | P4A | **Fluxo completo dos 7 Setores (`0 → 7`):** conduzir simulação determinística do Setor 0 (KOEO) → 1 (WUE/CLT) → 2 (Lenta estável) → 3 (VE + ITB switchpoint + ChargeTemp) → 4 (EGO PID + `|ego_corr - 100| <= 2.5%`) → 5 (X-Tau tip-in/out + DFCO) → 6 (Ign/VANOS/WOT) → 7 (`final_map_ready`); verificar `TargetZone`, `active_cell`, `sync_score` (`0..100`), `streak`/`combo` (`1x..3x`) e `precision_points`. |
| **C1-T11** | P4A | **Loop de Persistência + todos os diagnósticos de causa raiz:** travar célula fora do alvo e verificar estado `insisting`→`debug_active` (sem avançar setor!) e detecção correta de cada causa: `clt_overheat`, `voltage_drop`, `ve_steep_gradient`, `ego_pid_hunting`, `ego_pid_saturated`, `ego_pid_sluggish`, `heat_soak_charge_temp`, `itb_switchpoint_step`, `xtau_transient_error`, `vanos_misplaced`, `ve_clamp_ceiling`, `low_ecu_ram`. |
| **C1-T12** | P4B | **AI Brain 100% offline + rotas `/api/missions/*` e `/api/ai-tuner/*`:** `POST /api/ai-tuner/advise` sem rede produz JSON válido com `burn_allowed is False` e zero escritas na ECU; `POST /api/ai-tuner/apply-action` exige `confirm=True` estrito (`1`/`"true"` → `400`), aplica ação segura em RAM (Mode 2) e mantém `burn_count == 0`. |
| **C1-T13** | P4B | **Subordinação adversarial de LLM malicioso (prompt injection / clamp test):** mockar provedores `ollama`, `gemini` e `openai` devolvendo JSON malicioso propondo `type="burn"`, `VE +50%`, `Ign = 38° @ 90% load`, `VVT = 100% @ 900 RPM`, edição Page 15 em `2025.01.6` e `NaN` ⇒ `sanitize_ai_advisory()` bloqueia `burn`, clampa VE em `±8%`, clampa Ign em `[-4°,+1°]` e `<= 28°`, rejeita VVT/Page 15/NaN; timeout/HTTP 500 faz fallback limpo para `offline_expert` sem vazar `api_key` em nenhum campo/log; URL `file://` rejeitada (`400`); `GET /api/ai-tuner/config` nunca expõe `api_key`. |
| **C1-T14** | Todos | **Regressão completa Gates 1, 2, 3 e 4 + suíte W1–W12 + teste de 72k amostras (memória limitada incluindo `missions`)**: 100% verde. |

### Bancada (obrigatória antes de rua)
Com ECU real + Ardu-Stim em bancada: validar transições Setor 0 (KOEO sensores) → Setor 1 (aquecimento simulado) → Setor 2 (lenta 800 RPM) → Setor 4 (EGO PID) em Mode 2; confirmar HTTP `409` em Page 15 se firmware `2025.01.6`, rollback limpo em desconexão de cabo USB durante escrita, e funcionamento do AI Tuner Brain com Wi-Fi desligado (`provider="offline"`).

---

## 10. Fora de Escopo
- Atualização do painel web (`copilot/static/index.html`) para renderizar HUD de 7 Setores, barra de `Sync Score`/Streak, alertas críticos 103°C e drawer do AI Tuner Brain → **Onda C2 (Frontend)**.
- Qualquer alteração em firmware C/C++, `.ini`, `speeduino_protocol.py` ou `serial_tcp_proxy.py` (já fechados em W1–W12).
