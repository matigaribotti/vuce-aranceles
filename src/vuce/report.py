"""Reporte en Markdown por snapshot: cobertura y cambios respecto del anterior."""

from __future__ import annotations

import logging
from datetime import date, datetime, timezone
from pathlib import Path

import duckdb

from vuce.config import PROJECT_ROOT
from vuce.validate import Chequeo
from vuce.vigencias import COLUMNAS, cambios_entre

log = logging.getLogger(__name__)

REPORTES_DIR = PROJECT_ROOT / "reports"

ICONO = {"ok": "OK", "warning": "AVISO", "error": "ERROR"}
MAX_FILAS_DETALLE = 200


def _fmt(valor: object) -> str:
    if valor is None:
        return "-"
    if isinstance(valor, float):
        return f"{valor:g}"
    return str(valor)


def generar(
    connection: duckdb.DuckDBPyConnection,
    snapshot_date: date,
    chequeos: list[Chequeo],
    destino: Path | None = None,
) -> Path:
    previo_fila = connection.execute(
        "SELECT max(fecha_snapshot) FROM snapshots WHERE fecha_snapshot < ?",
        [snapshot_date],
    ).fetchone()
    previo: date | None = previo_fila[0] if previo_fila else None

    universo = connection.execute(
        "SELECT count(*) FROM nomenclador WHERE fecha_snapshot = ? AND evento <> 'baja'",
        [snapshot_date],
    ).fetchone()[0]

    lineas: list[str] = []
    lineas.append(f"# Snapshot {snapshot_date}")
    lineas.append("")
    lineas.append(
        f"Generado el {datetime.now(timezone.utc).isoformat(timespec='seconds')} (UTC)."
    )
    lineas.append("")
    lineas.append(f"- Posiciones SIM en el universo: **{universo:,}**")
    lineas.append(
        f"- Snapshot anterior: **{previo}**" if previo else "- Snapshot anterior: ninguno (primera corrida)"
    )
    lineas.append("")

    lineas.append("## Validacion")
    lineas.append("")
    lineas.append("| Estado | Chequeo | Valor | Detalle |")
    lineas.append("|---|---|---|---|")
    for chequeo in chequeos:
        lineas.append(
            f"| {ICONO.get(chequeo.severidad, chequeo.severidad)} | `{chequeo.nombre}` "
            f"| {chequeo.valor} | {chequeo.detalle} |"
        )
    lineas.append("")

    lineas.append("## Cobertura por endpoint")
    lineas.append("")
    lineas.append("| Endpoint | OK | Error permanente | Reintentos agotados | Intentos max |")
    lineas.append("|---|---:|---:|---:|---:|")
    for fila in connection.execute(
        """
        SELECT endpoint,
               count(*) FILTER (WHERE status = 'ok'),
               count(*) FILTER (WHERE status = 'permanente'),
               count(*) FILTER (WHERE status = 'agotado'),
               max(attempts)
        FROM fetch_log WHERE snapshot_date = ?
        GROUP BY endpoint ORDER BY endpoint
        """,
        [snapshot_date],
    ).fetchall():
        lineas.append("| " + " | ".join(_fmt(v) for v in fila) + " |")
    lineas.append("")

    lineas += _seccion_nomenclador(connection, snapshot_date, previo)
    lineas += _seccion_cambios(connection, snapshot_date, previo)

    destino_dir = destino or REPORTES_DIR
    destino_dir.mkdir(parents=True, exist_ok=True)
    path = destino_dir / f"{snapshot_date}.md"
    path.write_text("\n".join(lineas) + "\n", encoding="utf-8")
    log.info("Reporte escrito en %s", path)
    return path


def _seccion_nomenclador(
    connection: duckdb.DuckDBPyConnection, snapshot_date: date, previo: date | None
) -> list[str]:
    lineas = ["## Altas y bajas de posiciones", ""]
    if previo is None:
        lineas += ["Primera corrida: no hay nomenclador previo con que comparar.", ""]
        return lineas
    for evento in ("alta", "baja"):
        filas = connection.execute(
            "SELECT posicion_sim, descripcion FROM nomenclador "
            "WHERE fecha_snapshot = ? AND evento = ? ORDER BY posicion_sim",
            [snapshot_date, evento],
        ).fetchall()
        lineas.append(f"### {evento.capitalize()}s: {len(filas)}")
        lineas.append("")
        if filas:
            lineas.append("| Posicion SIM | Descripcion |")
            lineas.append("|---|---|")
            for posicion, descripcion in filas[:MAX_FILAS_DETALLE]:
                lineas.append(f"| `{posicion}` | {_fmt(descripcion)} |")
            if len(filas) > MAX_FILAS_DETALLE:
                lineas.append(f"| ... | {len(filas) - MAX_FILAS_DETALLE} mas |")
        lineas.append("")
    return lineas


def _seccion_cambios(
    connection: duckdb.DuckDBPyConnection, snapshot_date: date, previo: date | None
) -> list[str]:
    lineas = ["## Cambios de alicuota respecto del snapshot anterior", ""]
    if previo is None:
        lineas += ["Primera corrida: no hay con que comparar.", ""]
        return lineas

    cambios = cambios_entre(connection, previo, snapshot_date)
    lineas.append(f"Posiciones x operacion con al menos un cambio: **{len(cambios)}**")
    lineas.append("")
    if not cambios:
        lineas.append("Sin cambios de alicuota en esta semana.")
        lineas.append("")
        return lineas

    lineas.append("| Posicion SIM | Op | Variable | Anterior | Nuevo |")
    lineas.append("|---|---|---|---:|---:|")
    n = len(COLUMNAS)
    mostradas = 0
    for fila in cambios:
        posicion, operacion = fila[0], fila[1]
        antes, despues = fila[2 : 2 + n], fila[2 + n : 2 + 2 * n]
        for columna, valor_antes, valor_despues in zip(COLUMNAS, antes, despues):
            if valor_antes == valor_despues:
                continue
            lineas.append(
                f"| `{posicion}` | {operacion} | {columna} "
                f"| {_fmt(valor_antes)} | {_fmt(valor_despues)} |"
            )
            mostradas += 1
            if mostradas >= MAX_FILAS_DETALLE:
                break
        if mostradas >= MAX_FILAS_DETALLE:
            lineas.append(f"| ... | | | | (se recorto a {MAX_FILAS_DETALLE} filas) |")
            break
    lineas.append("")
    return lineas
