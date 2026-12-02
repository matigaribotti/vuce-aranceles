"""Configuracion central del pipeline.

El host de la API se toma de entorno y no se hardcodea: el bundle de produccion
de VUCE apunta hoy a un host llamado `qa`, lo que sugiere una configuracion de
build no intencional que podrian corregir sin aviso (ver RECON.md, seccion 2).
"""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[2]

DATA_DIR = PROJECT_ROOT / "data"
RAW_DIR = DATA_DIR / "raw"
OUT_DIR = DATA_DIR / "out"
WAREHOUSE_PATH = DATA_DIR / "warehouse.duckdb"
LOGS_DIR = PROJECT_ROOT / "logs"

VUCE_BASE_URL = os.environ.get("VUCE_BASE_URL", "https://qa.ci.vuce.gob.ar")
ARCA_ZIP_URL = os.environ.get(
    "ARCA_ZIP_URL",
    "https://serviciosweb.afip.gob.ar/aduana/arancelintegrado/archivos/arancel.zip",
)

# Mail de contacto del User-Agent. Se toma SIEMPRE del entorno: hardcodearlo
# aca lo publicaria en el repo. Sin la variable el User-Agent sigue siendo
# identificable, pero sin via de contacto, que es peor ciudadania con un
# sitio publico; por eso se avisa una vez al arrancar.
CONTACT_EMAIL = os.environ.get("VUCE_CONTACT_EMAIL", "").strip()
USER_AGENT = (
    f"vuce-arancel-research/0.1 (+{CONTACT_EMAIL})"
    if CONTACT_EMAIL
    else "vuce-arancel-research/0.1"
)


def advertir_sin_contacto() -> str | None:
    if CONTACT_EMAIL:
        return None
    return (
        "VUCE_CONTACT_EMAIL no esta definida: el User-Agent sale sin mail de "
        "contacto. Definila antes de una corrida larga contra un sitio publico."
    )

# Mail hardcodeado en el bundle publico de VUCE; no es una cuenta de usuario.
AUTH_EMAIL = "vuce@vuce.gob.ar"

MAX_CONCURRENCY = int(os.environ.get("VUCE_MAX_CONCURRENCY", "5"))
REQUEST_TIMEOUT = float(os.environ.get("VUCE_REQUEST_TIMEOUT", "45"))
MAX_ATTEMPTS = int(os.environ.get("VUCE_MAX_ATTEMPTS", "8"))

# Circuit breaker. `/comex/intervenciones/posicion` y `/posiciones/historicos`
# se degradan bajo uso sostenido: devuelven 500 para todas las posiciones y se
# recuperan solos (RECON.md seccion 7). Reintentar request por request no
# sirve, porque la caida es global y los slots concurrentes martillan un
# endpoint muerto. Ante una racha de 5xx se frena todo el cliente.
BREAKER_UMBRAL = int(os.environ.get("VUCE_BREAKER_UMBRAL", "8"))
BREAKER_ENFRIAMIENTO = float(os.environ.get("VUCE_BREAKER_ENFRIAMIENTO", "90"))

# El enfriamiento fijo no alcanzaba: el 2026-12-02 el breaker se abrio 27 veces
# en 44 minutos contra `historicos` y la corrida siguio insistiendo hasta que el
# WAF nos devolvio un 403. El enfriamiento ahora escala, y tras
# BREAKER_MAX_APERTURAS aperturas consecutivas se abandona el endpoint en vez
# de seguir golpeandolo: 27 aperturas son la senal de que el endpoint esta
# caido, no degradado. Se vuelve a cero tras BREAKER_RECUPERACION exitos.
BREAKER_FACTOR = float(os.environ.get("VUCE_BREAKER_FACTOR", "2"))
BREAKER_ENFRIAMIENTO_MAX = float(
    os.environ.get("VUCE_BREAKER_ENFRIAMIENTO_MAX", "600")
)
BREAKER_MAX_APERTURAS = int(os.environ.get("VUCE_BREAKER_MAX_APERTURAS", "4"))
BREAKER_RECUPERACION = int(os.environ.get("VUCE_BREAKER_RECUPERACION", "200"))

# Techo de requests por segundo para todo el cliente. La concurrencia sola no
# alcanza: con 5 slots y respuestas de 150 ms se llega a ~50 req/s, mas del
# doble del ritmo que nos gano un 403 del WAF el 2026-09-10 (~29 req/s
# sostenidos durante una hora). Vacio o "0" = sin techo.
_rps = os.environ.get("VUCE_MAX_RPS", "8").strip().lower()
MAX_RPS: float | None = float(_rps) if _rps not in ("0", "none", "") else None

# Capitulo 00 de ARCA: rancho, provisiones de a bordo y raciones. No es
# mercaderia NCM y VUCE no lo publica (RECON.md seccion 4).
EXCLUDED_CHAPTERS: frozenset[str] = frozenset({"00"})

RETRYABLE_STATUS: frozenset[int] = frozenset({408, 425, 429, 500, 502, 503, 504})

# Conceptos tributarios relevados en el reconocimiento. El pipeline NO filtra
# por esta lista: se guarda todo lo que devuelva la API y esto es solo el mapa
# de siglas a nombre legible para el data dictionary y los reportes.
CLUSTER_LABELS: dict[int, str] = {
    3: "arancel_externo_comun",
    4: "derecho_exportacion",
    5: "derecho_importacion_intrazona",
    6: "derecho_importacion_extrazona",
    11: "impuestos_internos",
    12: "percepcion_iibb",
    13: "iva",
    14: "iva_adicional",
    15: "percepcion_ganancias",
    16: "reintegro_intrazona",
    36: "tasa_estadistica",
    43: "reintegro_extrazona",
    53: "lista_nacional_excepciones_aec",
    57: "derecho_exportacion_mipymes",
    58: "lista_nacional_excepciones_aec_dec460_23",
    59: "derecho_exportacion_advalorem_eeuu",
    60: "iva_exentos_conforme_opcion",
    61: "derecho_importacion_extrazona_bienes_usados",
}

OPERACIONES: tuple[str, str] = ("I", "E")


@dataclass(frozen=True)
class Endpoint:
    """Un endpoint de la API, con la granularidad a la que se lo consulta."""

    name: str
    # "sim" = una request por posicion SIM; "ncm8" = una por NCM 8 digitos;
    # "bulk" = una sola request para todo el snapshot.
    grain: str
    per_operacion: bool


ENDPOINTS: dict[str, Endpoint] = {
    "tree": Endpoint("tree", "bulk", False),
    "tributaciones": Endpoint("tributaciones", "sim", True),
    "preferencias": Endpoint("preferencias", "ncm8", True),
    "intervenciones": Endpoint("intervenciones", "sim", True),
    "historicos": Endpoint("historicos", "sim", False),
    "normativa": Endpoint("normativa", "sim", True),
}

# Endpoints de un snapshot semanal. `intervenciones` corre mensual por volumen:
# es el 76% de los bytes y el 55% del tiempo (RECON.md seccion 6).
WEEKLY_ENDPOINTS: tuple[str, ...] = ("tree", "tributaciones", "preferencias")
MONTHLY_ENDPOINTS: tuple[str, ...] = ("intervenciones",)


@dataclass(frozen=True)
class SnapshotPaths:
    """Rutas de un snapshot. Nunca se sobrescribe ni se borra un snapshot previo."""

    snapshot_date: date
    root: Path = field(init=False)

    def __post_init__(self) -> None:
        object.__setattr__(self, "root", RAW_DIR / self.snapshot_date.isoformat())

    def endpoint_dir(self, endpoint: str) -> Path:
        return self.root / endpoint

    def shard(self, endpoint: str, shard_key: str) -> Path:
        return self.endpoint_dir(endpoint) / f"{shard_key}.ndjson.gz"

    def relative(self, path: Path) -> str:
        return path.relative_to(PROJECT_ROOT).as_posix()


def ensure_dirs() -> None:
    for directory in (DATA_DIR, RAW_DIR, OUT_DIR, LOGS_DIR):
        directory.mkdir(parents=True, exist_ok=True)
