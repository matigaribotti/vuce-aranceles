"""Fetcher async con rate limiting, reintentos y checkpointing en `fetch_log`.

Reanudable: al reejecutar un snapshot no se vuelve a pedir lo que ya se
descargo con exito ni lo que fallo de forma definitiva (un 4xx no reintentable).
Si se corta a mitad de corrida, la reejecucion retoma donde iba.
"""

from __future__ import annotations

import asyncio
import logging
import time
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date, datetime, timezone

import duckdb

from vuce.config import SnapshotPaths
from vuce.http import EndpointDegradado, Fetched, VuceClient
from vuce.raw import RawWriter, build_record

log = logging.getLogger(__name__)

STATUS_OK = "ok"
STATUS_PERMANENTE = "permanente"
STATUS_AGOTADO = "agotado"
STATUS_BLOQUEADO = "bloqueado"

# Estados que no se reintentan en una reejecucion del mismo snapshot.
TERMINAL_STATUS: frozenset[str] = frozenset({STATUS_OK, STATUS_PERMANENTE})


@dataclass(frozen=True)
class Task:
    endpoint: str
    posicion_sim: str
    operacion: str
    path: str
    shard_key: str

    @property
    def key(self) -> tuple[str, str]:
        return (self.posicion_sim, self.operacion)


@dataclass
class Stats:
    total: int = 0
    ok: int = 0
    permanente: int = 0
    agotado: int = 0
    bloqueado: int = 0
    saltados: int = 0
    segundos: float = 0.0
    incompleto: bool = False
    degradado: bool = False

    def resumen(self) -> str:
        rate = self.ok / self.segundos if self.segundos else 0.0
        sufijo = " [INCOMPLETO: falta reejecutar]" if self.incompleto else ""
        return (
            f"ok={self.ok} permanente={self.permanente} agotado={self.agotado} "
            f"saltados={self.saltados} en {self.segundos:.0f}s ({rate:.1f} req/s){sufijo}"
        )


def classify(fetched: Fetched) -> str:
    if fetched.http_code == 200:
        return STATUS_OK
    if fetched.http_code == 403:
        # Bloqueo del WAF, no un problema de esta posicion. Nunca terminal.
        return STATUS_BLOQUEADO
    if 400 <= fetched.http_code < 500:
        return STATUS_PERMANENTE
    return STATUS_AGOTADO


class FetchLog:
    """Buffer de escritura sobre `fetch_log`, con lectura de lo ya hecho."""

    def __init__(
        self,
        connection: duckdb.DuckDBPyConnection,
        snapshot_date: date,
        flush_every: int = 500,
    ) -> None:
        self._connection = connection
        self._snapshot_date = snapshot_date
        self._flush_every = flush_every
        self._buffer: list[tuple[object, ...]] = []

    def completed(self, endpoint: str) -> set[tuple[str, str]]:
        rows = self._connection.execute(
            "SELECT posicion_sim, operacion FROM fetch_log "
            "WHERE snapshot_date = ? AND endpoint = ? AND status IN ('ok', 'permanente')",
            [self._snapshot_date, endpoint],
        ).fetchall()
        return {(str(a), str(b)) for a, b in rows}

    def record(self, task: Task, fetched: Fetched, raw_path: str) -> None:
        self._buffer.append(
            (
                self._snapshot_date,
                task.endpoint,
                task.posicion_sim,
                task.operacion,
                classify(fetched),
                fetched.http_code,
                raw_path,
                fetched.sha256,
                fetched.attempts,
                datetime.now(timezone.utc),
            )
        )
        if len(self._buffer) >= self._flush_every:
            self.flush()

    def purgar_no_terminales(self, endpoint: str) -> int:
        """Borra las filas `agotado` de un endpoint antes de reintentarlas.

        Sin esto, una request que fallo en una corrida y salio bien en la
        siguiente dejaria dos filas para la misma clave y la cobertura
        reportada quedaria inflada."""
        fila = self._connection.execute(
            "SELECT count(*) FROM fetch_log WHERE snapshot_date = ? "
            "AND endpoint = ? AND status NOT IN ('ok', 'permanente')",
            [self._snapshot_date, endpoint],
        ).fetchone()
        n = int(fila[0]) if fila else 0
        if n:
            self._connection.execute(
                "DELETE FROM fetch_log WHERE snapshot_date = ? "
                "AND endpoint = ? AND status NOT IN ('ok', 'permanente')",
                [self._snapshot_date, endpoint],
            )
            self._connection.commit()
        return n

    def flush(self) -> None:
        if not self._buffer:
            return
        self._connection.executemany(
            "INSERT INTO fetch_log VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            self._buffer,
        )
        self._connection.commit()
        self._buffer.clear()


async def run_tasks(
    client: VuceClient,
    writer: RawWriter,
    fetch_log: FetchLog,
    paths: SnapshotPaths,
    endpoint: str,
    tasks: Sequence[Task],
    *,
    log_every: int = 2000,
    limite_segundos: float | None = None,
) -> Stats:
    stats = Stats(total=len(tasks))
    purgadas = fetch_log.purgar_no_terminales(endpoint)
    if purgadas:
        log.info("[%s] %d requests fallidas de una corrida previa se reintentan", endpoint, purgadas)
    done = fetch_log.completed(endpoint)
    pending = [task for task in tasks if task.key not in done]
    stats.saltados = len(tasks) - len(pending)
    if stats.saltados:
        log.info(
            "[%s] %d/%d ya estaban en fetch_log, se retoma con %d",
            endpoint,
            stats.saltados,
            len(tasks),
            len(pending),
        )
    if not pending:
        return stats

    started = time.monotonic()
    vence = started + limite_segundos if limite_segundos else None
    counter = 0
    agotado_el_tiempo = False
    lock = asyncio.Lock()

    async def worker(task: Task) -> None:
        nonlocal counter, agotado_el_tiempo
        if vence is not None and time.monotonic() > vence:
            agotado_el_tiempo = True
            return
        fetched = await client.get(task.path)
        shard = paths.shard(endpoint, task.shard_key)
        record = build_record(
            {"posicion_sim": task.posicion_sim, "operacion": task.operacion},
            fetched,
            endpoint,
        )
        await writer.append(shard, record)
        status = classify(fetched)
        async with lock:
            fetch_log.record(task, fetched, paths.relative(shard))
            setattr(stats, status, getattr(stats, status) + 1)
            counter += 1
            if counter % log_every == 0:
                elapsed = time.monotonic() - started
                log.info(
                    "[%s] %d/%d  %.1f req/s  ok=%d agotado=%d",
                    endpoint,
                    counter,
                    len(pending),
                    counter / elapsed,
                    stats.ok,
                    stats.agotado,
                )

    try:
        await _gather_bounded(worker, pending)
    except EndpointDegradado as exc:
        stats.degradado = True
        log.error("[%s] %s", endpoint, exc)
    fetch_log.flush()
    stats.segundos = time.monotonic() - started
    stats.incompleto = agotado_el_tiempo or stats.degradado
    if stats.degradado:
        log.warning(
            "[%s] abandonado con %d requests pendientes para no insistir "
            "contra un endpoint caido. Reejecutar el mismo comando lo retoma",
            endpoint,
            len(pending) - counter,
        )
    if agotado_el_tiempo:
        restantes = len(pending) - counter
        log.warning(
            "[%s] se agoto el presupuesto de %.0f min con %d requests pendientes. "
            "Reejecutar el mismo comando retoma donde quedo",
            endpoint,
            (limite_segundos or 0) / 60,
            restantes,
        )
    log.info("[%s] %s", endpoint, stats.resumen())
    return stats


async def _gather_bounded(worker, tasks: Sequence[Task]) -> None:
    """El limite real de concurrencia lo pone el semaforo del cliente; esto
    solo evita materializar cientos de miles de corrutinas a la vez."""
    chunk = 2000
    for start in range(0, len(tasks), chunk):
        await asyncio.gather(*(worker(task) for task in tasks[start : start + chunk]))


def chapter_of(posicion: str) -> str:
    return posicion[:2]
