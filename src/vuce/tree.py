"""Crawl del arbol del nomenclador de VUCE.

`/posiciones/siguienteHijo/{nodo}` devuelve los hijos de un nodo y, en el
ultimo nivel, las hojas SIM con el registro arancelario completo. Es la unica
fuente de las alicuotas **efectivas** del nomenclador (`/cice/posicion` publica
las base, ver RECON.md seccion 5.1) y ademas trae los flags `la`, `bk`, `bit`,
`dumping` y la fecha `actualizado` de cada posicion.

Medido: 14.357 requests, 641 s a concurrencia 5 para las 33.036 posiciones.
"""

from __future__ import annotations

import asyncio
import json
import logging
import re
import time
from dataclasses import dataclass, field

from vuce.fetch import FetchLog, Stats, Task, classify
from vuce.config import SnapshotPaths
from vuce.http import VuceClient
from vuce.raw import RawWriter, build_record, read_endpoint

log = logging.getLogger(__name__)

SIM_RE = re.compile(r"^\d{4}\.\d{2}\.\d{2}\.\d{3}[A-Z]$")
ROOT_NODE = "__root__"
MAX_DEPTH = 12


class TreeError(RuntimeError):
    """El arbol no tiene la forma esperada."""


@dataclass
class TreeResult:
    hojas: dict[str, dict[str, object]] = field(default_factory=dict)
    nodos: int = 0
    stats: Stats = field(default_factory=Stats)


def _shard_key(node: str) -> str:
    return node[:2] if node[:2].isdigit() else "secciones"


def _path(node: str) -> str:
    return (
        "/posiciones/siguienteHijo"
        if node == ROOT_NODE
        else f"/posiciones/siguienteHijo/{node}"
    )


def _children(body: str) -> list[dict[str, object]]:
    payload = json.loads(body)
    data = payload.get("data")
    if data is None:
        return []
    if not isinstance(data, list):
        raise TreeError(f"`data` no es una lista: {type(data).__name__}")
    return data


def _load_cache(paths: SnapshotPaths) -> dict[str, str]:
    """Respuestas ya guardadas en el snapshot, para reanudar sin repedirlas."""
    cache: dict[str, str] = {}
    for record in read_endpoint(paths.root, "tree"):
        if record.get("http_code") == 200:
            cache[str(record["posicion_sim"])] = str(record["body"])
    return cache


async def crawl(
    client: VuceClient,
    writer: RawWriter,
    fetch_log: FetchLog,
    paths: SnapshotPaths,
    capitulos: set[str] | None = None,
) -> TreeResult:
    result = TreeResult()
    cache = _load_cache(paths)
    if cache:
        log.info("[tree] %d nodos ya presentes en el snapshot, se reutilizan", len(cache))

    started = time.monotonic()
    visitados: set[str] = set()
    frontera = [ROOT_NODE]

    for nivel in range(MAX_DEPTH):
        if not frontera:
            break
        nuevos: list[str] = []
        pendientes = [n for n in frontera if n not in cache]

        if pendientes:
            tasks = [
                Task("tree", node, "-", _path(node), _shard_key(node))
                for node in pendientes
            ]
            await _fetch_nodes(client, writer, fetch_log, paths, tasks, cache, result)

        for node in frontera:
            body = cache.get(node)
            if body is None:
                continue
            result.nodos += 1
            for child in _children(body):
                posicion = str(child.get("posicion", "")).strip()
                if not posicion:
                    continue
                if SIM_RE.match(posicion):
                    result.hojas[posicion] = child
                else:
                    key = posicion.replace(".", "")
                    if capitulos is not None and key[:2].isdigit():
                        if key[:2] not in capitulos:
                            continue
                    if key not in visitados:
                        visitados.add(key)
                        nuevos.append(key)

        log.info(
            "[tree] nivel %d: %d nodos nuevos, %d hojas acumuladas (%.0fs)",
            nivel,
            len(nuevos),
            len(result.hojas),
            time.monotonic() - started,
        )
        frontera = nuevos
    else:
        raise TreeError(
            f"El arbol supero {MAX_DEPTH} niveles; posible ciclo en siguienteHijo"
        )

    fetch_log.flush()
    result.stats.segundos = time.monotonic() - started
    log.info(
        "[tree] %d nodos, %d hojas SIM en %.0fs",
        result.nodos,
        len(result.hojas),
        result.stats.segundos,
    )
    return result


async def _fetch_nodes(
    client: VuceClient,
    writer: RawWriter,
    fetch_log: FetchLog,
    paths: SnapshotPaths,
    tasks: list[Task],
    cache: dict[str, str],
    result: TreeResult,
) -> None:
    lock = asyncio.Lock()

    async def worker(task: Task) -> None:
        fetched = await client.get(task.path)
        shard = paths.shard("tree", task.shard_key)
        await writer.append(
            shard,
            build_record(
                {"posicion_sim": task.posicion_sim, "operacion": "-"}, fetched, "tree"
            ),
        )
        status = classify(fetched)
        async with lock:
            fetch_log.record(task, fetched, paths.relative(shard))
            setattr(result.stats, status, getattr(result.stats, status) + 1)
            result.stats.total += 1
            if fetched.ok:
                cache[task.posicion_sim] = fetched.body

    chunk = 2000
    for start in range(0, len(tasks), chunk):
        await asyncio.gather(*(worker(t) for t in tasks[start : start + chunk]))
