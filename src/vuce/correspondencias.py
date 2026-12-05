"""Que posiciones valen en cada momento, y con que posiciones se corresponden.

Dos tablas, con dos propositos distintos:

1. `posiciones_vigencia`: desde y hasta cuando existio cada posicion. Permite
   elegir un momento y reconstruir el universo de posiciones de ese momento,
   que es lo que define la muestra de un analisis.

2. `correspondencias`: cuando una posicion se parte, se fusiona o se recodifica,
   con quien se corresponde. Permite llevar datos registrados bajo un codigo al
   universo de otro momento.

Ningun dato se reescribe nunca: cada observacion queda guardada bajo la
posicion que tenia **en el momento del registro**, que es la unica forma de que
siga siendo cierta. Estas tablas son el puente para traducirla, no un
reemplazo.

## Lo que estas tablas no pueden saber

La vigencia se observa **a la resolucion de los snapshots**. Si una posicion
aparece entre el snapshot del 10 de septiembre y el del 1 de diciembre, lo
unico que se puede afirmar es que el 1 de diciembre estaba y el 10 de
septiembre no. `valid_from` dice 1 de diciembre; la fecha real esta en algun
punto de esos 82 dias. No se interpola.

Las posiciones que ya existian en el primer snapshot del dataset quedan con
`desde_censurada = true`: su `valid_from` es la fecha en que empezamos a mirar,
no la fecha en que nacieron. Sin esa marca, cualquier calculo de antiguedad de
una posicion da un numero inventado.

## Las correspondencias son inferidas, y la tabla lo dice

ARCA no publica tabla de correlacion: su zip trae el nomenclador, las notas de
capitulo y los sufijos, nada mas. Asi que la correspondencia se deduce, y la
columna `metodo` registra con que fuerza:

- `descripcion_identica`: la posicion que se fue y la que llego comparten los
  8 digitos del NCM y la descripcion, caracter por caracter. Es lo mas fuerte
  que se puede afirmar sin una fuente oficial.
- `mismo_ncm8`: comparten los 8 digitos pero no la descripcion. Es el caso del
  residual de una division ("Los demas").
- `manual`: cargada a mano contra una norma. No la produce este modulo.

La columna `prefijo_comun` cuenta cuantos caracteres comparten las dos
descripciones desde el principio, para que el umbral de confianza lo elija
quien analiza y no este modulo. La division del 2026-12-01 partio
"Squeezy/Squeeze/Squishy o similares" en "Squeezy Dumplings" y "Los demas":
los dos pares son `mismo_ncm8`, pero uno comparte 81 caracteres y el otro
cero, y tratarlos igual seria perder lo unico que los distingue.

Una baja sin ninguna alta en su mismo NCM8 no genera fila. Eso tambien es
informacion: su `valid_to` queda puesto y sin sucesor, o sea que la posicion
desaparecio sin reemplazo visible.
"""

from __future__ import annotations

import logging
import re
from collections import defaultdict

import duckdb

log = logging.getLogger(__name__)

_ESPACIOS = re.compile(r"\s+")


def _normalizar(texto: str | None) -> str:
    return _ESPACIOS.sub(" ", (texto or "").strip()).casefold()


def _ncm8(posicion: str) -> str:
    return posicion[:10].replace(".", "")


def _prefijo_comun(a: str, b: str) -> int:
    n = 0
    for x, y in zip(a, b):
        if x != y:
            break
        n += 1
    return n


def construir_vigencia(connection: duckdb.DuckDBPyConnection) -> int:
    """Intervalo de existencia de cada posicion, a resolucion de snapshot."""
    connection.execute("DELETE FROM posiciones_vigencia")

    fechas = [
        fila[0]
        for fila in connection.execute(
            "SELECT DISTINCT fecha_snapshot FROM nomenclador ORDER BY 1"
        ).fetchall()
    ]
    if not fechas:
        return 0
    primera = fechas[0]

    # Una posicion aparece con evento 'baja' en el snapshot en que ya no estaba,
    # asi que esa fecha es su `valid_to`, no parte de su vigencia.
    presente: dict[str, list] = defaultdict(list)
    for posicion, fecha, evento in connection.execute(
        "SELECT posicion_sim, fecha_snapshot, evento FROM nomenclador "
        "ORDER BY posicion_sim, fecha_snapshot"
    ).fetchall():
        presente[str(posicion)].append((fecha, str(evento)))

    filas: list[tuple] = []
    for posicion, observaciones in presente.items():
        desde: object | None = None
        for fecha, evento in observaciones:
            if evento == "baja":
                if desde is not None:
                    filas.append((posicion, desde, fecha, desde == primera))
                    desde = None
                continue
            if desde is None:
                desde = fecha
        if desde is not None:
            filas.append((posicion, desde, None, desde == primera))

    connection.executemany(
        "INSERT INTO posiciones_vigencia VALUES (?, ?, ?, ?)", filas
    )
    connection.commit()
    censuradas = sum(1 for f in filas if f[3])
    log.info(
        "posiciones_vigencia: %d intervalos (%d con inicio censurado)",
        len(filas),
        censuradas,
    )
    return len(filas)


def construir_correspondencias(connection: duckdb.DuckDBPyConnection) -> int:
    """Empareja bajas con altas dentro del mismo NCM8 y la misma transicion."""
    connection.execute("DELETE FROM correspondencias")

    por_fecha: dict[object, dict[str, list]] = defaultdict(lambda: {"alta": [], "baja": []})
    for fecha, posicion, evento, descripcion in connection.execute(
        "SELECT fecha_snapshot, posicion_sim, evento, descripcion FROM nomenclador "
        "WHERE evento IN ('alta', 'baja') ORDER BY fecha_snapshot, posicion_sim"
    ).fetchall():
        por_fecha[fecha][str(evento)].append((str(posicion), descripcion))

    filas: list[tuple] = []
    for fecha, grupos in sorted(por_fecha.items()):
        altas_por_ncm8: dict[str, list] = defaultdict(list)
        for posicion, descripcion in grupos["alta"]:
            altas_por_ncm8[_ncm8(posicion)].append((posicion, descripcion))

        # El tipo se decide por cuantos de cada lado comparten NCM8, asi que
        # primero hay que ver el grupo completo y recien despues clasificar.
        bajas_por_ncm8: dict[str, list] = defaultdict(list)
        for posicion, descripcion in grupos["baja"]:
            bajas_por_ncm8[_ncm8(posicion)].append((posicion, descripcion))

        for ncm8, bajas in bajas_por_ncm8.items():
            altas = altas_por_ncm8.get(ncm8, [])
            if not altas:
                continue
            if len(bajas) == 1 and len(altas) == 1:
                tipo = "recodificacion"
            elif len(bajas) == 1:
                tipo = "division"
            elif len(altas) == 1:
                tipo = "fusion"
            else:
                tipo = "reorganizacion"
            for vieja, desc_vieja in bajas:
                for nueva, desc_nueva in altas:
                    norm_vieja, norm_nueva = _normalizar(desc_vieja), _normalizar(desc_nueva)
                    metodo = (
                        "descripcion_identica"
                        if norm_vieja == norm_nueva
                        else "mismo_ncm8"
                    )
                    filas.append(
                        (
                            vieja,
                            nueva,
                            fecha,
                            metodo,
                            tipo,
                            _prefijo_comun(norm_vieja, norm_nueva),
                            desc_vieja,
                            desc_nueva,
                        )
                    )

    connection.executemany(
        "INSERT INTO correspondencias VALUES (?, ?, ?, ?, ?, ?, ?, ?)", filas
    )
    connection.commit()
    exactas = sum(1 for f in filas if f[3] == "descripcion_identica")
    log.info(
        "correspondencias: %d pares (%d por descripcion identica, %d solo por NCM8)",
        len(filas),
        exactas,
        len(filas) - exactas,
    )
    return len(filas)


def construir(connection: duckdb.DuckDBPyConnection) -> tuple[int, int]:
    return construir_vigencia(connection), construir_correspondencias(connection)
