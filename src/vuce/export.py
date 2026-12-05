"""Exports a parquet y csv desde el warehouse."""

from __future__ import annotations

import logging
from datetime import date
from pathlib import Path

import duckdb

from vuce.config import OUT_DIR

log = logging.getLogger(__name__)

TABLAS_COMPLETAS = (
    "vigencias",
    "nomenclador",
    "normativa",
    "posiciones_vigencia",
    "correspondencias",
    "historicos_nomenclador",
    "historicos_cobertura",
)
TABLAS_POR_SNAPSHOT = ("snapshots", "tributos", "preferencias", "intervenciones")


def exportar(
    connection: duckdb.DuckDBPyConnection,
    snapshot_date: date | None = None,
    destino: Path | None = None,
    con_csv: bool = True,
) -> list[Path]:
    salida = destino or OUT_DIR
    salida.mkdir(parents=True, exist_ok=True)
    generados: list[Path] = []

    for tabla in TABLAS_COMPLETAS:
        generados += _volcar(connection, f"SELECT * FROM {tabla}", salida / tabla, con_csv)

    if snapshot_date is not None:
        for tabla in TABLAS_POR_SNAPSHOT:
            generados += _volcar(
                connection,
                f"SELECT * FROM {tabla} WHERE fecha_snapshot = DATE '{snapshot_date}'",
                salida / f"{tabla}_{snapshot_date}",
                con_csv,
            )
    return generados


def _volcar(
    connection: duckdb.DuckDBPyConnection, consulta: str, base: Path, con_csv: bool
) -> list[Path]:
    generados: list[Path] = []
    parquet = base.with_suffix(".parquet")
    connection.execute(
        f"COPY ({consulta}) TO '{parquet}' (FORMAT PARQUET, COMPRESSION ZSTD)"
    )
    generados.append(parquet)
    if con_csv:
        csv = base.with_suffix(".csv")
        connection.execute(f"COPY ({consulta}) TO '{csv}' (FORMAT CSV, HEADER)")
        generados.append(csv)
    for path in generados:
        log.info("  %s (%.1f KB)", path.name, path.stat().st_size / 1024)
    return generados
