"""Orquestacion de un snapshot completo."""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from datetime import date

from vuce import tree, universe
from vuce.config import (
    ENDPOINTS,
    MONTHLY_ENDPOINTS,
    OPERACIONES,
    WEEKLY_ENDPOINTS,
    SnapshotPaths,
    ensure_dirs,
)
from vuce.fetch import FetchLog, Stats, Task, chapter_of, run_tasks
from vuce.http import VuceClient
from vuce.raw import RawWriter
from vuce.warehouse import connect

log = logging.getLogger(__name__)


@dataclass
class SnapshotResult:
    snapshot_date: date
    posiciones: int = 0
    ncm8: int = 0
    por_endpoint: dict[str, Stats] = field(default_factory=dict)
    http_stats: dict[str, int] = field(default_factory=dict)


def es_primer_snapshot_del_mes(snapshot_date: date) -> bool:
    with connect(read_only=False) as connection:
        previos = connection.execute(
            "SELECT count(*) FROM fetch_log "
            "WHERE endpoint = 'intervenciones' "
            "AND date_trunc('month', snapshot_date) = date_trunc('month', ?::DATE)",
            [snapshot_date],
        ).fetchone()
    return not previos or previos[0] == 0


def _tasks_tributaciones(posiciones: list[str]) -> list[Task]:
    return [
        Task(
            "tributaciones",
            posicion,
            operacion,
            f"/tributaciones/obtenerOperacion?posicion={posicion}&operacion={operacion}",
            chapter_of(posicion),
        )
        for posicion in posiciones
        for operacion in OPERACIONES
    ]


def _tasks_preferencias(ncm8: list[str]) -> list[Task]:
    # Verificado en el reconocimiento: las preferencias son uniformes dentro de
    # un mismo NCM 8 (150/150 grupos). Se piden a nivel NCM8 y el parser las
    # replica a las posiciones SIM. El validador re-chequea la uniformidad.
    return [
        Task(
            "preferencias",
            codigo,
            operacion,
            f"/preferencias?operacion={operacion}&posicion={codigo}",
            codigo[:2],
        )
        for codigo in ncm8
        for operacion in OPERACIONES
    ]


def _tasks_intervenciones(posiciones: list[str]) -> list[Task]:
    return [
        Task(
            "intervenciones",
            posicion,
            operacion,
            f"/comex/intervenciones/posicion?posicion={posicion}&operacion={operacion}",
            chapter_of(posicion),
        )
        for posicion in posiciones
        for operacion in OPERACIONES
    ]


def _tasks_historicos(posiciones: list[str]) -> list[Task]:
    return [
        Task(
            "historicos",
            posicion,
            "-",
            f"/posiciones/historicos/{posicion}",
            chapter_of(posicion),
        )
        for posicion in posiciones
    ]


async def run_snapshot(
    snapshot_date: date,
    *,
    con_intervenciones: bool | None = None,
    con_historicos: bool = False,
    capitulos: set[str] | None = None,
    concurrency: int | None = None,
    max_rps: float | None = None,
    solo: set[str] | None = None,
    limite_minutos: float | None = None,
) -> SnapshotResult:
    ensure_dirs()
    paths = SnapshotPaths(snapshot_date)
    result = SnapshotResult(snapshot_date=snapshot_date)

    bundle = universe.build(snapshot_date)
    nomenclador = bundle.nomenclador
    if capitulos:
        nomenclador = nomenclador.filter(nomenclador["capitulo"].is_in(list(capitulos)))
        log.info("Filtrado a capitulos %s", sorted(capitulos))

    posiciones = sorted(nomenclador["posicion_sim"].to_list())
    codigos_ncm8 = sorted(set(nomenclador["posicion_ncm8"].to_list()))
    result.posiciones = len(posiciones)
    result.ncm8 = len(codigos_ncm8)
    log.info(
        "Universo del snapshot %s: %d posiciones SIM, %d NCM8",
        snapshot_date,
        result.posiciones,
        result.ncm8,
    )

    if con_intervenciones is None:
        con_intervenciones = es_primer_snapshot_del_mes(snapshot_date)
    endpoints = list(WEEKLY_ENDPOINTS)
    if con_intervenciones:
        endpoints += list(MONTHLY_ENDPOINTS)
    if con_historicos:
        endpoints.append("historicos")
    if solo:
        desconocidos = solo - set(ENDPOINTS)
        if desconocidos:
            raise ValueError(f"Endpoints desconocidos en --only: {sorted(desconocidos)}")
        endpoints = [e for e in ENDPOINTS if e in solo]
    log.info("Endpoints de esta corrida: %s", ", ".join(endpoints))

    writer = RawWriter()
    client_kwargs: dict[str, object] = {}
    if concurrency:
        client_kwargs["concurrency"] = concurrency
    if max_rps is not None:
        client_kwargs["max_rps"] = max_rps

    with connect() as connection:
        fetch_log = FetchLog(connection, snapshot_date)
        async with VuceClient(**client_kwargs) as client:
            if "tree" in endpoints:
                tree_result = await tree.crawl(
                    client, writer, fetch_log, paths, capitulos
                )
                result.por_endpoint["tree"] = tree_result.stats
                _avisar_desvio_universo(posiciones, tree_result, capitulos)

            plan: list[tuple[str, list[Task]]] = []
            if "tributaciones" in endpoints:
                plan.append(("tributaciones", _tasks_tributaciones(posiciones)))
            if "preferencias" in endpoints:
                plan.append(("preferencias", _tasks_preferencias(codigos_ncm8)))
            if "intervenciones" in endpoints:
                plan.append(("intervenciones", _tasks_intervenciones(posiciones)))
            if "historicos" in endpoints:
                plan.append(("historicos", _tasks_historicos(posiciones)))

            for endpoint, tasks in plan:
                result.por_endpoint[endpoint] = await run_tasks(
                    client,
                    writer,
                    fetch_log,
                    paths,
                    endpoint,
                    tasks,
                    limite_segundos=limite_minutos * 60 if limite_minutos else None,
                )
            result.http_stats = dict(client.stats)
        fetch_log.flush()

    return result


def _avisar_desvio_universo(
    posiciones: list[str], tree_result: tree.TreeResult, capitulos: set[str] | None
) -> None:
    hojas = set(tree_result.hojas)
    if capitulos:
        hojas = {h for h in hojas if h[:2] in capitulos}
    esperado = set(posiciones)
    solo_arca = esperado - hojas
    solo_vuce = hojas - esperado
    if solo_arca or solo_vuce:
        log.warning(
            "Universo ARCA vs arbol VUCE difiere: %d solo en ARCA, %d solo en VUCE. "
            "Ejemplos ARCA=%s VUCE=%s",
            len(solo_arca),
            len(solo_vuce),
            sorted(solo_arca)[:5],
            sorted(solo_vuce)[:5],
        )
    else:
        log.info("Universo ARCA y arbol VUCE coinciden exactamente (%d)", len(hojas))


def parse_snapshot(
    snapshot_date: date, capitulos: set[str] | None = None
) -> dict[str, int]:
    """Reconstruye las tablas derivadas de un snapshot desde `data/raw/`."""
    from vuce import parse

    bundle = universe.build(snapshot_date)
    nomenclador = bundle.nomenclador
    if capitulos:
        nomenclador = nomenclador.filter(nomenclador["capitulo"].is_in(list(capitulos)))

    arca_por_posicion = {
        fila["posicion_sim"]: fila for fila in nomenclador.iter_rows(named=True)
    }
    ncm8_a_sim: dict[str, list[str]] = {}
    for posicion, fila in arca_por_posicion.items():
        ncm8_a_sim.setdefault(fila["posicion_ncm8"], []).append(posicion)

    with connect() as connection:
        return parse.materializar(
            connection, snapshot_date, arca_por_posicion, ncm8_a_sim
        )
