#!/usr/bin/env python3
"""
scripts/build_release_kit.py

Builds deterministic release assets and M52-Kit.zip from a repository tree.
Stdlib only. Verifies dist/RELEASE_SHA256.txt before emitting any artifact.
"""

from __future__ import annotations

import argparse
import hashlib
import shutil
import stat
import sys
import zipfile
from pathlib import Path
from typing import Dict, List, Tuple

FIXED_ZIP_DATE = (2026, 1, 1, 0, 0, 0)
MODE_FILE = 0o644
MODE_EXEC = 0o755

MANIFEST_REL = Path("dist") / "RELEASE_SHA256.txt"

REQUIRED_FLAT_ASSETS: List[Tuple[str, str]] = [
    ("M52-CoPilot.jar", "tunerstudio/M52-CoPilot.jar"),
    ("speeduino_m52_202501.7_pazi88.hex", "dist/speeduino_m52_202501.7_pazi88.hex"),
    ("speeduino_m52_adv.ini", "dist/speeduino_m52_adv.ini"),
    ("M52_StageB_ITB_Blended.msq", "dist/M52_StageB_ITB_Blended.msq"),
    ("M52_StageA_ReadyToRun.msq", "dist/M52_StageA_ReadyToRun.msq"),
]

OPTIONAL_FLAT_ASSETS: List[Tuple[str, str]] = [
    ("M52_Eco.dash", "tunerstudio/dashboards/M52_Eco.dash"),
]

REQUIRED_ZIP_ENTRIES: List[Tuple[str, str, int]] = [
    ("1-Plugin/M52-CoPilot.jar", "tunerstudio/M52-CoPilot.jar", MODE_FILE),
    ("2-Definicao-INI/speeduino_m52_adv.ini", "dist/speeduino_m52_adv.ini", MODE_FILE),
    ("3-Mapas/M52_StageB_ITB_Blended.msq", "dist/M52_StageB_ITB_Blended.msq", MODE_FILE),
    ("3-Mapas/M52_StageA_ReadyToRun.msq", "dist/M52_StageA_ReadyToRun.msq", MODE_FILE),
    (
        "4-Firmware/speeduino_m52_202501.7_pazi88.hex",
        "dist/speeduino_m52_202501.7_pazi88.hex",
        MODE_FILE,
    ),
]

OPTIONAL_ZIP_ENTRIES: List[Tuple[str, str, int]] = [
    (
        "3-Mapas/Rollback_M52_StageB_2026-12-29_usuario.msq",
        "tunes/M52_StageB_2026-12-29_usuario.msq",
        MODE_FILE,
    ),
    ("5-Dashboard/M52_Eco.dash", "tunerstudio/dashboards/M52_Eco.dash", MODE_FILE),
]

OPTIONAL_GUIDES: List[str] = [
    "docs/GUIA_SIMPLES_FLASH_E_ACERTO.md",
    "docs/CO_PILOT.md",
    "docs/DESEMPENHO_MAC.md",
    "docs/CONEXAO_BLUETOOTH.md",
    "docs/CONEXAO_USB.md",
    "docs/MAPA_DE_PROGRESSO.md",
    "docs/KOEO_ZERO_STIM_CHECKLIST.md",
]

ONLINE_GUIDE_URL = (
    "https://github.com/Donvitoi/m52-speeduino-itb-copilot/blob/main/"
    "docs/GUIA_SIMPLES_FLASH_E_ACERTO.md"
)
LATEST_RELEASE_URL = (
    "https://github.com/Donvitoi/m52-speeduino-itb-copilot/releases/latest"
)


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def verify_manifest(root: Path) -> Dict[str, str]:
    manifest_path = root / MANIFEST_REL
    if not manifest_path.is_file():
        raise RuntimeError(f"Manifesto ausente: {manifest_path}")

    checked: Dict[str, str] = {}
    root_resolved = root.resolve()

    for lineno, raw_line in enumerate(
        manifest_path.read_text(encoding="utf-8").splitlines(), start=1
    ):
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        parts = line.split(None, 1)
        if len(parts) != 2:
            raise RuntimeError(
                f"Linha invalida em {MANIFEST_REL}:{lineno}: {raw_line!r}"
            )
        expected_hash = parts[0].lower()
        rel_str = parts[1].lstrip("*").strip()
        if len(expected_hash) != 64 or any(
            c not in "0123456789abcdef" for c in expected_hash
        ):
            raise RuntimeError(
                f"Hash SHA-256 invalido em {MANIFEST_REL}:{lineno}: {expected_hash!r}"
            )

        rel_path = Path(rel_str)
        if rel_path.is_absolute() or ".." in rel_path.parts:
            raise RuntimeError(
                f"Caminho inseguro em {MANIFEST_REL}:{lineno}: {rel_str!r}"
            )

        target = (root / rel_path).resolve()
        try:
            target.relative_to(root_resolved)
        except ValueError as exc:
            raise RuntimeError(
                f"Caminho fora de --root em {MANIFEST_REL}:{lineno}: {rel_str!r}"
            ) from exc

        if not target.is_file():
            raise RuntimeError(f"Arquivo listado no manifesto ausente: {rel_str}")

        actual_hash = sha256_file(target)
        if actual_hash != expected_hash:
            raise RuntimeError(
                f"SHA-256 divergente para {rel_str}: "
                f"esperado {expected_hash}, obtido {actual_hash}"
            )
        checked[rel_str] = actual_hash

    if not checked:
        raise RuntimeError(f"Manifesto vazio: {manifest_path}")

    return checked


def build_readme_text(tag: str, has_eco: bool, has_mac_tools: bool, has_rollback: bool) -> str:
    lines = [
        f"M52 Co-Pilot & Speeduino M52 v3 — Kit de Instalacao ({tag})",
        "=" * 64,
        "",
        "IMPORTANTE SOBRE O FIRMWARE (.hex):",
        "Atualize o firmware `.hex` SOMENTE se a barra de título do TunerStudio",
        "NÃO mostrar `M52v3.1-LTPS-AVR`.",
        "Se você já está vindo da v4.3.0 (`M52v3.1-LTPS-AVR`), atualize apenas",
        "o plugin (`.jar`), a definição (`.ini`) e o mapa Stage B.",
        "",
        "CONTEUDO DESTE KIT E ONDE COLOCAR CADA ARQUIVO:",
        "1. 1-Plugin/M52-CoPilot.jar",
        "   TunerStudio: Tools -> TunerStudio Plugins -> Add or Update a Plugin.",
        "2. 2-Definicao-INI/speeduino_m52_adv.ini",
        "   TunerStudio: Project -> Project Properties -> ECU Definition -> Other.",
        "3. 3-Mapas/M52_StageB_ITB_Blended.msq (mapa ITB principal)",
        "   3-Mapas/M52_StageA_ReadyToRun.msq (mapa fallback MAP)",
    ]
    if has_rollback:
        lines.append(
            "   3-Mapas/Rollback_M52_StageB_2026-12-29_usuario.msq (backup para rollback)"
        )
    lines.extend(
        [
            "   Carregue SOMENTE com o motor parado, clique em Burn, desligue a chave",
            "   por 5-10 s, religue e confirme Required Fuel = 13.4 ms e",
            "   m52FwTarget = M52v3.1-LTPS-AVR antes de dar partida.",
            "4. 4-Firmware/speeduino_m52_202501.7_pazi88.hex",
            "   Use no SpeedyLoader somente se a ECU ainda NAO mostrar M52v3.1-LTPS-AVR.",
        ]
    )
    if has_eco:
        lines.extend(
            [
                "5. 5-Dashboard/M52_Eco.dash (opcional)",
                "   Dashboard leve para reduzir CPU no MacBook Air.",
            ]
        )
    if has_mac_tools:
        lines.extend(
            [
                "6. 6-Ferramentas-Mac/ (opcional)",
                "   Scripts de diagnóstico USB, benchmark no macOS e ponte nativa Bluetooth",
                "   (macos_bluetooth_bridge/ para HC-05/HC-06 sem quedas no macOS Sonoma).",
            ]
        )
    lines.extend(
        [
            "",
            "ORDEM DE INSTALACAO:",
            "1. Faça backup do seu projeto e mapa atual do TunerStudio.",
            "2. (Somente se necessario) Grave o firmware .hex na mesa via SpeedyLoader.",
            "3. Atualize o arquivo .ini nas propriedades do projeto.",
            "4. Instale ou atualize o plugin M52-CoPilot.jar e reinicie o TunerStudio.",
            "5. Com o motor parado, carregue o mapa .msq, clique em Burn e faca",
            "   power-cycle (chave OFF 5-10 s -> ON).",
            "6. Confirme Required Fuel = 13.4 ms, m52FwTarget = M52v3.1-LTPS-AVR",
            "   e sensores KOEO antes da partida.",
            "",
            "SEGURANCA:",
            "- Corte de catalisador: Fuel Only (Soft 6650 RPM / Hard 6800 RPM).",
            "- Mantenha Auto-Burn desativado no TunerStudio e X-Tau desligado.",
            "- Nivel do mar / frio: respeite os limites de WOT e dutyLim <= 85%",
            "  descritos no guia online.",
            "",
            "LINKS:",
            f"- Guia completo: {ONLINE_GUIDE_URL}",
            f"- Ultima versao: {LATEST_RELEASE_URL}",
            "",
        ]
    )
    return "\n".join(lines)


def sanitize_tag(tag: str) -> str:
    clean = tag.strip()
    if not clean or "/" in clean or "\\" in clean or ".." in clean:
        raise RuntimeError(f"Tag invalida: {tag!r}")
    return clean


def _zip_info(arcname: str, mode: int) -> zipfile.ZipInfo:
    info = zipfile.ZipInfo(filename=arcname, date_time=FIXED_ZIP_DATE)
    info.compress_type = zipfile.ZIP_DEFLATED
    info.create_system = 3  # Unix
    info.external_attr = ((stat.S_IFREG | mode) & 0xFFFF) << 16
    return info


def build_kit(root: Path, tag: str, out: Path) -> List[Path]:
    root = root.resolve()
    out = out.resolve()
    clean_tag = sanitize_tag(tag)

    print(f"[build_release_kit] Verificando {MANIFEST_REL} em {root}...")
    verify_manifest(root)
    print("[build_release_kit] Manifesto SHA-256 OK.")

    # Validate all required files before writing anything to --out.
    missing_required: List[str] = []
    for _, rel in REQUIRED_FLAT_ASSETS:
        if not (root / rel).is_file():
            missing_required.append(rel)
    for _, rel, _ in REQUIRED_ZIP_ENTRIES:
        if not (root / rel).is_file():
            missing_required.append(rel)
    if missing_required:
        unique_missing = sorted(set(missing_required))
        raise RuntimeError(
            "Arquivos obrigatorios ausentes: " + ", ".join(unique_missing)
        )

    out.mkdir(parents=True, exist_ok=True)

    produced_assets: List[Path] = []

    for asset_name, rel in REQUIRED_FLAT_ASSETS:
        src = root / rel
        dst = out / asset_name
        shutil.copyfile(src, dst)
        produced_assets.append(dst)

    has_eco = False
    for asset_name, rel in OPTIONAL_FLAT_ASSETS:
        src = root / rel
        if src.is_file():
            dst = out / asset_name
            shutil.copyfile(src, dst)
            produced_assets.append(dst)
            if asset_name == "M52_Eco.dash":
                has_eco = True
        else:
            print(f"[build_release_kit] Opcional ausente (ignorado): {rel}")

    zip_prefix = f"M52-Kit-{clean_tag}"
    zip_entries: Dict[str, Tuple[bytes, int]] = {}

    for inner_path, rel, mode in REQUIRED_ZIP_ENTRIES:
        zip_entries[f"{zip_prefix}/{inner_path}"] = ((root / rel).read_bytes(), mode)

    has_rollback = False
    for inner_path, rel, mode in OPTIONAL_ZIP_ENTRIES:
        src = root / rel
        if src.is_file():
            zip_entries[f"{zip_prefix}/{inner_path}"] = (src.read_bytes(), mode)
            if "Rollback_" in inner_path:
                has_rollback = True
        else:
            print(f"[build_release_kit] Opcional ausente no zip (ignorado): {rel}")

    tools_dir = root / "tools"
    mac_tools: List[Path] = []
    if tools_dir.is_dir():
        mac_tools = sorted(p for p in tools_dir.glob("*.command") if p.is_file())
    if mac_tools:
        for script in mac_tools:
            zip_entries[f"{zip_prefix}/6-Ferramentas-Mac/{script.name}"] = (
                script.read_bytes(),
                MODE_EXEC,
            )
    else:
        print("[build_release_kit] Opcional ausente no zip (ignorado): tools/*.command")

    bt_dir = tools_dir / "macos_bluetooth_bridge"
    bt_files: List[Path] = []
    if bt_dir.is_dir():
        bt_files = sorted(p for p in bt_dir.iterdir() if p.is_file())
        for item in bt_files:
            mode = MODE_EXEC if item.suffix == ".command" else MODE_FILE
            zip_entries[
                f"{zip_prefix}/6-Ferramentas-Mac/macos_bluetooth_bridge/{item.name}"
            ] = (item.read_bytes(), mode)

    for rel in OPTIONAL_GUIDES:
        src = root / rel
        if src.is_file():
            zip_entries[f"{zip_prefix}/Guias/{src.name}"] = (src.read_bytes(), MODE_FILE)
        else:
            print(f"[build_release_kit] Guia opcional ausente (ignorado): {rel}")

    readme_bytes = build_readme_text(
        tag=clean_tag,
        has_eco=has_eco,
        has_mac_tools=bool(mac_tools or bt_files),
        has_rollback=has_rollback,
    ).encode("utf-8")
    zip_entries[f"{zip_prefix}/LEIA-ME.txt"] = (readme_bytes, MODE_FILE)

    kit_path = out / "M52-Kit.zip"
    with zipfile.ZipFile(kit_path, mode="w") as zf:
        for arcname in sorted(zip_entries.keys()):
            payload, mode = zip_entries[arcname]
            zf.writestr(_zip_info(arcname, mode), payload)
    produced_assets.append(kit_path)

    produced_sorted = sorted(produced_assets, key=lambda p: p.name)
    checksum_lines = [f"{sha256_file(p)}  {p.name}" for p in produced_sorted]
    sums_path = out / "SHA256SUMS.txt"
    sums_path.write_text("\n".join(checksum_lines) + "\n", encoding="utf-8")

    print(
        f"[build_release_kit] Kit pronto em {out}: "
        f"{len(produced_sorted)} assets + SHA256SUMS.txt"
    )
    return produced_sorted + [sums_path]


def main(argv: List[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Gera M52-Kit.zip e assets de release com verificacao SHA-256."
    )
    parser.add_argument(
        "--root",
        type=Path,
        default=Path("."),
        help="Raiz do repositorio (default: .)",
    )
    parser.add_argument(
        "--tag",
        required=True,
        help="Nome da tag para a pasta raiz dentro de M52-Kit.zip (ex.: v4.4.1)",
    )
    parser.add_argument(
        "--out",
        type=Path,
        required=True,
        help="Diretorio de saida para os assets de release",
    )
    args = parser.parse_args(argv)

    try:
        build_kit(root=args.root, tag=args.tag, out=args.out)
    except Exception as exc:
        print(f"[build_release_kit] ERRO: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
