"""Parseo de las respuestas crudas hacia las tablas del warehouse.

Corre sobre `data/raw/` y es re-ejecutable sobre snapshots historicos: si
cambia la logica de parseo se puede reconstruir todo sin volver a pedir nada.
Las tablas derivadas se reescriben por fecha de snapshot; el crudo nunca se toca.
"""

from __future__ import annotations

import json
import logging
from collections.abc import Iterator, Sequence
from dataclasses import dataclass
from datetime import date, datetime
from typing import Any

import duckdb

from vuce.config import CLUSTER_LABELS, SnapshotPaths
from vuce.raw import read_endpoint
from vuce.universe import SECCION_POR_CAPITULO

log = logging.getLogger(__name__)

BATCH = 10_000


class ParseError(RuntimeError):
    """Una respuesta guardada no tiene la forma que el parser espera."""


def _num(value: Any) -> float | None:
    if value is None:
        return None
    if isinstance(value, (int, float)):
        return float(value)
    text = str(value).strip()
    if not text:
        return None
    try:
        return float(text)
    except ValueError:
        return None


def _flag(value: Any) -> bool | None:
    if value is None:
        return None
    return bool(value)


def _fecha(value: Any) -> date | None:
    if not value:
        return None
    text = str(value).strip()[:10]
    try:
        return datetime.strptime(text, "%Y-%m-%d").date()
    except ValueError:
        return None


def _payload(record: dict[str, Any]) -> Any:
    """Cuerpo decodificado de un registro crudo exitoso, o None.

    Un HTTP 200 con cuerpo vacio devuelve None, igual que un no-200, porque en
    los dos casos no hay nada que parsear. **No significa "sin datos"**: eso lo
    dice `[]`, que si parsea y devuelve una lista vacia. La diferencia se
    registra aparte, en `clasificar_historicos`. Un cuerpo no vacio que no
    parsea si es un problema y corta la corrida con la posicion que lo causo.
    """
    if record.get("http_code") != 200:
        return None
    cuerpo = str(record["body"]).strip()
    if not cuerpo:
        return None
    try:
        return json.loads(cuerpo)
    except json.JSONDecodeError as exc:
        raise ParseError(
            f"Respuesta no parseable de `{record.get('endpoint')}` para "
            f"{record.get('posicion_sim')}/{record.get('operacion')}: {exc}. "
            f"Primeros 200 caracteres: {cuerpo[:200]!r}"
        ) from exc


def _latest(records: Iterator[dict[str, Any]]) -> dict[tuple[str, str], dict[str, Any]]:
    """Mejor registro por clave: la ultima respuesta que trae cuerpo.

    Tras un corte y reanudacion la misma clave puede aparecer varias veces en
    el shard, y la regla no puede ser "vale la ultima". La API contesta 200 con
    cuerpo vacio de forma intermitente: `3003.90.72.600A` devolvio 1.352
    caracteres de historia el 2026-12-02 y vacio el 2026-12-03, y quedarse con
    la ultima borro su historia entera del panel.

    Un cuerpo con datos es evidencia; un cuerpo vacio es ausencia de evidencia,
    y la ausencia no refuta lo que ya se observo. Si todas las apariciones
    estan vacias se guarda la ultima, que es lo unico que hay.
    """
    out: dict[tuple[str, str], dict[str, Any]] = {}
    for record in records:
        clave = (str(record["posicion_sim"]), str(record["operacion"]))
        previo = out.get(clave)
        if (
            previo is not None
            and not str(record["body"]).strip()
            and str(previo["body"]).strip()
        ):
            continue
        out[clave] = record
    return out


def nivel_definicion(posicion: str) -> str:
    largo = len(posicion.replace(".", ""))
    if largo <= 2:
        return "capitulo"
    if largo <= 4:
        return "partida"
    if largo <= 8:
        return "ncm8"
    return "sim"


# --------------------------------------------------------------------------
# Parsers por endpoint
# --------------------------------------------------------------------------


def parse_tree(paths: SnapshotPaths) -> dict[str, dict[str, Any]]:
    """Hojas SIM del arbol, indexadas por posicion."""
    hojas: dict[str, dict[str, Any]] = {}
    for record in read_endpoint(paths.root, "tree"):
        payload = _payload(record)
        if payload is None:
            continue
        for child in payload.get("data") or []:
            posicion = str(child.get("posicion", "")).strip()
            if len(posicion) == 15 and posicion[-1].isalpha():
                hojas[posicion] = child
    return hojas


def parse_tributaciones(paths: SnapshotPaths, snapshot_date: date) -> list[tuple]:
    filas: list[tuple] = []
    for (posicion, operacion), record in _latest(
        read_endpoint(paths.root, "tributaciones")
    ).items():
        payload = _payload(record)
        if payload is None:
            continue
        for row in payload.get("data") or []:
            cluster = row.get("cluster")
            if cluster is None:
                raise ParseError(f"Fila de tributacion sin cluster: {row!r}")
            definicion = str(row.get("posicion") or "")
            filas.append(
                (
                    snapshot_date,
                    posicion,
                    operacion,
                    int(cluster),
                    row.get("subcluster"),
                    row.get("descripcion"),
                    CLUSTER_LABELS.get(int(cluster)),
                    _num(row.get("valor")),
                    str(row.get("valor")) if row.get("valor") is not None else None,
                    definicion,
                    nivel_definicion(definicion),
                )
            )
    return filas


def parse_preferencias(
    paths: SnapshotPaths, snapshot_date: date, ncm8_a_sim: dict[str, list[str]]
) -> list[tuple]:
    """Las preferencias se piden a nivel NCM8 y se replican a las SIM."""
    filas: list[tuple] = []
    for (codigo, operacion), record in _latest(
        read_endpoint(paths.root, "preferencias")
    ).items():
        payload = _payload(record)
        if payload is None:
            continue
        data = payload.get("data")
        if not isinstance(data, dict):
            continue  # `[]` cuando la posicion no tiene preferencias
        posiciones = ncm8_a_sim.get(codigo, [])
        for clave, entradas in data.items():
            # `reos` trae las reglas de origen del acuerdo, no preferencias.
            # Se ignora aca; el crudo la conserva por si se quiere modelar.
            if clave == "reos":
                continue
            if not isinstance(entradas, list):
                raise ParseError(
                    f"Preferencias de {codigo}/{operacion}: la clave {clave!r} "
                    f"no es una lista sino {type(entradas).__name__}"
                )
            for entrada in entradas:
                pais = entrada.get("pais") or {}
                acuerdo = entrada.get("acuerdo") or {}
                tipo = entrada.get("tipo_preferencia") or {}
                base = (
                    snapshot_date,
                    None,  # posicion_sim, se completa abajo
                    codigo,
                    operacion,
                    acuerdo.get("acuerdo"),
                    acuerdo.get("id"),
                    tipo.get("preferencia"),
                    pais.get("descripcion"),
                    pais.get("id"),
                    pais.get("abrev"),
                    _flag(pais.get("mercosur")),
                    _num(entrada.get("pp")),
                    entrada.get("nomenclatura"),
                    entrada.get("posicion"),
                    entrada.get("obs") or None,
                )
                for posicion in posiciones:
                    filas.append((base[0], posicion, *base[2:]))
    return filas


def _es_prohibicion(descripcion: str | None) -> bool:
    if not descripcion:
        return False
    texto = descripcion.upper()
    return "PROHIBIC" in texto or "PROHIBID" in texto


def parse_intervenciones(paths: SnapshotPaths, snapshot_date: date) -> list[tuple]:
    filas: list[tuple] = []
    vistas: set[tuple[str, str, int]] = set()
    for (posicion, operacion), record in _latest(
        read_endpoint(paths.root, "intervenciones")
    ).items():
        payload = _payload(record)
        if payload is None:
            continue
        for row in payload.get("data") or []:
            regimen = row.get("regimen") or {}
            organismo = regimen.get("organismo_detalle") or {}
            intervencion_id = row.get("id")
            if intervencion_id is None:
                raise ParseError(f"Intervencion sin id: {row!r}")
            clave = (posicion, operacion, int(intervencion_id))
            if clave in vistas:
                continue
            vistas.add(clave)
            descripcion = regimen.get("descripcion")
            filas.append(
                (
                    snapshot_date,
                    posicion,
                    operacion,
                    int(intervencion_id),
                    regimen.get("id"),
                    descripcion,
                    organismo.get("id"),
                    organismo.get("nombre"),
                    row.get("tipo_intervencion"),
                    row.get("tipo_intervencion") == 1,
                    _es_prohibicion(descripcion),
                    _flag(row.get("activa")),
                    row.get("tipo_destinacion"),
                    row.get("estado_mercaderia"),
                    row.get("pais_origen"),
                    row.get("pais_destino"),
                )
            )
    return filas


@dataclass(frozen=True)
class CambioHistorico:
    posicion_sim: str
    fecha: date
    motivo: str
    valores: dict[str, float | None]
    descripcion: str | None
    unidad: str | None


def parse_historicos(paths: SnapshotPaths) -> list[CambioHistorico]:
    """Serie retrospectiva de cambios que publica VUCE (desde 2021)."""
    cambios: list[CambioHistorico] = []
    for (posicion, _), record in _latest(read_endpoint(paths.root, "historicos")).items():
        payload = _payload(record)
        if not isinstance(payload, list):
            continue
        for row in payload:
            fecha = _fecha(row.get("actualizado"))
            if fecha is None:
                continue
            cambios.append(
                CambioHistorico(
                    posicion_sim=posicion,
                    fecha=fecha,
                    motivo=str(row.get("cambio") or ""),
                    valores={
                        "derecho_exportacion": _num(row.get("derechos_exportacion")),
                        "arancel_externo_comun": _num(row.get("arancel_externo_comun")),
                        "derecho_importacion_extrazona": _num(
                            row.get("derechos_importacion_extrazona")
                        ),
                        "derecho_importacion_intrazona": _num(
                            row.get("derechos_importacion_intrazona")
                        ),
                        "reintegro_extrazona": _num(row.get("reintegros_extrazona")),
                        "reintegro_intrazona": _num(row.get("reintegros_intrazona")),
                        "derecho_importacion_especifico_minimo": _num(
                            row.get("derechos_importacion_especifico_minimo")
                        ),
                    },
                    descripcion=row.get("descripcion"),
                    unidad=row.get("unidad"),
                )
            )
    return cambios


ESTADOS_HISTORICOS = ("con_historia", "sin_cambios", "no_medido")


def clasificar_historicos(paths: SnapshotPaths) -> dict[str, tuple[str, int]]:
    """Que contesto el endpoint para cada posicion, no cuantos eventos trajo.

    `[]` es una respuesta: la API afirma que no hay historia registrada. Un
    cuerpo vacio no es una respuesta y no se puede leer como tal; quedo
    demostrado cuando 11 posiciones que en el snapshot 2026-09-10 contestaron
    con historia contestaron vacio en el 2026-12-01.

    Sin esta distincion las dos terminan como cero eventos en el panel y una
    posicion no medida se vuelve indistinguible de una que nunca cambio.
    """
    estados: dict[str, tuple[str, int]] = {}
    for (posicion, _), record in _latest(read_endpoint(paths.root, "historicos")).items():
        payload = _payload(record)
        if not isinstance(payload, list):
            estados[posicion] = ("no_medido", 0)
        elif payload:
            eventos = sum(1 for row in payload if _fecha(row.get("actualizado")) is not None)
            estados[posicion] = ("con_historia", eventos)
        else:
            estados[posicion] = ("sin_cambios", 0)
    return estados


def parse_normativa(paths: SnapshotPaths, snapshot_date: date) -> list[tuple]:
    filas: list[tuple] = []
    for record in read_endpoint(paths.root, "normativa"):
        payload = _payload(record)
        if payload is None:
            continue
        # El fetcher guarda la clave como "<posicion_definicion>|<cluster>".
        clave = str(record["posicion_sim"])
        definicion, separador, cluster_txt = clave.partition("|")
        if not separador:
            raise ParseError(f"Clave de normativa sin cluster: {clave!r}")
        cluster = int(cluster_txt)
        normas = (payload.get("data") or {}).get("normativa") or []
        for orden, norma in enumerate(normas):
            filas.append(
                (
                    definicion,
                    str(record["operacion"]),
                    cluster,
                    orden,
                    norma.get("abreviatura"),
                    norma.get("numero"),
                    norma.get("anio"),
                    norma.get("texto"),
                    norma.get("titulo_resumido"),
                    norma.get("texto_resumido"),
                    norma.get("id_infoleg"),
                    snapshot_date,
                )
            )
    return filas


# --------------------------------------------------------------------------
# Materializacion
# --------------------------------------------------------------------------


class CrudoAusente(RuntimeError):
    """Falta el crudo de un endpoint que la tabla destino ya tiene materializado.

    `_reemplazar` borra por fecha antes de insertar, asi que parsear un
    snapshot con el crudo incompleto vaciaria la tabla en silencio. Pasa
    naturalmente al correr un endpoint suelto en una maquina que no tiene el
    crudo del resto (un runner de CI, por ejemplo). Es un corte, no un dato:
    se aborta antes de tocar el warehouse.
    """


def _hay_crudo(paths: SnapshotPaths, endpoint: str) -> bool:
    directorio = paths.endpoint_dir(endpoint)
    return directorio.is_dir() and any(directorio.glob("*.ndjson.gz"))


def _filas_previas(
    connection: duckdb.DuckDBPyConnection, tabla: str, snapshot_date: date
) -> int:
    return connection.execute(
        f"SELECT COUNT(*) FROM {tabla} WHERE fecha_snapshot = ?", [snapshot_date]
    ).fetchone()[0]


def _reemplazar(
    connection: duckdb.DuckDBPyConnection,
    tabla: str,
    snapshot_date: date,
    filas: Sequence[tuple],
    columnas: int,
    *,
    endpoint: str,
    paths: SnapshotPaths,
) -> int:
    """Reemplaza las filas del snapshot, salvo que el crudo no este.

    Sin crudo y sin filas previas no hay nada que hacer. Sin crudo pero con
    filas previas, borrar seria perder datos ya materializados: se aborta.
    """
    if not filas and not _hay_crudo(paths, endpoint):
        previas = _filas_previas(connection, tabla, snapshot_date)
        if previas:
            raise CrudoAusente(
                f"No hay crudo de `{endpoint}` en {paths.endpoint_dir(endpoint)}, "
                f"pero `{tabla}` ya tiene {previas:,} filas del {snapshot_date}. "
                "Parsear ahora las borraria. Restaura el crudo completo del "
                "snapshot (release `raw-"
                f"{snapshot_date}`) antes de reparsear."
            )
        log.info("  %s: sin crudo y sin filas previas, se omite", tabla)
        return 0
    connection.execute(f"DELETE FROM {tabla} WHERE fecha_snapshot = ?", [snapshot_date])
    if filas:
        marcadores = ", ".join("?" * columnas)
        for inicio in range(0, len(filas), BATCH):
            connection.executemany(
                f"INSERT INTO {tabla} VALUES ({marcadores})",
                filas[inicio : inicio + BATCH],
            )
    connection.commit()
    log.info("  %s: %d filas", tabla, len(filas))
    return len(filas)


def _fila_snapshot(
    snapshot_date: date,
    posicion: str,
    operacion: str,
    hoja: dict[str, Any],
    arca: dict[str, Any],
    tributos: dict[int, float | None],
    intervenciones: tuple[int, int, bool] | None,
) -> tuple:
    """Arma la fila ancha de `snapshots` para una posicion y una operacion.

    Cada columna tributaria se llena solo en la operacion a la que aplica: un
    NULL en `derecho_exportacion` de una fila de importacion significa "no
    corresponde", no "no se pudo obtener". La verdad completa y sin recortes
    esta en la tabla `tributos`.

    Cuando `tributaciones` no devolvio el concepto se cae al valor del arbol
    del nomenclador, que es la misma alicuota efectiva (RECON.md seccion 5.1).
    """
    # `None` = las intervenciones no se consultaron para esta posicion en este
    # snapshot. Es distinto de "no tiene": va NULL, no cero.
    if intervenciones is None:
        obligatorias = optativas = None
        prohibicion = None
        tiene_intervenciones = None
    else:
        obligatorias, optativas, prohibicion = intervenciones
        tiene_intervenciones = obligatorias + optativas > 0
    capitulo = posicion[:2]
    es_importacion = operacion == "I"
    es_exportacion = operacion == "E"

    def tributo(cluster: int, operacion_aplicable: bool, respaldo: Any = None) -> float | None:
        if not operacion_aplicable:
            return None
        valor = tributos.get(cluster)
        return valor if valor is not None else _num(respaldo)

    return (
        snapshot_date,
        posicion,
        operacion,
        posicion[:10].replace(".", ""),
        posicion[11:14],
        posicion[14],
        hoja.get("descripcion") or arca.get("descripcion_arca"),
        capitulo,
        SECCION_POR_CAPITULO.get(capitulo),
        hoja.get("unidad") or arca.get("unidad_medida"),
        tributo(6, es_importacion, hoja.get("derechos_importacion_extrazona")),
        tributo(5, es_importacion, hoja.get("derechos_importacion_intrazona")),
        tributo(3, es_importacion, hoja.get("arancel_externo_comun")),
        arca.get("arancel_externo_comun_base") if es_importacion else None,
        _num(hoja.get("derechos_importacion_especifico_minimo")) if es_importacion else None,
        tributo(4, es_exportacion, hoja.get("derechos_exportacion")),
        _num(hoja.get("derecho_exportacion_adicional")) if es_exportacion else None,
        tributo(36, es_importacion),
        tributo(43, es_exportacion, hoja.get("reintegros_extrazona")),
        tributo(16, es_exportacion, hoja.get("reintegros_intrazona")),
        tributo(13, es_importacion),
        tributo(14, es_importacion),
        tributo(15, es_importacion),
        tributo(12, es_importacion),
        tributo(11, es_importacion),
        _flag(hoja.get("la")),
        tiene_intervenciones,
        obligatorias,
        optativas,
        prohibicion,
        _flag(hoja.get("dumping")),
        _flag(hoja.get("bk")),
        _flag(hoja.get("bit")),
        _fecha(hoja.get("actualizado")),
    )


def materializar(
    connection: duckdb.DuckDBPyConnection,
    snapshot_date: date,
    arca_por_posicion: dict[str, dict[str, Any]],
    ncm8_a_sim: dict[str, list[str]],
) -> dict[str, int]:
    """Reconstruye todas las tablas derivadas de un snapshot desde `data/raw/`."""
    paths = SnapshotPaths(snapshot_date)
    conteos: dict[str, int] = {}

    hojas = parse_tree(paths)
    log.info("Parseo del snapshot %s", snapshot_date)

    filas_tributos = parse_tributaciones(paths, snapshot_date)
    conteos["tributos"] = _reemplazar(
        connection, "tributos", snapshot_date, filas_tributos, 11,
        endpoint="tributaciones", paths=paths,
    )

    filas_pref = parse_preferencias(paths, snapshot_date, ncm8_a_sim)
    conteos["preferencias"] = _reemplazar(
        connection, "preferencias", snapshot_date, filas_pref, 15,
        endpoint="preferencias", paths=paths,
    )

    filas_interv = parse_intervenciones(paths, snapshot_date)
    conteos["intervenciones"] = _reemplazar(
        connection, "intervenciones", snapshot_date, filas_interv, 16,
        endpoint="intervenciones", paths=paths,
    )

    # Indices para armar la tabla ancha.
    tributos_por_clave: dict[tuple[str, str], dict[int, float | None]] = {}
    for fila in filas_tributos:
        tributos_por_clave.setdefault((fila[1], fila[2]), {})[fila[3]] = fila[7]

    interv_por_clave: dict[tuple[str, str], list[int]] = {}
    for fila in filas_interv:
        acumulado = interv_por_clave.setdefault((fila[1], fila[2]), [0, 0, 0])
        if fila[9]:
            acumulado[0] += 1
        else:
            acumulado[1] += 1
        if fila[10]:
            acumulado[2] = 1

    interv_consultadas = _claves_consultadas(paths, "intervenciones")

    filas_snapshot: list[tuple] = []
    filas_nomenclador: list[tuple] = []
    for posicion, arca in arca_por_posicion.items():
        hoja = hojas.get(posicion, {})
        capitulo = posicion[:2]
        filas_nomenclador.append(
            (
                snapshot_date,
                posicion,
                posicion[:10].replace(".", ""),
                posicion[11:14],
                posicion[14],
                capitulo,
                SECCION_POR_CAPITULO.get(capitulo),
                hoja.get("descripcion") or arca.get("descripcion_arca"),
                hoja.get("unidad") or arca.get("unidad_medida"),
                None,
                "arca" if not hoja else "vuce",
                "vigente",
            )
        )
        for operacion in ("I", "E"):
            if (posicion, operacion) in interv_consultadas:
                conteo = interv_por_clave.get((posicion, operacion), [0, 0, 0])
                intervenciones = (conteo[0], conteo[1], bool(conteo[2]))
            else:
                intervenciones = None
            filas_snapshot.append(
                _fila_snapshot(
                    snapshot_date,
                    posicion,
                    operacion,
                    hoja,
                    arca,
                    tributos_por_clave.get((posicion, operacion), {}),
                    intervenciones,
                )
            )

    conteos["snapshots"] = _reemplazar(
        connection, "snapshots", snapshot_date, filas_snapshot, 34,
        endpoint="tributaciones", paths=paths,
    )

    if not filas_nomenclador and not _hay_crudo(paths, "tree"):
        previas = _filas_previas(connection, "nomenclador", snapshot_date)
        if previas:
            raise CrudoAusente(
                f"No hay crudo de `tree` en {paths.endpoint_dir('tree')}, pero "
                f"`nomenclador` ya tiene {previas:,} filas del {snapshot_date}. "
                "Parsear ahora las borraria. Restaura el crudo completo del "
                f"snapshot (release `raw-{snapshot_date}`) antes de reparsear."
            )
    connection.execute(
        "DELETE FROM nomenclador WHERE fecha_snapshot = ?", [snapshot_date]
    )
    for inicio in range(0, len(filas_nomenclador), BATCH):
        connection.executemany(
            "INSERT INTO nomenclador VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            filas_nomenclador[inicio : inicio + BATCH],
        )
    connection.commit()
    conteos["nomenclador"] = len(filas_nomenclador)
    log.info("  nomenclador: %d filas", len(filas_nomenclador))

    conteos["historicos_nomenclador"] = materializar_historicos(
        connection, paths, snapshot_date
    )

    _marcar_altas_bajas(connection, snapshot_date)
    return conteos


def materializar_historicos(
    connection: duckdb.DuckDBPyConnection, paths: SnapshotPaths, snapshot_date: date
) -> int:
    """Vuelca la serie retrospectiva. Es acumulativa entre snapshots: se
    reemplaza por posicion, no por fecha de snapshot.

    Deja tambien la cobertura: que contesto el endpoint para cada posicion. Va
    junto y no en otro paso porque se lee el mismo crudo y porque una serie sin
    su cobertura no se puede interpretar: no se sabe que posiciones no cambiaron
    y cuales no se midieron.
    """
    _guardar_cobertura(connection, paths, snapshot_date)
    cambios = parse_historicos(paths)
    if not cambios:
        return 0
    posiciones = sorted({c.posicion_sim for c in cambios})
    for inicio in range(0, len(posiciones), BATCH):
        lote = posiciones[inicio : inicio + BATCH]
        marcadores = ", ".join("?" * len(lote))
        connection.execute(
            f"DELETE FROM historicos_nomenclador WHERE posicion_sim IN ({marcadores})",
            lote,
        )
    filas = [
        (
            c.posicion_sim,
            c.fecha,
            c.motivo,
            c.descripcion,
            c.unidad,
            c.valores["derecho_exportacion"],
            c.valores["arancel_externo_comun"],
            c.valores["derecho_importacion_extrazona"],
            c.valores["derecho_importacion_intrazona"],
            c.valores["reintegro_extrazona"],
            c.valores["reintegro_intrazona"],
            c.valores["derecho_importacion_especifico_minimo"],
            snapshot_date,
        )
        for c in {(c.posicion_sim, c.fecha): c for c in cambios}.values()
    ]
    for inicio in range(0, len(filas), BATCH):
        connection.executemany(
            "INSERT INTO historicos_nomenclador VALUES "
            "(?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            filas[inicio : inicio + BATCH],
        )
    connection.commit()
    log.info("  historicos_nomenclador: %d filas", len(filas))
    return len(filas)


def _guardar_cobertura(
    connection: duckdb.DuckDBPyConnection, paths: SnapshotPaths, snapshot_date: date
) -> None:
    estados = clasificar_historicos(paths)
    if not estados:
        return
    connection.execute(
        "DELETE FROM historicos_cobertura WHERE fecha_snapshot = ?", [snapshot_date]
    )
    filas = [
        (snapshot_date, posicion, estado, eventos)
        for posicion, (estado, eventos) in sorted(estados.items())
    ]
    for inicio in range(0, len(filas), BATCH):
        connection.executemany(
            "INSERT INTO historicos_cobertura VALUES (?, ?, ?, ?)",
            filas[inicio : inicio + BATCH],
        )
    connection.commit()
    from collections import Counter

    conteo = Counter(estado for estado, _ in estados.values())
    log.info(
        "  historicos_cobertura: %s",
        ", ".join(f"{k}={conteo.get(k, 0)}" for k in ESTADOS_HISTORICOS),
    )


def _claves_consultadas(paths: SnapshotPaths, endpoint: str) -> set[tuple[str, str]]:
    """(posicion, operacion) con respuesta exitosa guardada para ese endpoint.

    Permite distinguir "se consulto y no hay nada" de "no se consulto", que en
    un snapshot parcial son cosas muy distintas."""
    return {
        (str(r["posicion_sim"]), str(r["operacion"]))
        for r in read_endpoint(paths.root, endpoint)
        if r.get("http_code") == 200
    }


def marcar_altas_bajas(
    connection: duckdb.DuckDBPyConnection, snapshot_date: date
) -> tuple[int, int]:
    """Marca altas contra el snapshot previo y registra las bajas.

    Una posicion solo puede darse de baja si en el snapshot previo estaba
    **viva**. Sin esa condicion la baja se reinscribia en cada snapshot
    posterior: la consulta leia todas las filas del snapshot previo, incluidas
    sus propias filas `baja`, y volvia a insertarlas. En el snapshot del
    2026-12-06 reaparecieron las dos bajas del 2026-12-01, y el reporte anuncio
    dos bajas en una semana en que no se dio de baja nada. Repetido todas las
    semanas, cualquier serie de "bajas por periodo" sale inventada.

    La misma condicion hace falta para las altas: una posicion que se dio de
    baja y despues vuelve tiene que contarse como alta, y comparar contra el
    snapshot previo sin filtrar sus bajas la dejaba pasar sin marcar.

    Es idempotente: recalcula los eventos del snapshot desde cero, asi que se
    puede correr suelta sobre un snapshot ya materializado para corregirlo sin
    reparsear el crudo.
    """
    previo = connection.execute(
        "SELECT max(fecha_snapshot) FROM nomenclador WHERE fecha_snapshot < ?",
        [snapshot_date],
    ).fetchone()
    if not previo or previo[0] is None:
        return (0, 0)
    fecha_previa = previo[0]

    connection.execute(
        "DELETE FROM nomenclador WHERE fecha_snapshot = ? AND evento = 'baja'",
        [snapshot_date],
    )
    connection.execute(
        "UPDATE nomenclador SET evento = 'vigente' WHERE fecha_snapshot = ?",
        [snapshot_date],
    )
    altas = connection.execute(
        """
        UPDATE nomenclador SET evento = 'alta'
        WHERE fecha_snapshot = ?
          AND posicion_sim NOT IN (
              SELECT posicion_sim FROM nomenclador
              WHERE fecha_snapshot = ? AND evento <> 'baja'
          )
        """,
        [snapshot_date, fecha_previa],
    ).fetchone()
    bajas = connection.execute(
        """
        INSERT INTO nomenclador
        SELECT ?::DATE, posicion_sim, posicion_ncm8, sufijo, letra_verificadora,
               capitulo, seccion, descripcion, unidad_medida, unidad_medida_desc,
               fuente, 'baja'
        FROM nomenclador
        WHERE fecha_snapshot = ? AND evento <> 'baja'
          AND posicion_sim NOT IN (
              SELECT posicion_sim FROM nomenclador
              WHERE fecha_snapshot = ? AND evento <> 'baja'
          )
        """,
        [snapshot_date, fecha_previa, snapshot_date],
    ).fetchone()
    connection.commit()
    return (
        int(altas[0]) if altas else 0,
        int(bajas[0]) if bajas else 0,
    )


_marcar_altas_bajas = marcar_altas_bajas
