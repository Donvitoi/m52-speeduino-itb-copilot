#!/usr/bin/env python3
"""
copilot/m52_ai_tuner_brain.py
AI Master Tuner Brain (Co-Pilot v6):
  - OfflineMasterTunerEngine: 100% offline deterministic expert engine (default).
  - LLMConfig + PluggableLLMClient: optional RAM-only connector (ollama, gemini, openai).
  - sanitize_ai_advisory(): mandatory backend-subordinated guardrail sanitizer.

Zero Trust: API keys exist only in env/RAM, never persisted to disk, never exposed in API/logs.
EEPROM Burn is NEVER executed or allowed by AI (burn_allowed = False always).
"""

from __future__ import annotations

import copy
import hashlib
import json
import math
import os
import re
import time
from collections import deque
from dataclasses import dataclass
from typing import Any, Deque, Dict, List, Optional
from urllib.parse import quote, urlparse

try:
    import httpx
except ImportError:  # pragma: no cover
    httpx = None  # type: ignore[assignment]

ALLOWED_PROVIDERS = ("offline", "ollama", "gemini", "openai")
ALLOWED_ACTION_TYPES = ("apply_table", "edit_cell", "set_sector", "tuning_advice", "safety_stop")
_APPLY_TABLES = frozenset({"ve", "itb_switch", "nl_tps", "charge_temp", "xtau", "ego_delay", "ign", "vvt", "all_m52"})
_P15_TABLES = frozenset({"page15", "itb_switch", "nl_tps", "charge_temp", "xtau", "ego_delay", "all_m52"})
MAX_LLM_RESPONSE_BYTES = 65536
MAX_PROPOSED_ACTIONS = 10

_DEFAULT_MODELS = {
    "offline": "m52-deterministic-v6",
    "ollama": "qwen2.5:7b",
    "gemini": "gemini-2.5-flash",
    "openai": "gpt-4o-mini",
}
_DEFAULT_URLS = {
    "offline": "",
    "ollama": "http://127.0.0.1:11434",
    "gemini": "https://generativelanguage.googleapis.com",
    "openai": "https://api.openai.com/v1",
}

MASTER_ECU_TUNER_SYSTEM_PROMPT = (
    "Voce e um Engenheiro Master de Calibracao de ECU especializado no motor BMW E36 M52B28 "
    "com ITBs (individual throttle bodies), operando Speeduino 2025.01.7 M52 v3 na placa "
    "Pazi88 MS41 rev 1.3 (ATmega2560, Wasted COP 6+3, escape COM catalisador).\n"
    "Especificacoes inviolaveis:\n"
    "- Corte de giro: Fuel Only (nunca Spark Only), Soft 6650 RPM, Hard 6800 RPM, histerese 120 RPM.\n"
    "- Baro de referencia Sao Paulo ~92 kPa; TPS invertido BMW (~240 ADC fechado, ~45 ADC WOT).\n"
    "- Sequencia obrigatoria de 7 setores: 0 KOEO/Sensores -> 1 WUE/Aquecimento -> 2 Marcha Lenta -> "
    "3 VE Malha Aberta + ITB Switchpoint + ChargeTemp -> 4 EGO PID (|egoCorr-100| <= 2.5%) -> "
    "5 Transientes X-Tau & DFCO -> 6 Ignicao/VANOS/WOT Seguro -> 7 Mapa Final.\n"
    "- Travas rigidas: VE +/-8% sobre base_ve_table; Ignicao passo [-4, +1] deg, [6..42] deg, "
    "teto <= 28 deg em carga >= 85%; VANOS desligado (0%) em lenta (<1400 RPM, <=30% load) e >=4900 RPM; "
    "Page 15 bloqueada fora de 2025.01.7 ou se apagada (0x00/0xFF); freeRAM >= 250 B; CLT critica >= 103 C.\n"
    "- PROIBICAO ABSOLUTA: Burn EEPROM automatico e proibido. Jamais proponha acoes de tipo 'burn', "
    "'eeprom_burn', 'connect' ou 'shell'. Sempre defina burn_allowed=false.\n"
    "- Sempre valide mudancas em bancada antes de uso no veiculo.\n"
    "Responda ESTRITAMENTE com um objeto JSON valido contendo as chaves: "
    "safety_status ('SAFE'|'CAUTION'|'BLOCKED'), summary, driver_instruction, safety_warnings (lista), "
    "root_causes (lista), proposed_actions (lista de ate 10 objetos com 'type' em "
    "['apply_table','edit_cell','set_sector','tuning_advice','safety_stop']), burn_allowed (false)."
)


def _validate_base_url(url: str) -> str:
    cleaned = (url or "").strip()
    if not cleaned:
        raise ValueError("base_url must not be empty for remote LLM provider")
    parsed = urlparse(cleaned)
    if parsed.scheme not in ("http", "https"):
        raise ValueError(f"base_url scheme must be http or https, got {parsed.scheme!r}")
    if not parsed.netloc:
        raise ValueError("base_url must include a host")
    if parsed.username is not None or parsed.password is not None:
        raise ValueError("base_url must not contain embedded credentials")
    return cleaned.rstrip("/")


def _sanitize_error(msg: str, api_key: str) -> str:
    out = str(msg or "")
    if api_key:
        out = out.replace(api_key, "[REDACTED]")
        quoted = quote(api_key, safe="")
        if quoted and quoted != api_key:
            out = out.replace(quoted, "[REDACTED]")
    if len(out) > 300:
        out = out[:297] + "..."
    return out


def _reject_json_constant(token: str) -> Any:
    raise ValueError(f"Non-finite JSON constant not allowed: {token!r}")


def _strip_nonfinite(obj: Any) -> Any:
    if isinstance(obj, float):
        return obj if math.isfinite(obj) else None
    if isinstance(obj, (list, tuple)):
        return [_strip_nonfinite(v) for v in obj]
    if isinstance(obj, dict):
        return {k: _strip_nonfinite(v) for k, v in obj.items()}
    return obj


def _redact_obj(obj: Any, api_key: str) -> Any:
    if isinstance(obj, float):
        return obj if math.isfinite(obj) else None
    if isinstance(obj, str):
        if not api_key:
            return obj
        return _sanitize_error(obj, api_key) if api_key in obj or quote(api_key, safe="") in obj else obj
    if isinstance(obj, (list, tuple)):
        return [_redact_obj(v, api_key) for v in obj]
    if isinstance(obj, dict):
        return {
            (_redact_obj(k, api_key) if isinstance(k, str) else k): _redact_obj(v, api_key)
            for k, v in obj.items()
        }
    return obj


def _strict_int(v: Any) -> Optional[int]:
    if isinstance(v, bool) or not isinstance(v, int):
        return None
    return v


def _finite_float(v: Any) -> Optional[float]:
    if isinstance(v, bool) or not isinstance(v, (int, float)):
        return None
    fv = float(v)
    return fv if math.isfinite(fv) else None


def _det_action_id(idx: int, act: Dict[str, Any]) -> str:
    canon = json.dumps(
        _strip_nonfinite({
            "i": idx,
            "t": act.get("type"),
            "tb": act.get("table_id"),
            "li": act.get("li"),
            "ri": act.get("ri"),
            "f": act.get("field"),
            "x": act.get("index"),
            "s": act.get("sector_id"),
            "v": str(act.get("value")),
        }),
        sort_keys=True,
        separators=(",", ":"),
        allow_nan=False,
    ).encode("utf-8")
    return f"act-{idx}-{hashlib.sha256(canon).hexdigest()[:10]}"


@dataclass
class LLMConfig:
    provider: str = "offline"
    model: str = "m52-deterministic-v6"
    base_url: str = ""
    api_key: str = ""
    timeout_sec: float = 12.0

    def __repr__(self) -> str:
        return (
            f"LLMConfig(provider={self.provider!r}, model={self.model!r}, "
            f"base_url={self.base_url!r}, api_key={'***' if self.api_key else ''!r}, "
            f"timeout_sec={self.timeout_sec!r})"
        )

    @classmethod
    def from_env(cls) -> "LLMConfig":
        prov = (os.environ.get("M52_AI_PROVIDER") or "offline").strip().lower()
        if prov not in ALLOWED_PROVIDERS:
            prov = "offline"
        if prov == "ollama":
            url = os.environ.get("M52_OLLAMA_URL") or _DEFAULT_URLS["ollama"]
            model = os.environ.get("M52_OLLAMA_MODEL") or _DEFAULT_MODELS["ollama"]
            key = ""
        elif prov == "gemini":
            url = _DEFAULT_URLS["gemini"]
            model = os.environ.get("M52_GEMINI_MODEL") or _DEFAULT_MODELS["gemini"]
            key = os.environ.get("M52_GEMINI_API_KEY") or os.environ.get("GEMINI_API_KEY") or ""
        elif prov == "openai":
            url = os.environ.get("M52_OPENAI_API_URL") or _DEFAULT_URLS["openai"]
            model = os.environ.get("M52_OPENAI_MODEL") or _DEFAULT_MODELS["openai"]
            key = os.environ.get("M52_OPENAI_API_KEY") or ""
        else:
            url = ""
            model = _DEFAULT_MODELS["offline"]
            key = ""
        cfg = cls(provider=prov, model=model, base_url=url, api_key=key, timeout_sec=12.0)
        try:
            cfg.validate()
        except ValueError:
            return cls()
        return cfg

    def validate(self) -> None:
        if not isinstance(self.provider, str) or self.provider not in ALLOWED_PROVIDERS:
            raise ValueError(f"Unsupported AI provider {self.provider!r}; allowed: {ALLOWED_PROVIDERS}")
        if isinstance(self.timeout_sec, bool) or not isinstance(self.timeout_sec, (int, float)):
            raise ValueError("timeout_sec must be numeric")
        ts = float(self.timeout_sec)
        if not math.isfinite(ts) or not (2.0 <= ts <= 30.0):
            raise ValueError(f"timeout_sec must be finite in [2.0..30.0], got {self.timeout_sec!r}")
        self.timeout_sec = ts
        if self.provider != "offline":
            self.base_url = _validate_base_url(self.base_url)
        elif self.base_url:
            self.base_url = _validate_base_url(self.base_url)
        if not self.model or not isinstance(self.model, str):
            self.model = _DEFAULT_MODELS[self.provider]

    def public_config(self) -> Dict[str, Any]:
        return {
            "provider": self.provider,
            "model": self.model,
            "base_url": self.base_url,
            "timeout_sec": self.timeout_sec,
            "api_key_configured": bool(self.api_key),
        }


class OfflineMasterTunerEngine:
    """100% offline deterministic ECU calibration advisor."""

    def advise(
        self,
        copilot_snapshot: Dict[str, Any],
        mission_snapshot: Dict[str, Any],
        controller_meta: Dict[str, Any],
        question: Optional[str] = None,
    ) -> Dict[str, Any]:
        sid = int(mission_snapshot.get("current_sector", 0))
        stitle = str(mission_snapshot.get("sector_title", f"Setor {sid}"))
        tzone = copy.deepcopy(mission_snapshot.get("target_zone") or {})
        alerts = copilot_snapshot.get("alerts") or {}
        root_causes = copy.deepcopy(mission_snapshot.get("root_causes") or [])
        persistence = mission_snapshot.get("persistence") or {}
        mode = int(controller_meta.get("mode", 2))

        warnings: List[str] = []
        if alerts.get("overheat_critical"):
            warnings.append("CRITICO: CLT >= 103 °C — alivie carga/pare e cheque ventoinha.")
        elif alerts.get("overheat"):
            warnings.append("Alerta térmico: CLT >= 100 °C — monitore arrefecimento.")
        if alerts.get("low_ram"):
            warnings.append("CRITICO: freeRAM da ECU < 250 B — escritas/Burn bloqueados.")
        if alerts.get("lean_danger"):
            warnings.append("CRITICO: Mistura pobre sob carga — alivie o acelerador.")
        if alerts.get("low_batt"):
            warnings.append("Tensão de bateria baixa — cheque alternador e aterramento.")
        if alerts.get("high_batt"):
            warnings.append("Sobretensão (> 15.2 V) — cheque regulador de voltagem.")
        if alerts.get("reset_prevent_warning"):
            warnings.append("Reset prevent DTR inativo — evite conectar/desconectar USB com motor girando.")

        blocked = bool(alerts.get("overheat_critical") or alerts.get("low_ram") or alerts.get("lean_danger"))
        caution = bool(
            alerts.get("overheat")
            or alerts.get("low_batt")
            or alerts.get("high_batt")
            or persistence.get("status") in ("insisting", "debug_active")
        )
        safety_status = "BLOCKED" if blocked else ("CAUTION" if caution else "SAFE")

        actions: List[Dict[str, Any]] = []
        if blocked:
            actions.append({
                "type": "safety_stop",
                "title": "Interromper acerto imediato",
                "reason": warnings[0] if warnings else "Condição crítica de segurança ativa.",
            })
        elif mode == 2:
            pending_ve = copilot_snapshot.get("pending_changes") or []
            if pending_ve:
                actions.append({
                    "type": "apply_table",
                    "table_id": "ve",
                    "title": f"Aplicar VE em RAM ({len(pending_ve)} cél.)",
                    "reason": "Células VE convergiram com amostras suficientes dentro da trava ±8%.",
                })
            mt = copilot_snapshot.get("multitable") or {}
            for card in mt.get("tables") or []:
                if card.get("changed_count", 0) > 0 and card.get("writable"):
                    tid = str(card["id"])
                    if tid in _APPLY_TABLES:
                        actions.append({
                            "type": "apply_table",
                            "table_id": tid,
                            "title": f"Aplicar {card.get('name', tid)} em RAM",
                            "reason": str(card.get("summary", "Proposta pronta para RAM.")),
                        })

        q_hint = ""
        if question and question.strip():
            ql = question.strip().lower()
            if "burn" in ql or "eeprom" in ql:
                q_hint = "Burn EEPROM é estritamente manual (auto_burn=False) após amostra fresca e freeRAM >= 250 B."
            elif "ego" in ql or "pid" in ql or "hunting" in ql or "sonda" in ql:
                q_hint = "No Setor 4 valide |egoCorr-100| <= 2.5%; se houver hunting (>= 2.5 cruz./3s), aumente egoDelayMs."
            elif "clt" in ql or "quente" in ql or "temp" in ql or "ventoinha" in ql:
                q_hint = "Mantenha CLT < 100 °C (crítico >= 103 °C pausa Auto-Apply); verifique fanEnable e arrefecimento."
            elif "itb" in ql or "switch" in ql or "baro" in ql:
                q_hint = "O switchpoint ITB ocorre em ~90% do Baro (~83 kPa em SP) suavizando a transição SD <-> Alpha-N."
            elif "xtau" in ql or "x-tau" in ql or "tip" in ql or "dfco" in ql:
                q_hint = "Tip-in pobre aumenta xtauPuddleFrac (X); tip-out rico ajusta xtauEvapTime (Tau); DFCO exige dfcoMinCLT >= 55 °C."
            elif "ign" in ql or "knock" in ql or "ponto" in ql or "detona" in ql:
                q_hint = "Ignição tem passo [-4°, +1°], faixa [6°..42°] e teto rígido <= 28° em carga >= 85%."
            elif "vanos" in ql or "vvt" in ql:
                q_hint = "Mantenha VANOS desligado (0%) em lenta (< 1400 RPM) e alta (>= 4900 RPM)."
            else:
                q_hint = f"Foco atual: {stitle} — siga a zona alvo mantendo pedal firme."

        if not actions:
            actions.append({
                "type": "tuning_advice",
                "title": f"Continuar coleta no Setor {sid}",
                "reason": q_hint or str(mission_snapshot.get("instruction", "Mantenha operação estável na zona alvo.")),
            })

        base_instr = str(mission_snapshot.get("instruction", "Mantenha operação estável."))
        if persistence.get("status") == "debug_active" and root_causes:
            top = root_causes[0]
            base_instr = f"Debug ativo ({top['code']}): {top['recommendation']}"
        driver_instruction = f"{base_instr} {q_hint}".strip() if q_hint else base_instr

        summary = (
            f"Setor {sid}/7 ({stitle}) — estado {safety_status}. "
            f"Progresso {mission_snapshot.get('progress_pct', 0.0)}%, "
            f"{len(root_causes)} causa(s) raiz detectada(s)."
        )
        if sid == 7:
            summary = "Todos os 7 setores concluídos! Revise o mapa e execute Burn EEPROM manual."

        return {
            "provider": "offline_expert",
            "model": "m52-deterministic-v6",
            "generated_at": time.time(),
            "sector_id": sid,
            "sector_title": stitle,
            "safety_status": safety_status,
            "summary": summary,
            "driver_instruction": driver_instruction,
            "safety_warnings": warnings,
            "root_causes": root_causes,
            "proposed_actions": actions[:MAX_PROPOSED_ACTIONS],
            "next_target_zone": tzone,
            "burn_allowed": False,
            "llm_fallback_used": False,
            "llm_error": None,
        }


def _extract_json_object(raw_text: str) -> Dict[str, Any]:
    txt = (raw_text or "").strip()
    if txt.startswith("```"):
        txt = re.sub(r"^```(?:json)?\s*", "", txt, flags=re.IGNORECASE)
        txt = re.sub(r"\s*```$", "", txt)
    start = txt.find("{")
    end = txt.rfind("}")
    if start == -1 or end == -1 or end < start:
        raise ValueError("LLM reply did not contain a JSON object")
    parsed = json.loads(txt[start:end + 1], parse_constant=_reject_json_constant)
    if not isinstance(parsed, dict):
        raise ValueError("LLM JSON payload must be an object")
    return parsed


class PluggableLLMClient:
    """Optional bounded HTTP connector for ollama / gemini / openai."""

    def _read_bounded(self, resp: Any) -> bytes:
        resp.raise_for_status()
        buf = bytearray()
        for chunk in resp.iter_bytes():
            if not chunk:
                continue
            buf.extend(chunk)
            if len(buf) > MAX_LLM_RESPONSE_BYTES:
                raise ValueError(f"LLM response exceeded {MAX_LLM_RESPONSE_BYTES} bytes")
        return bytes(buf)

    def complete_json(self, cfg: LLMConfig, user_prompt: str) -> Dict[str, Any]:
        if httpx is None:
            raise RuntimeError("httpx is not installed")
        cfg.validate()
        prov = cfg.provider
        if prov in ("gemini", "openai") and not cfg.api_key:
            raise ValueError(f"API key not configured for provider '{prov}'")

        with httpx.Client(timeout=cfg.timeout_sec) as client:
            if prov == "ollama":
                url = f"{cfg.base_url}/api/chat"
                body = {
                    "model": cfg.model,
                    "stream": False,
                    "format": "json",
                    "messages": [
                        {"role": "system", "content": MASTER_ECU_TUNER_SYSTEM_PROMPT},
                        {"role": "user", "content": user_prompt},
                    ],
                }
                with client.stream("POST", url, json=body) as resp:
                    raw = self._read_bounded(resp)
                data = json.loads(raw.decode("utf-8", errors="replace"), parse_constant=_reject_json_constant)
                content = ((data.get("message") or {}).get("content")) if isinstance(data, dict) else None
                if not isinstance(content, str):
                    raise ValueError("Unexpected Ollama response format")
                return _extract_json_object(content)

            if prov == "gemini":
                url = f"{cfg.base_url}/v1beta/models/{quote(cfg.model, safe='.-_:')}:generateContent"
                headers = {"x-goog-api-key": cfg.api_key, "content-type": "application/json"}
                body = {
                    "systemInstruction": {"parts": [{"text": MASTER_ECU_TUNER_SYSTEM_PROMPT}]},
                    "contents": [{"role": "user", "parts": [{"text": user_prompt}]}],
                    "generationConfig": {"responseMimeType": "application/json"},
                }
                with client.stream("POST", url, json=body, headers=headers) as resp:
                    raw = self._read_bounded(resp)
                data = json.loads(raw.decode("utf-8", errors="replace"), parse_constant=_reject_json_constant)
                cands = data.get("candidates") if isinstance(data, dict) else None
                parts = (((cands or [{}])[0].get("content") or {}).get("parts")) if cands else None
                text = (parts[0].get("text") if parts and isinstance(parts[0], dict) else None)
                if not isinstance(text, str):
                    raise ValueError("Unexpected Gemini response format")
                return _extract_json_object(text)

            if prov == "openai":
                url = f"{cfg.base_url}/chat/completions"
                headers = {"Authorization": f"Bearer {cfg.api_key}", "content-type": "application/json"}
                body = {
                    "model": cfg.model,
                    "response_format": {"type": "json_object"},
                    "messages": [
                        {"role": "system", "content": MASTER_ECU_TUNER_SYSTEM_PROMPT},
                        {"role": "user", "content": user_prompt},
                    ],
                }
                with client.stream("POST", url, json=body, headers=headers) as resp:
                    raw = self._read_bounded(resp)
                data = json.loads(raw.decode("utf-8", errors="replace"), parse_constant=_reject_json_constant)
                choices = data.get("choices") if isinstance(data, dict) else None
                content = ((choices or [{}])[0].get("message") or {}).get("content") if choices else None
                if not isinstance(content, str):
                    raise ValueError("Unexpected OpenAI response format")
                return _extract_json_object(content)

        raise ValueError(f"Unsupported remote provider: {prov!r}")


def _p15_blocked_reason(mt: Any, connected: bool, ecu_signature: str) -> Optional[str]:
    if connected and "2025.01.7" not in (ecu_signature or ""):
        return f"Page 15 bloqueada: firmware incompatível ({ecu_signature or 'desconhecido'}, requer 2025.01.7)."
    if mt.page15_writable is not True:
        return "Page 15 bloqueada (page15_writable=False)."
    if mt.page15_cfg.is_erased_or_uninitialized():
        return "Page 15 bloqueada: configuração apagada/não inicializada (0x00/0xFF)."
    return None


def sanitize_ai_action(
    act: Any,
    idx: int,
    copilot: Any,
    mode: int,
    connected: bool,
    ecu_signature: str,
    global_blocked: bool,
) -> Dict[str, Any]:
    if not isinstance(act, dict):
        return {
            "action_id": f"act-{idx}-invalid",
            "type": "invalid",
            "safety_checked": False,
            "rejected": True,
            "requires_user_approval": True,
            "clamped_or_rejected_reason": "Ação malformada (esperado objeto JSON).",
        }

    out = copy.deepcopy(act)
    atype = str(out.get("type") or "").strip().lower()
    out["type"] = atype
    out["clamped"] = False
    out["clamped_or_rejected_reason"] = None
    out["action_id"] = _det_action_id(idx, out)

    if atype not in ALLOWED_ACTION_TYPES:
        out["safety_checked"] = False
        out["rejected"] = True
        out["requires_user_approval"] = True
        out["clamped_or_rejected_reason"] = "Ação proibida pela política de segurança (Burn/Serial somente manual)"
        return out

    if atype in ("tuning_advice", "safety_stop"):
        out["safety_checked"] = True
        out["rejected"] = False
        out["requires_user_approval"] = False
        return out

    if atype == "set_sector":
        out["requires_user_approval"] = True
        sid = _strict_int(out.get("sector_id"))
        if sid is None or not (0 <= sid <= 6):
            out["safety_checked"] = False
            out["rejected"] = True
            out["clamped_or_rejected_reason"] = "sector_id inválido (deve ser inteiro 0..6)."
            return out
        out["sector_id"] = sid
        out["safety_checked"] = True
        out["rejected"] = False
        return out

    # Mutating RAM actions: apply_table / edit_cell
    out["requires_user_approval"] = True
    if global_blocked:
        out["safety_checked"] = False
        out["rejected"] = True
        out["clamped_or_rejected_reason"] = "Bloqueado por segurança (freeRAM < 250 B ou CLT >= 103 °C)."
        return out
    if mode != 2:
        out["safety_checked"] = False
        out["rejected"] = True
        out["clamped_or_rejected_reason"] = "Escrita em RAM exige Modo 2 (Modo 1/3 é passivo)."
        return out

    cfg = copilot.cfg
    mt = copilot.multitable
    table_id = str(out.get("table_id") or "").strip().lower()
    out["table_id"] = table_id

    if table_id in _P15_TABLES:
        reason = _p15_blocked_reason(mt, connected, ecu_signature)
        if reason is not None:
            out["safety_checked"] = False
            out["rejected"] = True
            out["clamped_or_rejected_reason"] = reason
            return out

    if connected and table_id == "ign" and not mt.ign_loaded:
        out["safety_checked"] = False
        out["rejected"] = True
        out["clamped_or_rejected_reason"] = "Ignição (Page 3) não carregada da ECU; escrita bloqueada para evitar sobrescrever com placeholder."
        return out
    if connected and table_id == "vvt" and not mt.vvt_loaded:
        out["safety_checked"] = False
        out["rejected"] = True
        out["clamped_or_rejected_reason"] = "VANOS/VVT (Page 7) não carregado da ECU; escrita bloqueada para evitar sobrescrever com placeholder."
        return out

    if atype == "apply_table":
        if table_id not in _APPLY_TABLES:
            out["safety_checked"] = False
            out["rejected"] = True
            out["clamped_or_rejected_reason"] = f"table_id inválido para apply_table: {table_id!r}."
            return out
        if table_id in _P15_TABLES:
            try:
                patched = mt.build_patched_page15(table_id)
                if patched.is_erased_or_uninitialized():
                    raise ValueError("Page 15 resultante está apagada/não inicializada")
            except Exception as exc:
                out["safety_checked"] = False
                out["rejected"] = True
                out["clamped_or_rejected_reason"] = f"Proposta Page 15 inválida: {exc}"
                return out
        out["safety_checked"] = True
        out["rejected"] = False
        return out

    # edit_cell
    if table_id == "ve":
        li = _strict_int(out.get("li"))
        ri = _strict_int(out.get("ri"))
        fv = _finite_float(out.get("value"))
        if li is None or ri is None or not (0 <= li < 16 and 0 <= ri < 16) or fv is None:
            out["safety_checked"] = False
            out["rejected"] = True
            out["clamped_or_rejected_reason"] = "Coordenadas ou valor VE inválidos (li/ri 0..15, valor finito)."
            return out
        base_ve = max(1, int(copilot.base_ve_table[li][ri]))
        max_frac = float(cfg.max_ve_delta_pct) / 100.0
        lo = max(1, int(math.ceil(base_ve * (1.0 - max_frac))))
        hi = min(255, int(math.floor(base_ve * (1.0 + max_frac))))
        if lo > hi:
            lo = hi = base_ve
        proposed = int(round(fv))
        clamped = max(lo, min(hi, proposed))
        if clamped != proposed:
            out["clamped"] = True
            out["clamped_or_rejected_reason"] = f"VE clampada em ±{cfg.max_ve_delta_pct:.0f}% ({proposed} -> {clamped}, [{lo}..{hi}])."
        out["value"] = clamped
        out["action_id"] = _det_action_id(idx, out)
        out["safety_checked"] = True
        out["rejected"] = False
        return out

    if table_id == "ign":
        li = _strict_int(out.get("li"))
        ri = _strict_int(out.get("ri"))
        fv = _finite_float(out.get("value"))
        if li is None or ri is None or not (0 <= li < 16 and 0 <= ri < 16) or fv is None:
            out["safety_checked"] = False
            out["rejected"] = True
            out["clamped_or_rejected_reason"] = "Coordenadas ou valor de ignição inválidos (li/ri 0..15, valor finito)."
            return out
        cur = int(mt.ign_table[li][ri])
        max_ceil = 28 if mt.ign_load_bins[li] >= 85.0 else 42
        if 6 <= cur <= max_ceil:
            lo = max(6, cur - 4)
            hi = min(max_ceil, cur + 1)
        else:
            lo, hi = 6, max_ceil
        proposed = int(round(fv))
        clamped = max(lo, min(hi, proposed))
        if clamped != proposed:
            out["clamped"] = True
            out["clamped_or_rejected_reason"] = f"Ignição clampada ({proposed}° -> {clamped}°, [{lo}°..{hi}°])."
        out["value"] = clamped
        out["action_id"] = _det_action_id(idx, out)
        out["safety_checked"] = True
        out["rejected"] = False
        return out

    if table_id == "vvt":
        li = _strict_int(out.get("li"))
        ri = _strict_int(out.get("ri"))
        fv = _finite_float(out.get("value"))
        if li is None or ri is None or not (0 <= li < 8 and 0 <= ri < 8) or fv is None:
            out["safety_checked"] = False
            out["rejected"] = True
            out["clamped_or_rejected_reason"] = "Coordenadas ou valor VVT inválidos (li/ri 0..7, valor finito)."
            return out
        clamped = round(max(0.0, min(100.0, fv)) * 2.0) / 2.0
        rpm_b = float(mt.vvt_rpm_bins[ri])
        load_b = float(mt.vvt_load_bins[li])
        if clamped > 0.0 and ((rpm_b < 1400.0 and load_b <= 30.0) or rpm_b >= 4900.0):
            out["safety_checked"] = False
            out["rejected"] = True
            out["clamped_or_rejected_reason"] = f"VANOS > 0% rejeitado em célula proibida (L{load_b:.0f}@R{rpm_b:.0f})."
            return out
        if abs(clamped - fv) > 1e-6:
            out["clamped"] = True
            out["clamped_or_rejected_reason"] = f"VVT clampado/arredondado ({fv} -> {clamped}%)."
        out["value"] = clamped
        out["action_id"] = _det_action_id(idx, out)
        out["safety_checked"] = True
        out["rejected"] = False
        return out

    if table_id == "page15":
        fld = out.get("field")
        idx_val = out.get("index")
        if not isinstance(fld, str) or not fld.strip():
            out["safety_checked"] = False
            out["rejected"] = True
            out["clamped_or_rejected_reason"] = "Campo Page 15 ausente ou inválido."
            return out
        clone = copy.deepcopy(mt.page15_cfg)
        try:
            _, new_val = clone.apply_field_edit(fld, out.get("value"), idx_val)
            if clone.is_erased_or_uninitialized():
                raise ValueError("edição produziria Page 15 apagada/não inicializada")
        except (ValueError, TypeError) as exc:
            out["safety_checked"] = False
            out["rejected"] = True
            out["clamped_or_rejected_reason"] = f"Edição Page 15 rejeitada: {exc}"
            return out
        out["value"] = new_val
        out["action_id"] = _det_action_id(idx, out)
        out["safety_checked"] = True
        out["rejected"] = False
        return out

    out["safety_checked"] = False
    out["rejected"] = True
    out["clamped_or_rejected_reason"] = f"table_id inválido para edit_cell: {table_id!r}."
    return out


def sanitize_ai_advisory(
    advisory: Dict[str, Any],
    copilot: Any,
    mode: int,
    connected: bool,
    ecu_signature: str,
) -> Dict[str, Any]:
    out = copy.deepcopy(advisory) if isinstance(advisory, dict) else {}
    out["burn_allowed"] = False

    last_s = copilot.last_sample if copilot is not None else None
    min_ram = max(250, int(copilot.cfg.min_free_ram_bytes)) if copilot is not None else 250
    free_ram_bad = (
        last_s is not None
        and (
            isinstance(last_s.free_ram_bytes, bool)
            or not isinstance(last_s.free_ram_bytes, (int, float))
            or not math.isfinite(last_s.free_ram_bytes)
            or int(last_s.free_ram_bytes) < min_ram
        )
    )
    clt_bad = (
        last_s is not None
        and isinstance(last_s.clt, (int, float))
        and not isinstance(last_s.clt, bool)
        and math.isfinite(last_s.clt)
        and last_s.clt >= float(copilot.cfg.critical_clt_alert_c)
    )
    global_blocked = bool(free_ram_bad or clt_bad)

    status = str(out.get("safety_status") or "CAUTION").upper()
    if status not in ("SAFE", "CAUTION", "BLOCKED"):
        status = "CAUTION"
    if global_blocked:
        status = "BLOCKED"
    out["safety_status"] = status

    raw_actions = out.get("proposed_actions")
    if not isinstance(raw_actions, list):
        raw_actions = []
    out["proposed_actions"] = [
        sanitize_ai_action(act, idx, copilot, mode, connected, ecu_signature, global_blocked)
        for idx, act in enumerate(raw_actions[:MAX_PROPOSED_ACTIONS])
    ]
    if not isinstance(out.get("safety_warnings"), list):
        out["safety_warnings"] = []
    if not isinstance(out.get("root_causes"), list):
        out["root_causes"] = []
    out.setdefault("provider", "offline_expert")
    out.setdefault("model", "m52-deterministic-v6")
    out.setdefault("generated_at", time.time())
    out.setdefault("sector_id", int(copilot.missions.current_sector) if copilot is not None else 0)
    out.setdefault("sector_title", "")
    out.setdefault("summary", "")
    out.setdefault("driver_instruction", "")
    out.setdefault("next_target_zone", {})
    out.setdefault("llm_fallback_used", False)
    out.setdefault("llm_error", None)
    return _strip_nonfinite(out)


class AITunerBrain:
    """Coordinates offline expert engine, optional pluggable LLM, sanitizer, and bounded history."""

    def __init__(self, config: Optional[LLMConfig] = None) -> None:
        self.config: LLMConfig = config if config is not None else LLMConfig.from_env()
        self.offline = OfflineMasterTunerEngine()
        self.llm = PluggableLLMClient()
        self.history: Deque[Dict[str, Any]] = deque(maxlen=20)

    def public_config(self) -> Dict[str, Any]:
        return self.config.public_config()

    def update_config(
        self,
        provider: Optional[str] = None,
        model: Optional[str] = None,
        base_url: Optional[str] = None,
        api_key: Optional[str] = None,
        timeout_sec: Optional[Any] = None,
    ) -> Dict[str, Any]:
        new_prov = self.config.provider if provider is None else str(provider).strip().lower()
        prov_changed = new_prov != self.config.provider
        if model is not None:
            new_model = str(model).strip()
        elif prov_changed and new_prov in _DEFAULT_MODELS:
            new_model = _DEFAULT_MODELS[new_prov]
        else:
            new_model = self.config.model

        if base_url is not None:
            new_url = str(base_url).strip()
            if new_prov != "offline" and not new_url:
                raise ValueError("base_url must not be empty for remote LLM provider")
        elif prov_changed and new_prov in _DEFAULT_URLS:
            new_url = _DEFAULT_URLS[new_prov]
        else:
            new_url = self.config.base_url

        norm_new_url = new_url.rstrip("/")
        norm_old_url = self.config.base_url.rstrip("/")
        if new_prov == "offline":
            new_key = ""
        elif api_key is None:
            if prov_changed or norm_new_url != norm_old_url or new_prov == "ollama":
                new_key = ""
            else:
                new_key = self.config.api_key
        else:
            new_key = str(api_key)
        new_timeout = self.config.timeout_sec if timeout_sec is None else timeout_sec
        candidate = LLMConfig(
            provider=new_prov,
            model=new_model,
            base_url=new_url,
            api_key=new_key,
            timeout_sec=new_timeout,  # type: ignore[arg-type]
        )
        candidate.validate()
        if new_prov == "offline" or (api_key is None and candidate.base_url != norm_old_url):
            candidate.api_key = ""
        self.config = candidate
        return self.public_config()

    def find_action(self, action_id: str) -> Optional[Dict[str, Any]]:
        for adv in reversed(self.history):
            for act in adv.get("proposed_actions") or []:
                if act.get("action_id") == action_id:
                    return copy.deepcopy(act)
        return None

    def advise(
        self,
        copilot: Any,
        copilot_snapshot: Dict[str, Any],
        mission_snapshot: Dict[str, Any],
        controller_meta: Dict[str, Any],
        question: Optional[str] = None,
        include_llm: bool = True,
        state_lock: Optional[Any] = None,
    ) -> Dict[str, Any]:
        if state_lock is not None:
            with state_lock:
                cfg = copy.deepcopy(self.config)
        else:
            cfg = copy.deepcopy(self.config)
        mode = int(controller_meta.get("mode", 2))
        connected = bool(controller_meta.get("connected", False))
        ecu_sig = str(controller_meta.get("ecu_signature", ""))

        base_adv = self.offline.advise(copilot_snapshot, mission_snapshot, controller_meta, question=question)
        raw_adv = base_adv

        if include_llm and cfg.provider != "offline":
            prompt_ctx = {
                "sector_id": mission_snapshot.get("current_sector"),
                "sector_title": mission_snapshot.get("sector_title"),
                "progress_pct": mission_snapshot.get("progress_pct"),
                "target_zone": mission_snapshot.get("target_zone"),
                "persistence": mission_snapshot.get("persistence"),
                "criteria": mission_snapshot.get("criteria"),
                "root_causes": mission_snapshot.get("root_causes"),
                "alerts": copilot_snapshot.get("alerts"),
                "latest": copilot_snapshot.get("latest"),
                "pending_ve_count": len(copilot_snapshot.get("pending_changes") or []),
                "multitable_summary": [
                    {"id": c.get("id"), "changed_count": c.get("changed_count"), "writable": c.get("writable")}
                    for c in ((copilot_snapshot.get("multitable") or {}).get("tables") or [])
                ],
                "mode": mode,
                "connected": connected,
                "ecu_signature": ecu_sig,
                "question": question,
            }
            try:
                llm_obj = self.llm.complete_json(cfg, json.dumps(_strip_nonfinite(prompt_ctx), ensure_ascii=False, allow_nan=False))
                merged = copy.deepcopy(base_adv)
                for k in ("safety_status", "summary", "driver_instruction", "safety_warnings", "root_causes", "proposed_actions", "next_target_zone"):
                    if k in llm_obj:
                        merged[k] = llm_obj[k]
                merged["provider"] = cfg.provider
                merged["model"] = cfg.model
                merged["generated_at"] = time.time()
                merged["burn_allowed"] = False
                merged["llm_fallback_used"] = False
                merged["llm_error"] = None
                raw_adv = merged
            except Exception as exc:
                fallback = copy.deepcopy(base_adv)
                fallback["llm_fallback_used"] = True
                fallback["llm_error"] = _sanitize_error(f"{type(exc).__name__}: {exc}", cfg.api_key)
                raw_adv = fallback

        if state_lock is not None:
            with state_lock:
                sanitized = sanitize_ai_advisory(raw_adv, copilot, mode, connected, ecu_sig)
                sanitized = _redact_obj(sanitized, cfg.api_key)
                self.history.append(copy.deepcopy(sanitized))
        else:
            sanitized = sanitize_ai_advisory(raw_adv, copilot, mode, connected, ecu_sig)
            sanitized = _redact_obj(sanitized, cfg.api_key)
            self.history.append(copy.deepcopy(sanitized))
        return sanitized
