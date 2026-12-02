"""Universo de posiciones SIM desde el Arancel Integrado de ARCA.

ARCA publica el nomenclador completo en un zip que se regenera todos los dias.
Un request contra los 14.357 que costaria enumerar el arbol de VUCE.

Las alicuotas del archivo de ARCA son las **base** del AEC, no las
efectivamente aplicadas: difieren de VUCE en 599 posiciones de importacion
(RECON.md seccion 5.1). Se usan solo para el universo y para la serie de AEC
base; las alicuotas del dataset salen de VUCE.
"""

from __future__ import annotations

import io
import logging
import re
import zipfile
from dataclasses import dataclass
from datetime import date
from pathlib import Path

import httpx
import polars as pl

from vuce.config import (
    ARCA_ZIP_URL,
    EXCLUDED_CHAPTERS,
    REQUEST_TIMEOUT,
    USER_AGENT,
    SnapshotPaths,
)

log = logging.getLogger(__name__)

SIM_RE = re.compile(r"^\d{4}\.\d{2}\.\d{2}\.\d{3}[A-Z]$")

# Layout del registro tipo 2 (confirmado contra el PDF de diseno de DIPHSI).
# Alicuotas numericas de 6 con formato EEE.DD.
_NOMENCLADOR_FIELDS = (
    "id",
    "posicion",
    "derecho_exportacion",
    "reintegro_extrazona",
    "derecho_importacion_extrazona",
    "reintegro_intrazona",
    "derecho_importacion_intrazona",
    "derecho_importacion_especifico_minimo",
    "unidad_estadistica",
    "unidad_derecho_especifico",
    "descripcion",
)

SECCION_POR_CAPITULO: dict[str, str] = {}
_SECCION_RANGOS = (
    ("I", 1, 5), ("II", 6, 14), ("III", 15, 15), ("IV", 16, 24), ("V", 25, 27),
    ("VI", 28, 38), ("VII", 39, 40), ("VIII", 41, 43), ("IX", 44, 46),
    ("X", 47, 49), ("XI", 50, 63), ("XII", 64, 67), ("XIII", 68, 70),
    ("XIV", 71, 71), ("XV", 72, 83), ("XVI", 84, 85), ("XVII", 86, 89),
    ("XVIII", 90, 92), ("XIX", 93, 93), ("XX", 94, 96), ("XXI", 97, 97),
)
for _seccion, _desde, _hasta in _SECCION_RANGOS:
    for _cap in range(_desde, _hasta + 1):
        SECCION_POR_CAPITULO[f"{_cap:02d}"] = _seccion


class ArcaError(RuntimeError):
    """El zip de ARCA no tiene la forma esperada."""


@dataclass(frozen=True)
class ArcaBundle:
    fecha_archivo: str
    nomenclador: pl.DataFrame
    sufijos: pl.DataFrame
    zip_path: Path


def download(paths: SnapshotPaths) -> Path:
    """Baja el zip de ARCA al snapshot. Si ya esta, no lo vuelve a pedir."""
    target = paths.endpoint_dir("arca") / "arancel.zip"
    if target.exists() and target.stat().st_size > 0:
        log.info("Zip de ARCA ya presente en %s", paths.relative(target))
        return target
    target.parent.mkdir(parents=True, exist_ok=True)
    log.info("Bajando %s", ARCA_ZIP_URL)
    with httpx.Client(
        timeout=httpx.Timeout(REQUEST_TIMEOUT * 4),
        headers={"User-Agent": USER_AGENT},
        follow_redirects=True,
    ) as client:
        response = client.get(ARCA_ZIP_URL)
        response.raise_for_status()
        payload = response.content
    if not payload.startswith(b"PK"):
        raise ArcaError(
            f"La respuesta de {ARCA_ZIP_URL} no es un zip "
            f"(primeros bytes: {payload[:16]!r})"
        )
    target.write_bytes(payload)
    log.info("Zip de ARCA guardado (%.1f KB)", len(payload) / 1024)
    return target


def _split_rows(text: str, expected: int) -> list[list[str]]:
    """Parte los registros delimitados por `@`.

    El ultimo campo es texto de longitud variable y puede traer saltos de linea
    embebidos, asi que una linea sin separadores es la continuacion de la
    descripcion del registro anterior, no un registro roto. Cualquier otra
    cantidad de campos si es un error de formato y corta la corrida.
    """
    rows: list[list[str]] = []
    for line in text.splitlines():
        if not line:
            continue
        parts = line.split("@")
        if len(parts) == expected:
            rows.append(parts)
            continue
        if len(parts) == 1 and rows:
            rows[-1][-1] += " " + parts[0].strip()
            continue
        raise ArcaError(
            f"Registro con {len(parts)} campos, se esperaban {expected}: {line[:80]!r}"
        )
    return rows


def _alicuota(value: str) -> float | None:
    value = value.strip()
    if not value:
        return None
    return float(value)


def parse(zip_path: Path) -> ArcaBundle:
    with zipfile.ZipFile(zip_path) as archive:
        names = archive.namelist()
        nomenclador_name = _pick(names, "nomenclador_")
        sufijos_name = _pick(names, "sufijos_")
        nomenclador_text = archive.read(nomenclador_name).decode("latin-1")
        sufijos_text = archive.read(sufijos_name).decode("latin-1")

    fecha_archivo = nomenclador_name.split("_")[-1].removesuffix(".txt")

    registros: list[dict[str, object]] = []
    for parts in _split_rows(nomenclador_text, len(_NOMENCLADOR_FIELDS)):
        posicion = parts[1].strip()
        if not SIM_RE.match(posicion):
            continue
        capitulo = posicion[:2]
        if capitulo in EXCLUDED_CHAPTERS:
            continue
        registros.append(
            {
                "posicion_sim": posicion,
                "posicion_ncm8": posicion[:10].replace(".", ""),
                "sufijo": posicion[11:14],
                "letra_verificadora": posicion[14],
                "capitulo": capitulo,
                "seccion": SECCION_POR_CAPITULO.get(capitulo),
                "descripcion_arca": parts[10].strip(),
                "unidad_medida": parts[8].strip() or None,
                "derecho_exportacion_base": _alicuota(parts[2]),
                "reintegro_extrazona_base": _alicuota(parts[3]),
                "arancel_externo_comun_base": _alicuota(parts[4]),
                "reintegro_intrazona_base": _alicuota(parts[5]),
                "derecho_importacion_intrazona_base": _alicuota(parts[6]),
                "derecho_importacion_especifico_minimo_base": _alicuota(parts[7]),
            }
        )
    if not registros:
        raise ArcaError(f"No se encontro ninguna posicion SIM en {nomenclador_name}")

    sufijos = [
        {
            "apertura": parts[1].strip(),
            "codigo_sufijo": parts[2].strip(),
            "norma": parts[3].strip(),
            "descripcion": parts[4].strip(),
        }
        for parts in _split_rows(sufijos_text, 5)
    ]

    log.info(
        "ARCA %s: %d posiciones SIM (excluido capitulo 00), %d sufijos",
        fecha_archivo,
        len(registros),
        len(sufijos),
    )
    return ArcaBundle(
        fecha_archivo=fecha_archivo,
        nomenclador=pl.DataFrame(registros),
        sufijos=pl.DataFrame(sufijos),
        zip_path=zip_path,
    )


def _pick(names: list[str], prefix: str) -> str:
    for name in names:
        if name.startswith(prefix):
            return name
    raise ArcaError(f"El zip no contiene un archivo `{prefix}*`: {names}")


def build(snapshot_date: date) -> ArcaBundle:
    paths = SnapshotPaths(snapshot_date)
    return parse(download(paths))
