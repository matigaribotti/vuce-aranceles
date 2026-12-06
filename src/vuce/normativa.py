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

# Clusters que definen lo que se paga para **importar**. El AEC y las dos listas
# de excepciones entran aunque no sean un derecho cobrado: el AEC es el arancel
# de referencia del Mercosur y las listas de excepciones son justamente la norma
# por la que una posicion se aparta de el. Sin esas tres, un derecho que difiere
# del AEC queda sin la norma que explica la diferencia, que es el objeto de
# estudio.
#
# Pedir solo estos clusters son 99.083 tuplas de las 225.770 que hay en total.
CLUSTERS_IMPORTACION: dict[int, str] = {
    3: "arancel_externo_comun",
    5: "derecho_importacion_intrazona",
    6: "derecho_importacion_extrazona",
    53: "lista_nacional_excepciones_aec",
    58: "lista_nacional_excepciones_aec_dec460_23",
    61: "derecho_importacion_extrazona_bienes_usados",
}


# Una tupla se pide una vez por snapshot y despues deja de estar pendiente,
# aunque no haya dejado ni una fila en `normativa`.
#
# Por que hace falta: la API contesta 200 con un payload sin lista `normativa`
# para una alicuota que no tiene norma publicada. Eso no deja filas, y el
# pendiente se definia como "tupla de `tributos` sin filas en `normativa`", asi
# que esas tuplas quedaban pendientes para siempre. En el backfill del
# 2026-12-01 fueron 439 de 99.083: los dos tramos las contaron como faltantes,
# el segundo no avanzo, la cadena se corto con un aviso y el job de cierre
# quedo salteado, con la descarga completa.
#
# Se filtra por `snapshot_date`, asi que el snapshot siguiente las vuelve a
# preguntar una vez. Es lo que corresponde: una norma puede publicarse despues,
# y 439 requests por snapshot no son nada.
YA_PREGUNTADA = """
  AND NOT EXISTS (
    SELECT 1 FROM fetch_log f
    WHERE f.snapshot_date = ? AND f.endpoint = 'normativa'
      AND f.status IN ('ok', 'permanente')
      AND f.posicion_sim = {alias}.posicion_definicion || '|' || CAST({alias}.cluster AS VARCHAR)
      AND f.operacion = {alias}.operacion
  )
"""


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
    clusters: set[int] | None = None,
) -> list[tuple[str, str, int]]:
    """Tuplas cuya norma hay que pedir, opcionalmente acotadas a unos clusters.

    Acotar no es una optimizacion: cada cluster es un tributo distinto y el
    analisis puede necesitar la norma de uno y no de los otros. Pedir los
    225.770 cuando interesan 99.083 es gastar contra un sitio publico por nada.
    """
    filtro = ""
    if clusters:
        filtro = " AND t.cluster IN (" + ", ".join(str(int(c)) for c in sorted(clusters)) + ")"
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
            """
            + YA_PREGUNTADA.format(alias="t")
            + filtro
            + " ORDER BY 1, 2, 3",
            [snapshot_date, snapshot_date],
        ).fetchall()
        return [(str(a), str(b), int(c)) for a, b, c in filas]

    previo = connection.execute(
        "SELECT max(fecha_snapshot) FROM tributos WHERE fecha_snapshot < ?",
        [snapshot_date],
    ).fetchone()
    if not previo or previo[0] is None:
        log.info("No hay snapshot previo; se piden todas las tuplas nuevas")
        return tuplas_pendientes(
            connection, snapshot_date, solo_cambios=False, clusters=clusters
        )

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
        """
        + YA_PREGUNTADA.format(alias="a")
        + filtro.replace(" t.cluster ", " a.cluster ")
        + " ORDER BY 1, 2, 3",
        [previo[0], snapshot_date, snapshot_date],
    ).fetchall()
    return [(str(a), str(b), int(c)) for a, b, c in filas]


async def fetch(
    client: VuceClient,
    writer: RawWriter,
    fetch_log: FetchLog,
    paths: SnapshotPaths,
    tuplas: list[tuple[str, str, int]],
    *,
    limite_minutos: float | None = None,
) -> Stats:
    tasks = [_task(definicion, operacion, cluster) for definicion, operacion, cluster in tuplas]
    log.info("[normativa] %d tuplas (posicion_definicion x operacion x cluster)", len(tasks))
    return await run_tasks(
        client,
        writer,
        fetch_log,
        paths,
        ENDPOINT,
        tasks,
        limite_segundos=limite_minutos * 60 if limite_minutos else None,
    )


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
