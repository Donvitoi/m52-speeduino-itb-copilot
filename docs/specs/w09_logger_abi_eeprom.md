# Spec — `w09_logger_abi_eeprom` (Onda 9/21, branch `feat/m52-20wave-safety-hardening`)

**Autor:** `architect` · **PRODUCTION_CODE_CHANGE: YES** (`speeduino-m52-adv/speeduino/logger.cpp`, `comms.cpp`; doc `tunerstudio/m52_advanced_ini_snippet.ini`; **nenhuma** mudança de ABI, `globals.h`, `.ini` ou `m52_advanced.*`)
**Base:** HEAD `6937fb6` (Onda 8). Invariantes das Ondas 1–8 continuam obrigatórios.

---

## 1. Inventário de ABI (verificado no HEAD)

| Item | Firmware | `.ini` (`dist` ≡ `reference`, `cmp` idêntico) | Co-Pilot | Status |
|---|---|---|---|---|
| LiveData | `LOG_ENTRY_SIZE 134` sob `M52_ADV_FORK` (`logger.h:15–19`) | `ochBlockSize = 134` (L5502) | `_och_length = 134`, fallback 130 em `RANGE_ERR` (`speeduino_protocol.py:461, 550`) | ✔ |
| Canal 130 | `m52State.itbLoad` | `m52ItbLoad U08 %` | `buf[130]` | ✔ |
| Canal 131 | `(byte)(chargeTempC + 40)`; `chargeTempC ∈ [-40,150]` ⇒ `0..190` sem wrap | `m52ChargeTemp U08, −40` | `buf[131] − 40` | ✔ |
| Canal 132 | `(byte)xtauLastCorrPct` (`int8`) | `m52XTauCorrPct S08` | `<b` | ✔ |
| Canal 133 | `m52State.statusFlags` (bits 0..6; bit 6 = `EGO_HILOAD`, Onda 7) | `m52StatusFlags U08` (inteiro) | inteiro repassado | ✔ |
| freeRAM | canal 28/29 U16; Onda 8: high-water mark | `freeRAM U16, 28` | `free_ram_bytes`, trava de Burn ≥ 250 B | ⚠ ver G1 |
| Page 15 | `config15` = 176 B, `static_assert` (`speeduino.ino:68`); página TS = `boostvvtTable2` (80 B) + `config15` ⇒ página 256 B (`pages.cpp:27, 406`); `m52AdvFlags` na offset de página **106** = offset 26 do struct | `page = 15`, offsets 106..199 + `Unused15_200_255[56]` | `M52Page15Config` offsets 0..93 relativos a 106 | ✔ (Gate 2) |
| Snippet | — | todas as linhas não-comentário de `tunerstudio/m52_advanced_ini_snippet.ini` existem verbatim no `dist` (verificado) | — | ✔ (template de OutputChannels desatualizado, só comentário — G3) |

**Corridas nos canais 130..133:** campos de 1 byte de `m52State`, escritos apenas no loop principal e lidos em `getTSLogEntry()` no mesmo contexto ⇒ **sem torn read/race** (nenhuma ISR escreve `m52State`).

## 2. Achados

| ID | Local | Sev. | Achado |
|---|---|---|---|
| **G1** | `logger.cpp` cases 28/29 | Média | Cada pacote LiveData chama `freeRam()` **duas vezes** (case 28 e case 29). Com o high-water mark da Onda 8 isso custa ~0,85 ms/pacote (2 varreduras de ~0,42 ms, `sil-eng` #106) e permite **leitura rasgada**: se a marca cair através de uma fronteira de 256 entre as duas varreduras (p.ex. 256 → 255), o par enviado vira `low(256)=0x00` + `high(255)=0x00` = **0 B** ⇒ o Co-Pilot recusaria Burn falsamente (ou, no caso inverso, reportaria valor maior que o real). No caminho legado `'A'` (`comms_legacy.cpp:77` → `sendValues`), o pacote pode ser **fatiado entre loops** quando o buffer TX enche (`logItemsTransmitted`/`inProgressLength`), aumentando a janela. |
| **G2** | `comms.cpp:738–751` (`'r'` / `SEND_OUTPUT_CHANNELS`) | **Crítica (memória)** | `offset` e `length` vêm do host sem validação; `generateLiveValues()` escreve `serialPayload[x+1]` para `x < length`. No AVR `serialPayload` tem **264 B** (`SERIAL_BUFFER_SIZE = 256+7+1`, `board_avr2560.h:18`; `avr-nm`: `0x108`). Um quadro `'r'` com `length > 263` (válido no CRC32) **sobrescreve a `.bss` seguinte e a pilha** (até 65 535 bytes) ⇒ ECU em estado indefinido com o motor rodando (saídas de bobina/injetor travadas). Alcançável por qualquer host serial e, futuramente, pelo proxy TCP (Ondas 11–12). |
| G3 | `tunerstudio/m52_advanced_ini_snippet.ini` L184–196 | Baixa (doc) | Template comentado de `[OutputChannels]` ainda usa placeholders `N+0..N+3` e unidade `"C"`; o `.ini` real usa 130..133 e `"°C"`. Sem efeito em runtime, mas é a referência de quem integra. |
| N1 | Page 15 / EEPROM virgem | Info (auditado) | 0x00 ⇒ flags 0 ⇒ todos os módulos em bypass; 0xFF ⇒ assinatura `m52CfgInvalidOrErased()` (flags+fine+hyst = 0xFF) ⇒ bypass; corrupção parcial ⇒ cada módulo valida seus próprios bins/limites (Ondas 1–7: X-Tau, TPS, ITB estritamente crescente, CT, EGO, rev) e todos os valores são inteiros (não existe NaN). Detecção forte de corrupção exigiria CRC/magic persistido na Page 15 ⇒ **mudança de ABI**, fora de escopo (candidata a onda própria). EEPROM virgem em outras páginas ⇒ `resetConfigPages()` + BMW PnP (Onda 8). |
| N2 | `comms.cpp` outros comandos (`'p'`, `'M'`, calibração) | Info → **Onda 11** | Mesmo padrão de comprimentos vindos do host; auditar e limitar na onda do protocolo CRC32. |

---

## 3. Mudanças de código exatas — `avr-coder`

### 3.1 G1 — `logger.cpp` case 29 (L65–68)
```c
    case 29: 
#if defined(M52_ADV_FORK)
      // M52: reuse the value sampled in case 28 (one stack-watermark scan per packet, no torn low/high pair)
      statusValue = highByte(currentStatus.freeRAM);
#else
      currentStatus.freeRAM = freeRam();
      statusValue = highByte(currentStatus.freeRAM); 
#endif
      break;
```
Case 28 inalterado (continua amostrando). Requisições que começam em 29 recebem o high byte da última amostra (consistente com o low byte já enviado no pacote anterior).

### 3.2 G2 — `comms.cpp` `'r'` (L748–752)
```c
      if(cmd == SEND_OUTPUT_CHANNELS) //Send output channels command 0x30 is 48dec
      {
#if defined(M52_ADV_FORK)
        // M52: never let a host-supplied (offset,length) run past the live-data block or serialPayload.
        if ( ((uint32_t)offset + (uint32_t)length) > (uint32_t)LOG_ENTRY_SIZE )
        {
          sendReturnCodeMsg(SERIAL_RC_RANGE_ERR);
        }
        else
#endif
        {
          generateLiveValues(offset, length);
          sendSerialPayloadNonBlocking(length + 1U);
        }
      }
```
E, no escopo de arquivo de `comms.cpp` (após a declaração de `serialPayload`, L102):
```c
#if defined(M52_ADV_FORK)
static_assert((LOG_ENTRY_SIZE + 1U) <= SERIAL_BUFFER_SIZE, "live-data block must fit serialPayload");
#endif
```
Notas: TS (`ochGetCommand "r…%2o%2c"`) e o Co-Pilot (`offset 0, length 134`) sempre pedem dentro de `0..134` ⇒ sem mudança funcional; `length = 0` continua válido (só o RC). `SERIAL_RC_RANGE_ERR` é o mesmo código que o Co-Pilot já trata.

### 3.3 G3 — `tunerstudio/m52_advanced_ini_snippet.ini` (somente comentários L184–196)
Substituir o template por valores concretos idênticos ao `.ini`:
```
;   ochBlockSize     =  134
;   m52ItbLoad        = scalar,   U08,   130, "%",     1.000,   0.000
;   m52ChargeTemp     = scalar,   U08,   131, "°C",    1.000, -40.000   ; firmware sends (chargeTempC + 40)
;   m52XTauCorrPct    = scalar,   S08,   132, "%",     1.000,   0.000
;   m52StatusFlags    = scalar,   U08,   133, "bits",  1.000,   0.000   ; bit0 AN zone, bit1 TPS fault, bit2 X-Tau, bit3 EGO wait, bit4 ITB ign, bit5 rev latch, bit6 EGO hi-load
```
(Linhas não-comentário do snippet permanecem idênticas.)

### 3.4 Não tocar
`logger.h`, canais 130..133, `globals.h`/`config15`, `.ini` (`dist`/`reference`), `pages.cpp`, `copilot/`, `m52_advanced.*`, comandos seriais além de `'r'/0x30` (Onda 11).

---

## 4. Invariantes

- **W9-I1** `LOG_ENTRY_SIZE == ochBlockSize == 134`; canais 130..133 com tipos/escala da §1; `dist` ≡ `reference` byte a byte; toda linha não-comentário do snippet existe verbatim no `.ini`.
- **W9-I2** Um pacote LiveData executa **no máximo uma** varredura `freeRam()`; bytes 28/29 vêm sempre do mesmo valor `currentStatus.freeRAM`.
- **W9-I3** Nenhum comando `'r'/0x30` escreve fora de `serialPayload[0..LOG_ENTRY_SIZE]`; `offset + length > 134` ⇒ `SERIAL_RC_RANGE_ERR` sem efeitos colaterais.
- **W9-I4** `config15` = 176 B, `m52_adv_config_t` = 94 B em offset de página 106..199, `m52State` = 22 B; EEPROM 0x00/0xFF ⇒ bypass de todos os módulos.
- **W9-I5** SRAM Δ 0 B, zero float, espelhos `firmware/` ≡ `speeduino-m52-adv/speeduino/` (inalterados nesta onda).

## 5. Orçamento

SRAM **0 B**; Flash +20…+60 B; LiveData: −1 varredura (−~0,42 ms/pacote); ABI 0.

---

## 6. Testes obrigatórios — `sil-eng` (lista fechada)

### 6.1 Host `tests/test_m52_advanced.cpp` (Gate 3)
| ID | Critério |
|---|---|
| W9-T1 | Guarda de texto: `logger.cpp` case 29 sob `M52_ADV_FORK` **não** chama `freeRam()` e usa `highByte(currentStatus.freeRAM)`; case 28 chama `freeRam()` exatamente uma vez; ramo upstream no `#else` |
| W9-T2 | Modelo host do par 28/29 com `freeRam()` decrescente atravessando 256→255 entre as chamadas: par reconstruído == valor amostrado no case 28 (nunca 0 nem > amostra) |
| W9-T3 | Guarda de texto do bloco G2 e do `static_assert`; modelo host de `generateLiveValues` com buffer de 264 B + canário: para `(offset,length)` ∈ {(0,0),(0,134),(133,1),(134,0),(0,135),(1,134),(0,263),(0,264),(0,65535),(65535,1),(65535,65535)} ⇒ aceitos só se `offset+length ≤ 134`; rejeitados retornam `0x84`; canário intacto em todos os casos |
| W9-T4 | Paridade: `cmp dist/speeduino_m52_adv.ini speeduino-m52-adv/reference/speeduino_m52_adv.ini`; snippet ⊂ `.ini` (linhas não-comentário, normalizando espaços); template comentado da §3.3 bate com as linhas reais do `.ini` (offset/tipo/escala) |
| W9-T5 | EEPROM cold boot: `m52_adv_config_t` preenchido com 0x00, 0xFF, 0xFF parcial (flags 0xFF + resto válido), e 1 000 padrões aleatórios ⇒ todas as funções `m52*` (TPS, ITB, CT, X-Tau/hook, EGO, rev) retornam dentro dos clamps documentados, sem UB; 0x00/0xFF ⇒ bypass exato |
| W9-T6 | Regressão Ondas 1–8 verde |

### 6.2 Gate 2 (`scripts/gates/gate2_ini_struct_sync.py`) — **@red-team audita**
- **W9-T7** Acrescentar verificação: toda linha não-comentário de `tunerstudio/m52_advanced_ini_snippet.ini` presente verbatim (espaços normalizados) em `dist/speeduino_m52_adv.ini`. Nenhum check existente pode ser afrouxado.

### 6.3 Gates / bancada
Gates 1–4 PASS (Δ SRAM 0). Bancada (TunerStudio + Co-Pilot): gauges 130..133 e `freeRAM` atualizando; enviar via script serial um quadro CRC32 `'r'` com `length = 600` ⇒ ECU responde `0x84` e continua sincronizada (Ardu-Stim girando, sem perda de sync nem reset — `secl` não zera).

---

## 7. Fora de escopo
- N1: CRC/magic de Page 15 (exige ABI) → onda dedicada se aprovada pelo coordinator.
- N2: limites de comprimento nos demais comandos seriais → Onda 11 (`w11_speeduino_crc32_protocol`).
