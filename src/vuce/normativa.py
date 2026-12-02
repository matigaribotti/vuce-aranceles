"""Norma que fundamenta cada alicuota (`/tributaciones/obtenerCluster`).

Una llamada por (posicion_definicion, operacion, cluster). Pedirlas todas
cuesta ~225.000 requests (~7 h) porque el 55% de las alicuotas esta definido a
nivel SIM y no deduplica. Por eso: backfill completo una vez, y despues solo
las tuplas cuyo valor cambio respecto del snapshot anterior o que nunca se
vieron.
"""

from __future__ import annotations

import logging
from datetime import date

import duckdb

from vuce.config import SnapshotPaths
from vuce.fetch import FetchLog, Stats, Task, run_tasks
from vuce.http import VuceClient
from vuce.raw import RawWriter

log = logging.getLogger(__name__)

ENDPOINT = "normativa"


def _task(definicion: str, operacion: str, cluster: int) -> Task:
    posicion = _con_puntos(definicion)
    return Task(
        endpoint=ENDPOINT,
        posicion_sim=f"{definicion}|{cluster}",
        operacion=operacion,
        path=(
            f"/tributaciones/obtenerCluster?posicion={posicion}"
            f"&operacion={operacion}&cluster={cluster}"
        ),
        shard_key=definicion[:2] if definicion[:2].isdigit() else "otros",
    )


def _con_puntos(definicion: str) -> str:
    """La API acepta la posicion con puntos; los niveles agregados van tal cual."""
    if len(definicion) >= 12:
        return f"{definicion[:4]}.{definicion[4:6]}.{definicion[6:8]}.{definicion[8:11]}{definicion[11:]}"
    return definicion


def tuplas_pendientes(
    connection: duckdb.DuckDBPyConnection,
    snapshot_date: date,
    solo_cambios: bool,
) -> list[tuple[str, str, int]]:
    if not solo_cambios:
        filas = connection.execute(
            """
            SELECT DISTINCT t.posicion_definicion, t.operacion, t.cluster
            FROM tributos t
            LEFT JOIN normativa n
              ON n.posicion_definicion = t.posicion_definicion
             AND n.operacion = t.operacion AND n.cluster = t.cluster
            WHERE t.fecha_snapshot = ? AND t.posicion_definicion <> ''
              AND n.posicion_definicion IS NULL
            ORDER BY 1, 2, 3
            """,
            [snapshot_date],
        ).fetchall()
        return [(str(a), str(b), int(c)) for a, b, c in filas]

    previo = connection.execute(
        "SELECT max(fecha_snapshot) FROM tributos WHERE fecha_snapshot < ?",
        [snapshot_date],
    ).fetchone()
    if not previo or previo[0] is None:
        log.info("No hay snapshot previo; se piden todas las tuplas nuevas")
        return tuplas_pendientes(connection, snapshot_date, solo_cambios=False)

    filas = connection.execute(
        """
        SELECT DISTINCT a.posicion_definicion, a.operacion, a.cluster
        FROM tributos a
        LEFT JOIN tributos b
          ON b.fecha_snapshot = ?
         AND b.posicion_sim = a.posicion_sim AND b.operacion = a.operacion
         AND b.cluster = a.cluster AND b.subcluster IS NOT DISTINCT FROM a.subcluster
        LEFT JOIN normativa n
          ON n.posicion_definicion = a.posicion_definicion
         AND n.operacion = a.operacion AND n.cluster = a.cluster
        WHERE a.fecha_snapshot = ? AND a.posicion_definicion <> ''
          AND (b.valor IS DISTINCT FROM a.valor OR n.posicion_definicion IS NULL)
        ORDER BY 1, 2, 3
        """,
        [previo[0], snapshot_date],
    ).fetchall()
    return [(str(a), str(b), int(c)) for a, b, c in filas]


async def fetch(
    client: VuceClient,
    writer: RawWriter,
    fetch_log: FetchLog,
    paths: SnapshotPaths,
    tuplas: list[tuple[str, str, int]],
) -> Stats:
    tasks = [_task(definicion, operacion, cluster) for definicion, operacion, cluster in tuplas]
    log.info("[normativa] %d tuplas (posicion_definicion x operacion x cluster)", len(tasks))
    return await run_tasks(client, writer, fetch_log, paths, ENDPOINT, tasks)


def materializar(
    connection: duckdb.DuckDBPyConnection, snapshot_date: date
) -> int:
    from vuce.parse import parse_normativa

    filas = parse_normativa(SnapshotPaths(snapshot_date), snapshot_date)
    if not filas:
        return 0
    claves = {(f[0], f[1], f[2]) for f in filas}
    for definicion, operacion, cluster in claves:
        connection.execute(
            "DELETE FROM normativa WHERE posicion_definicion = ? "
            "AND operacion = ? AND cluster = ?",
            [definicion, operacion, cluster],
        )
    for inicio in range(0, len(filas), 10_000):
        connection.executemany(
            "INSERT INTO normativa VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            filas[inicio : inicio + 10_000],
        )
    connection.commit()
    log.info("normativa: %d filas sobre %d tuplas", len(filas), len(claves))
    return len(filas)
