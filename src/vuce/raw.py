"""Persistencia de las respuestas crudas.

Regla del proyecto: se guarda SIEMPRE la respuesta cruda antes de parsear, y
ningun snapshot previo se sobrescribe ni se borra.

Se guarda en shards NDJSON comprimidos (un shard por capitulo y endpoint) en
lugar de un archivo por request. Un snapshot son ~167.000 requests; 167.000
archivos chicos son inmanejables en Windows, en Dropbox y en cualquier backup.
Cada linea conserva el cuerpo textual exacto de la respuesta, asi que el crudo
sigue siendo crudo.

El formato aprovecha que los miembros gzip concatenados forman un gzip valido:
se puede appendear sin reescribir el archivo, lo que hace la corrida reanudable.
"""

from __future__ import annotations

import asyncio
import gzip
import json
from collections.abc import Iterator
from pathlib import Path

from vuce.http import Fetched


class RawWriter:
    """Escribe respuestas crudas en shards gzip, appendeando por miembro."""

    def __init__(self) -> None:
        self._locks: dict[Path, asyncio.Lock] = {}

    def _lock_for(self, path: Path) -> asyncio.Lock:
        if path not in self._locks:
            self._locks[path] = asyncio.Lock()
        return self._locks[path]

    async def append(self, path: Path, record: dict[str, object]) -> None:
        line = json.dumps(record, ensure_ascii=False, separators=(",", ":"))
        blob = gzip.compress((line + "\n").encode("utf-8"), mtime=0)
        async with self._lock_for(path):
            path.parent.mkdir(parents=True, exist_ok=True)
            await asyncio.to_thread(_append_bytes, path, blob)


def _append_bytes(path: Path, blob: bytes) -> None:
    with path.open("ab") as handle:
        handle.write(blob)


def build_record(
    key: dict[str, object], fetched: Fetched, endpoint: str
) -> dict[str, object]:
    return {
        "endpoint": endpoint,
        **key,
        "url": fetched.url,
        "http_code": fetched.http_code,
        "fetched_at": fetched.fetched_at,
        "attempts": fetched.attempts,
        "sha256": fetched.sha256,
        "body": fetched.body,
    }


def read_shard(path: Path) -> Iterator[dict[str, object]]:
    """Lee un shard. Si hubo reintentos tras un corte puede haber claves
    repetidas; el parser se queda con la ultima aparicion."""
    if not path.exists():
        return
    with gzip.open(path, "rt", encoding="utf-8") as handle:
        for line in handle:
            line = line.strip()
            if line:
                yield json.loads(line)


def read_endpoint(snapshot_root: Path, endpoint: str) -> Iterator[dict[str, object]]:
    directory = snapshot_root / endpoint
    if not directory.is_dir():
        return
    for path in sorted(directory.glob("*.ndjson.gz")):
        yield from read_shard(path)


class CrudoIlegible(RuntimeError):
    """Hay shards que no se pueden leer como gzip.

    Importa detectarlo antes de una corrida larga y no al parsear: un crudo
    que viaja entre maquinas puede llegar roto, y descubrirlo recien al
    rematerializar tira a la basura las horas de descarga que ya se hicieron.

    Caso real del 2026-12-02: el tar del crudo se armo en macOS sobre archivos
    con atributos extendidos de Dropbox, asi que incluyo 699 companeros
    AppleDouble `._*.ndjson.gz`. macOS los absorbe al desempaquetar; GNU tar
    los escribe como archivos comunes, y `._01.ndjson.gz` entra en el glob de
    shards y empieza con la firma 00 05 16 07 en vez de la de gzip.
    """


def verificar_shards(snapshot_root: Path) -> dict[str, int]:
    """Lee cada shard del snapshot y devuelve cuantas lineas tiene cada endpoint.

    Leer es la unica verificacion que vale: el tamanio y la cantidad de
    archivos no distinguen un shard sano de uno truncado.
    """
    if not snapshot_root.is_dir():
        raise CrudoIlegible(f"No existe el crudo en {snapshot_root}")
    conteos: dict[str, int] = {}
    ilegibles: list[str] = []
    for directory in sorted(p for p in snapshot_root.iterdir() if p.is_dir()):
        lineas = 0
        for path in sorted(directory.glob("*.ndjson.gz")):
            try:
                lineas += sum(1 for _ in read_shard(path))
            except (OSError, gzip.BadGzipFile, json.JSONDecodeError) as exc:
                ilegibles.append(f"{path.name} en {directory.name}: {exc}")
        conteos[directory.name] = lineas
    if ilegibles:
        raise CrudoIlegible(
            f"{len(ilegibles)} shards ilegibles en {snapshot_root}:\n  "
            + "\n  ".join(ilegibles[:20])
        )
    return conteos
