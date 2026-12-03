"""Construccion de la tabla `vigencias`.

Es la tabla principal para analisis econometrico: una fila por posicion x
operacion x combinacion de alicuotas, con `valid_from` / `valid_to`
(NULL = vigente).

Se arma con dos fuentes encadenadas:

1. `historicos_nomenclador`, la serie retrospectiva que publica VUCE desde 2021.
   Cubre solo las variables del nomenclador; las columnas tributarias
   (IVA, percepciones, tasa de estadistica) quedan en NULL porque en ese tramo
   **no fueron observadas**, no porque valgan cero.
2. Los snapshots propios, que a partir del primero traen el vector completo.

El corte entre las dos fuentes genera un intervalo nuevo en la fecha del primer
snapshot. La columna `fuente_vigencia` permite identificarlo y descartarlo si
el analisis lo requiere.
"""

from __future__ import annotations

import hashlib
import logging
from collections import defaultdict
from datetime import date

import duckdb

log = logging.getLogger(__name__)

# Columnas del vector de estado, en el orden en que van a `vigencias`.
COLUMNAS = (
    "derecho_importacion_extrazona",
    "derecho_importacion_intrazona",
    "arancel_externo_comun",
    "derecho_importacion_especifico_minimo",
    "derecho_exportacion",
    "tasa_estadistica",
    "reintegro_extrazona",
    "reintegro_intrazona",
    "iva",
    "iva_adicional",
    "percepcion_ganancias",
    "percepcion_iibb",
)

_COLUMNAS_IMPORTACION = {
    "derecho_importacion_extrazona",
    "derecho_importacion_intrazona",
    "arancel_externo_comun",
    "derecho_importacion_especifico_minimo",
}
_COLUMNAS_EXPORTACION = {
    "derecho_exportacion",
    "reintegro_extrazona",
    "reintegro_intrazona",
}


def _hash(valores: tuple[float | None, ...], unidad: str | None) -> str:
    partes = [("" if v is None else f"{v:.6f}") for v in valores]
    partes.append(unidad or "")
    return hashlib.sha256("|".join(partes).encode("utf-8")).hexdigest()[:32]


def _estado_desde_historico(fila: dict[str, object], operacion: str) -> tuple:
    """Vector de estado de un evento retrospectivo, recortado a la operacion."""
    valores: list[float | None] = []
    for columna in COLUMNAS:
        if operacion == "I" and columna not in _COLUMNAS_IMPORTACION:
            valores.append(None)
        elif operacion == "E" and columna not in _COLUMNAS_EXPORTACION:
            valores.append(None)
        else:
            valores.append(fila.get(columna))  # type: ignore[arg-type]
    return tuple(valores)


def _colapsar_misma_fecha(lista: list[tuple]) -> list[tuple]:
    """Deja un solo evento por fecha, el ultimo, sobre una lista ya ordenada.

    Un mismo dia puede traer dos estados distintos: VUCE fecha un cambio
    retrospectivo justo el dia de un snapshot propio. El evento retrospectivo
    trae solo las variables del nomenclador y el snapshot trae el vector
    completo, asi que son estados distintos con la misma fecha, y `vigencias`
    tiene clave primaria (posicion, operacion, valid_from). Asi corto la corrida
    47003615257.

    Un intervalo de duracion cero no es un estado observable, asi que gana el
    ultimo del dia, que por el orden de los eventos es el del snapshot: es el
    vector completo y es observacion propia. El motivo se conserva del evento
    que lo trae, porque explica el cambio que arranca ese dia y el snapshot no
    lo registra.

    Colapsar antes de armar los intervalos y no durante evita un caso borde:
    si el estado del snapshot coincide con el del intervalo anterior, el cambio
    nunca existio y el intervalo no debe partirse. El bucle que sigue ya
    descarta hashes repetidos consecutivos, pero solo si los ve consecutivos.
    """
    colapsados: list[tuple] = []
    for evento in lista:
        if colapsados and colapsados[-1][0] == evento[0]:
            motivo = evento[6] if evento[6] is not None else colapsados[-1][6]
            colapsados[-1] = (*evento[:6], motivo)
        else:
            colapsados.append(evento)
    return colapsados


def construir(connection: duckdb.DuckDBPyConnection) -> int:
    connection.execute("DELETE FROM vigencias")

    ncm8_por_posicion: dict[str, str] = {
        str(p): str(n)
        for p, n in connection.execute(
            "SELECT DISTINCT posicion_sim, posicion_ncm8 FROM snapshots"
        ).fetchall()
    }

    eventos: dict[tuple[str, str], list[tuple]] = defaultdict(list)

    columnas_hist = (
        "derecho_importacion_extrazona, derecho_importacion_intrazona, "
        "arancel_externo_comun, derecho_importacion_especifico_minimo, "
        "derecho_exportacion, reintegro_extrazona, reintegro_intrazona"
    )
    for fila in connection.execute(
        f"SELECT posicion_sim, fecha, motivo, descripcion, unidad_medida, {columnas_hist} "
        "FROM historicos_nomenclador ORDER BY posicion_sim, fecha"
    ).fetchall():
        posicion, fecha, motivo, descripcion, unidad = fila[0], fila[1], fila[2], fila[3], fila[4]
        crudo = dict(
            zip(
                (
                    "derecho_importacion_extrazona",
                    "derecho_importacion_intrazona",
                    "arancel_externo_comun",
                    "derecho_importacion_especifico_minimo",
                    "derecho_exportacion",
                    "reintegro_extrazona",
                    "reintegro_intrazona",
                ),
                fila[5:],
            )
        )
        for operacion in ("I", "E"):
            eventos[(str(posicion), operacion)].append(
                (fecha, 0, "historicos", _estado_desde_historico(crudo, operacion),
                 unidad, descripcion, motivo)
            )

    seleccion = ", ".join(COLUMNAS)
    for fila in connection.execute(
        f"SELECT posicion_sim, operacion, fecha_snapshot, unidad_medida, descripcion, {seleccion} "
        "FROM snapshots ORDER BY posicion_sim, operacion, fecha_snapshot"
    ).fetchall():
        posicion, operacion, fecha, unidad, descripcion = fila[:5]
        eventos[(str(posicion), str(operacion))].append(
            (fecha, 1, "snapshots", tuple(fila[5:]), unidad, descripcion, None)
        )

    filas: list[tuple] = []
    for (posicion, operacion), lista in eventos.items():
        lista.sort(key=lambda e: (e[0], e[1]))
        anterior_hash: str | None = None
        pendiente: list[object] | None = None
        for fecha, _, fuente, valores, unidad, descripcion, motivo in _colapsar_misma_fecha(
            lista
        ):
            actual = _hash(valores, unidad)
            if actual == anterior_hash:
                continue
            if pendiente is not None:
                pendiente[4] = fecha  # valid_to del intervalo previo
                filas.append(tuple(pendiente))
            pendiente = [
                posicion,
                operacion,
                ncm8_por_posicion.get(posicion, posicion[:10].replace(".", "")),
                fecha,
                None,
                fuente,
                actual,
                *valores,
                unidad,
                descripcion,
                motivo,
            ]
            anterior_hash = actual
        if pendiente is not None:
            filas.append(tuple(pendiente))

    for inicio in range(0, len(filas), 10_000):
        connection.executemany(
            "INSERT INTO vigencias VALUES (" + ", ".join("?" * (7 + len(COLUMNAS) + 3)) + ")",
            filas[inicio : inicio + 10_000],
        )
    connection.commit()
    log.info("vigencias: %d intervalos", len(filas))
    return len(filas)


def cambios_entre(
    connection: duckdb.DuckDBPyConnection, anterior: date, actual: date
) -> list[tuple]:
    """Posiciones cuyas alicuotas cambiaron entre dos snapshots."""
    seleccion_a = ", ".join(f"a.{c}" for c in COLUMNAS)
    seleccion_b = ", ".join(f"b.{c}" for c in COLUMNAS)
    condicion = " OR ".join(
        f"a.{c} IS DISTINCT FROM b.{c}" for c in COLUMNAS
    )
    return connection.execute(
        f"""
        SELECT a.posicion_sim, a.operacion, {seleccion_a}, {seleccion_b}
        FROM snapshots a
        JOIN snapshots b
          ON a.posicion_sim = b.posicion_sim AND a.operacion = b.operacion
        WHERE a.fecha_snapshot = ? AND b.fecha_snapshot = ? AND ({condicion})
        ORDER BY a.posicion_sim, a.operacion
        """,
        [anterior, actual],
    ).fetchall()
