#!/usr/bin/env bash
# tools/benchmark_mac.command
# Coletor SOMENTE-LEITURA de desempenho para Mac (sem sudo).
# Amostra CPU do Java (TunerStudio / M52 Co-Pilot), CPU do WindowServer,
# limite termico (pmset -g therm), consumo de bateria (ioreg AppleSmartBattery)
# e captura linhas novas de [PERF]/[DROP]/[RECONNECT] e "Data Log write time".
#
# Uso:
#   ./tools/benchmark_mac.command [DURACAO_SEGUNDOS]
# Padrao: 300 segundos (5 minutos).

set -u
export LC_ALL=C

DURATION="${1:-300}"
if ! [[ "$DURATION" =~ ^[0-9]+$ ]] || [ "$DURATION" -lt 10 ]; then
  echo "Uso: $0 [DURACAO_SEGUNDOS >= 10] (padrao: 300)"
  exit 2
fi

INTERVAL=5
STAMP="$(date +%Y%m%d_%H%M%S)"
OUT_DIR="${M52_BENCH_OUT_DIR:-$HOME/Desktop}"
mkdir -p "$OUT_DIR"
CSV_PATH="$OUT_DIR/m52_bench_${STAMP}.csv"
SUMMARY_PATH="$OUT_DIR/m52_bench_${STAMP}_resumo.txt"

COPILOT_LOG="$HOME/.m52copilot/copilot_session.log"
TS_DEBUG_CANDIDATES=(
  "$HOME/TunerStudioProjects/TunerStudioAppDebug.txt"
  "$HOME/.efiAnalytics/TunerStudio/TunerStudioAppDebug.txt"
)
# Inclui TunerStudioAppDebug.txt dentro de subpastas de projeto (se existir)
if [ -d "$HOME/TunerStudioProjects" ]; then
  while IFS= read -r -d '' f; do
    TS_DEBUG_CANDIDATES+=("$f")
  done < <(find "$HOME/TunerStudioProjects" -maxdepth 2 -name "TunerStudioAppDebug.txt" -print0 2>/dev/null)
fi

line_count() {
  if [ -f "$1" ]; then
    wc -l < "$1" | tr -d '[:space:]'
  else
    echo "0"
  fi
}

COPILOT_START_LINES="$(line_count "$COPILOT_LOG")"
TS_DEBUG_FILES=()
TS_DEBUG_START=()
for f in "${TS_DEBUG_CANDIDATES[@]}"; do
  [ -f "$f" ] || continue
  # Deduplica
  dup=0
  for existing in "${TS_DEBUG_FILES[@]+"${TS_DEBUG_FILES[@]}"}"; do
    [ "$existing" = "$f" ] && dup=1 && break
  done
  [ "$dup" -eq 1 ] && continue
  TS_DEBUG_FILES+=("$f")
  TS_DEBUG_START+=("$(line_count "$f")")
done

get_ts_pid() {
  local pid=""
  if command -v ps >/dev/null 2>&1; then
    # Corresponde a TunerStudio_MS.app / TunerStudio MS / java TunerStudio/M52-CoPilot,
    # ignora benchmark_mac, grep, awk, caffeinate, tail e shells, e escolhe o maior RSS.
    pid="$(ps -axo pid=,rss=,command= | awk '
      {
        p = $1; r = $2;
        cmd = "";
        for (i = 3; i <= NF; i++) cmd = (cmd == "" ? $i : cmd " " $i);
        lc = tolower(cmd);
        exe = tolower($3);
        sub(/.*\//, "", exe);
        if (exe == "bash" || exe == "sh" || exe == "zsh" || exe == "grep" || exe == "awk" || exe == "caffeinate" || exe == "tail") next;
        if (lc ~ /benchmark_mac/) next;
        match_ts = (lc ~ /tunerstudio[ _]?ms/ || lc ~ /tunerstudio.*\.app\/contents\// || (exe ~ /^java/ && (lc ~ /tunerstudio/ || lc ~ /m52-copilot/)));
        if (match_ts && (!found || r + 0 > best_rss)) {
          best_rss = r + 0;
          best_pid = p;
          found = 1;
        }
      }
      END { if (found) print best_pid }
    ' || true)"
  fi
  echo "$pid"
}

get_ws_pid() {
  local pid=""
  if command -v pgrep >/dev/null 2>&1; then
    pid="$(pgrep -x WindowServer 2>/dev/null | head -n 1 || true)"
  fi
  echo "$pid"
}

sample_cpu_top() {
  local pid="$1"
  [ -n "$pid" ] || { echo ""; return; }
  if command -v top >/dev/null 2>&1; then
    # macOS top: 2 amostras (-l 2) para delta instantaneo; ignora linhas em branco finais
    local val
    val="$(top -l 2 -s 1 -pid "$pid" -stats cpu 2>/dev/null | awk 'NF{v=$1} END{print v}' | tr -d '[:space:]' || true)"
    if [[ "$val" =~ ^[0-9]+([.,][0-9]+)?$ ]]; then
      echo "${val/,/.}"
      return
    fi
  fi
  if command -v ps >/dev/null 2>&1; then
    ps -p "$pid" -o %cpu= 2>/dev/null | tr -d '[:space:]' | tr ',' '.' || true
    return
  fi
  echo ""
}

sample_therm_limit() {
  if command -v pmset >/dev/null 2>&1; then
    pmset -g therm 2>/dev/null | awk -F'=' '/CPU_Speed_Limit/ {gsub(/[[:space:]]/,"",$2); print $2; exit}' || true
  else
    echo ""
  fi
}

sample_battery() {
  # Retorna: fonte;amperagem_mA;tensao_mV;potencia_W
  if ! command -v ioreg >/dev/null 2>&1; then
    echo ";;;"
    return
  fi
  local raw src amp mv pw
  raw="$(ioreg -rw0 -c AppleSmartBattery 2>/dev/null || true)"
  if [ -z "$raw" ]; then
    echo ";;;"
    return
  fi
  # Ancorado apenas a propriedades de topo (fora de dicionarios aninhados como LegacyBatteryInfo/BatteryData)
  parse_top_prop() {
    local key="$1"
    printf '%s\n' "$raw" | awk -v k="$key" '
      BEGIN { depth = 0; seen_outer = 0; pat = "^[ |]*" "\"" k "\" = " }
      {
        if (!seen_outer && depth == 0 && $0 ~ /^[ |]*\{[[:space:]]*$/) {
          seen_outer = 1
          next
        }
        if (depth == 0 && $0 ~ pat) {
          val = $0
          sub(pat, "", val)
          gsub(/[[:space:]]/, "", val)
          print val
          exit
        }
        line = $0
        opens = gsub(/\{/, "{", line)
        closes = gsub(/\}/, "}", line)
        depth += opens - closes
        if (depth < 0) depth = 0
      }
    '
  }
  src="$(parse_top_prop "ExternalConnected")"
  if [ "$src" = "Yes" ]; then
    src="AC"
  elif [ "$src" = "No" ]; then
    src="BAT"
  else
    src=""
  fi
  amp="$(parse_top_prop "Amperage")"
  mv="$(parse_top_prop "Voltage")"
  if [[ "$amp" =~ ^[0-9]{19,}$ ]]; then
    if command -v bc >/dev/null 2>&1; then
      amp="$(printf '%s - 18446744073709551616\n' "$amp" | bc 2>/dev/null | tr -d '[:space:]' || true)"
    else
      amp=""
    fi
  fi
  if [[ "$amp" =~ ^-?[0-9]+$ ]] && [[ "$mv" =~ ^[0-9]+$ ]]; then
    pw="$(awk -v a="$amp" -v v="$mv" 'BEGIN{printf "%.2f", (a*v)/1000000.0}')"
  else
    pw=""
  fi
  echo "${src};${amp};${mv};${pw}"
}

echo "=== M52 Co-Pilot Benchmark Mac (somente leitura, sem sudo) ==="
echo "Duracao: ${DURATION}s | Intervalo: ${INTERVAL}s"
echo "CSV:     $CSV_PATH"
echo "Resumo:  $SUMMARY_PATH"
echo "Dica: mantenha a mesma tela, brilho e motor em lenta durante cada rodada."

echo "timestamp,elapsed_s,ts_pid,ts_cpu_pct,ws_cpu_pct,cpu_speed_limit_pct,power_src,amperage_mA,voltage_mV,power_W" > "$CSV_PATH"

START_EPOCH="$(date +%s)"
END_EPOCH=$((START_EPOCH + DURATION))
SAMPLES=0

while true; do
  NOW_EPOCH="$(date +%s)"
  ELAPSED=$((NOW_EPOCH - START_EPOCH))
  TS_STR="$(date '+%Y-%m-%d %H:%M:%S')"
  TS_PID="$(get_ts_pid)"
  WS_PID="$(get_ws_pid)"
  TS_CPU="$(sample_cpu_top "$TS_PID")"
  WS_CPU="$(sample_cpu_top "$WS_PID")"
  THERM="$(sample_therm_limit)"
  BATT="$(sample_battery)"
  PWR_SRC="${BATT%%;*}"; REST="${BATT#*;}"
  AMP_MA="${REST%%;*}"; REST="${REST#*;}"
  VOLT_MV="${REST%%;*}"
  PWR_W="${REST#*;}"

  echo "${TS_STR},${ELAPSED},${TS_PID},${TS_CPU},${WS_CPU},${THERM},${PWR_SRC},${AMP_MA},${VOLT_MV},${PWR_W}" >> "$CSV_PATH"
  SAMPLES=$((SAMPLES + 1))

  if [ "$NOW_EPOCH" -ge "$END_EPOCH" ]; then
    break
  fi
  REM=$((END_EPOCH - NOW_EPOCH))
  LOOP_END_EPOCH="$(date +%s)"
  LOOP_SPENT=$((LOOP_END_EPOCH - NOW_EPOCH))
  SLEEP_S=$((INTERVAL - LOOP_SPENT))
  [ "$SLEEP_S" -lt 1 ] && SLEEP_S=1
  [ "$REM" -lt "$SLEEP_S" ] && SLEEP_S="$REM"
  sleep "$SLEEP_S"
done

{
  echo "=== RESUMO BENCHMARK M52 MAC (${STAMP}) ==="
  echo "Duracao: ${DURATION}s | Amostras: ${SAMPLES} | Intervalo: ${INTERVAL}s"
  command -v sw_vers >/dev/null 2>&1 && sw_vers
  command -v sysctl >/dev/null 2>&1 && sysctl -n hw.model machdep.cpu.brand_string 2>/dev/null || true
  echo "CSV: $CSV_PATH"
  echo ""
  echo "--- Estatisticas CPU / Termico / Bateria ---"
  awk -F',' '
    NR == 1 { next }
    {
      if ($4 != "") { n_ts++; s_ts += $4; if (!h_ts || $4 > max_ts) max_ts = $4; h_ts = 1 }
      if ($5 != "") { n_ws++; s_ws += $5; if (!h_ws || $5 > max_ws) max_ws = $5; h_ws = 1 }
      if ($6 != "") { n_th++; s_th += $6; if (!h_th || $6 < min_th) min_th = $6; h_th = 1 }
      if ($10 != "") { n_pw++; s_pw += $10; if ($10 < 0) d_pw += -$10; }
    }
    END {
      if (n_ts) printf "TunerStudio Java CPU%%: media %.2f%% | pico %.2f%% (n=%d)\n", s_ts/n_ts, max_ts, n_ts;
      else print "TunerStudio Java CPU%: processo nao encontrado durante a coleta.";
      if (n_ws) printf "WindowServer CPU%%:     media %.2f%% | pico %.2f%% (n=%d)\n", s_ws/n_ws, max_ws, n_ws;
      else print "WindowServer CPU%: indisponivel.";
      if (n_th) printf "CPU_Speed_Limit%%:      media %.1f%% | minimo %.1f%% (n=%d)\n", s_th/n_th, min_th, n_th;
      else print "CPU_Speed_Limit%: indisponivel (pmset -g therm sem leitura).";
      if (n_pw) printf "Potencia bateria (W):  media %.2f W (n=%d; negativo = descarga)\n", s_pw/n_pw, n_pw;
      else print "Potencia bateria (W): indisponivel (ioreg AppleSmartBattery).";
    }
  ' "$CSV_PATH"

  echo ""
  echo "--- Novas linhas [PERF] / [DROP] / [RECONNECT] em copilot_session.log ---"
  if [ -f "$COPILOT_LOG" ]; then
    START_PLUS=$((COPILOT_START_LINES + 1))
    NEW_EVENTS="$(sed -n "${START_PLUS},\$p" "$COPILOT_LOG" | grep -E '\[PERF\]|\[DROP\]|\[RECONNECT\]' || true)"
    if [ -n "$NEW_EVENTS" ]; then
      printf '%s\n' "$NEW_EVENTS"
    else
      echo "(Nenhuma linha nova de [PERF]/[DROP]/[RECONNECT] nesta janela. Obs.: v2.3.1 nao emite [PERF].)"
    fi
  else
    echo "(Arquivo nao encontrado: $COPILOT_LOG)"
  fi

  echo ""
  echo "--- Novos avisos 'Data Log write time' em TunerStudioAppDebug.txt ---"
  FOUND_WARN=0
  IDX=0
  for f in "${TS_DEBUG_FILES[@]+"${TS_DEBUG_FILES[@]}"}"; do
    S_LINES="${TS_DEBUG_START[$IDX]}"
    START_PLUS=$((S_LINES + 1))
    WARNS="$(sed -n "${START_PLUS},\$p" "$f" | grep -i 'Data Log write time' || true)"
    if [ -n "$WARNS" ]; then
      FOUND_WARN=1
      echo "Arquivo: $f"
      printf '%s\n' "$WARNS"
    fi
    IDX=$((IDX + 1))
  done
  if [ "${#TS_DEBUG_FILES[@]}" -eq 0 ]; then
    echo "(Nenhum TunerStudioAppDebug.txt encontrado em ~/TunerStudioProjects ou ~/.efiAnalytics/TunerStudio.)"
  elif [ "$FOUND_WARN" -eq 0 ]; then
    echo "(Zero novos avisos 'Data Log write time' nesta janela.)"
  fi
} > "$SUMMARY_PATH"

echo ""
cat "$SUMMARY_PATH"
