"""Cuantas requests de intervenciones faltan, y si conviene encadenar otro tramo.

Se corre dos veces por tramo con el mismo codigo: antes de descargar guarda el
pendiente en un archivo, y despues lo compara para saber cuanto avanzo el
tramo. La variable `DECIDIR` elige el modo.

La regla de encadenamiento es que falte algo **y** que este tramo haya
avanzado. Un tramo que no avanzo nada no se quedo sin tiempo: se topo con algo
que no se arregla reintentando ya mismo, y encadenar otro seria repetir el
fracaso contra el endpoint.
"""

from __future__ import annotations

import os
from pathlib import Path

import duckdb

# Cada posicion se pide una vez por operacion (importacion y exportacion).
OPERACIONES = 2

ANTES = Path(os.environ.get("RUNNER_TEMP", "/tmp")) / "intervenciones_antes.txt"


def _pendiente(fecha: str) -> tuple[int, int, int]:
    connection = duckdb.connect("data/warehouse.duckdb", read_only=True)
    try:
        # Las filas `baja` quedan fuera: son posiciones que estaban en el
        # snapshot anterior y ya no estan en el universo de este, asi que no se
        # piden y nunca van a aparecer en `fetch_log`. Contarlas dejaba 4
        # requests "pendientes" eternas en el snapshot 2026-12-01 (dos
        # posiciones por dos operaciones) y la cadena cerraba con un aviso que
        # no correspondia.
        posiciones = connection.execute(
            "SELECT count(*) FROM nomenclador "
            "WHERE fecha_snapshot = ? AND evento <> 'baja'",
            [fecha],
        ).fetchone()[0]
        listas = connection.execute(
            "SELECT count(*) FROM fetch_log WHERE snapshot_date = ? "
            "AND endpoint = 'intervenciones' AND status IN ('ok', 'permanente')",
            [fecha],
        ).fetchone()[0]
    finally:
        connection.close()
    total = posiciones * OPERACIONES
    return total, listas, total - listas


def _salida(clave: str, valor: str) -> None:
    destino = os.environ.get("GITHUB_OUTPUT")
    if destino:
        with open(destino, "a", encoding="utf-8") as fh:
            fh.write(f"{clave}={valor}\n")


def main() -> None:
    fecha = os.environ["FECHA"]
    tramo = os.environ.get("TRAMO", "?")
    total, listas, faltan = _pendiente(fecha)

    if os.environ.get("DECIDIR") != "si":
        print(f"Tramo {tramo}, antes de arrancar:")
        print(f"  requests totales de intervenciones: {total:,}")
        print(f"  ya descargadas                    : {listas:,}")
        print(f"  faltan                            : {faltan:,}")
        ANTES.write_text(str(faltan), encoding="utf-8")
        return

    previo = int(ANTES.read_text(encoding="utf-8")) if ANTES.exists() else faltan
    avance = previo - faltan
    seguir = "si" if faltan > 0 and avance > 0 else "no"
    completo = "si" if faltan == 0 else "no"

    print(f"Tramo {tramo}, al cerrar:")
    print(f"  descargadas en este tramo: {avance:,}")
    print(f"  faltan                   : {faltan:,} de {total:,}")
    print(f"  encadenar otro tramo     : {seguir}")
    if completo == "si":
        print("::notice::Intervenciones completo. Sigue la materializacion.")
    elif seguir == "no":
        print(
            f"::warning::El tramo {tramo} no avanzo y quedan {faltan:,} requests. "
            "Lo descargado esta publicado; relanzar el workflow retoma donde quedo."
        )

    _salida("faltan", str(faltan))
    _salida("seguir", seguir)
    # `completo` existe para que la materializacion no se decida comparando un
    # numero. Un job salteado deja sus outputs en null, y en las expresiones de
    # Actions `null == '0'` es verdadero: null se castea a 0 y la cadena '0'
    # tambien. En la corrida 47477010060 eso abrio la puerta de la
    # materializacion desde el tramo 4, que ni siquiera corrio. Contra 'si' no
    # pasa: null castea a 0 y 'si' a NaN, y nada iguala a NaN.
    _salida("completo", completo)


if __name__ == "__main__":
    main()
