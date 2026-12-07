"""Red antes de publicar: ninguna tabla puede salir del parseo con menos filas.

Se corre dos veces con el mismo codigo, igual que el conteo de pendientes:
antes de `vuce parse` guarda los conteos en un archivo y despues los compara.
La variable `DECIDIR` elige el modo.

Compara contra el estado previo y no contra minimos escritos a mano a
proposito. `vuce parse` borra las filas del snapshot y las reinserta desde el
crudo, asi que un crudo incompleto o mal leido se nota como una tabla que
encogio, y eso no necesita saber de antemano cuantas filas "corresponden". Los
minimos fijos, ademas, hay que recordar actualizarlos cuando el universo
cambia, y el dia que no se actualizan dejan de proteger.

Crecer esta permitido: es lo que hace un endpoint nuevo que se suma al
snapshot, como intervenciones.
"""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path

import duckdb

# Tablas con una fila por posicion y snapshot: se cuentan para la fecha.
POR_SNAPSHOT = (
    "snapshots",
    "tributos",
    "nomenclador",
    "preferencias",
    "intervenciones",
    "historicos_cobertura",
)

# Tablas que no se particionan por snapshot: se cuentan enteras.
GLOBALES = (
    "historicos_nomenclador",
    "vigencias",
    "normativa",
    "posiciones_vigencia",
    "correspondencias",
)

ANTES = Path(os.environ.get("RUNNER_TEMP", "/tmp")) / "conteos_antes.json"


def _existentes(connection: duckdb.DuckDBPyConnection) -> set[str]:
    """Que tablas hay realmente en el warehouse que se restauro.

    Se abre en modo lectura a proposito, asi que no se puede aplicar el
    esquema: una tabla agregada al codigo despues de la ultima publicacion
    todavia no existe en el archivo. Preguntarle por ella tiraba un error de
    catalogo y volteaba el paso. El 2026-12-06 eso habria volteado la primera
    corrida del semanal, porque el warehouse publicado era anterior a
    `posiciones_vigencia`, `correspondencias` e `historicos_cobertura`.

    Una tabla que no existe no se compara: no se puede haber encogido algo que
    no estaba. Y despues del parseo si existe, porque todo comando que escribe
    abre con `connect()`, que aplica el esquema completo.
    """
    filas = connection.execute(
        "SELECT table_name FROM information_schema.tables WHERE table_schema = 'main'"
    ).fetchall()
    return {str(f[0]) for f in filas}


def _conteos(fecha: str) -> dict[str, int]:
    connection = duckdb.connect("data/warehouse.duckdb", read_only=True)
    try:
        hay = _existentes(connection)
        ausentes = [t for t in POR_SNAPSHOT + GLOBALES if t not in hay]
        if ausentes:
            print(f"  (todavia no existen: {', '.join(ausentes)})")
        conteos = {
            tabla: connection.execute(
                f"SELECT count(*) FROM {tabla} WHERE fecha_snapshot = ?", [fecha]
            ).fetchone()[0]
            for tabla in POR_SNAPSHOT
            if tabla in hay
        }
        conteos.update(
            {
                tabla: connection.execute(f"SELECT count(*) FROM {tabla}").fetchone()[0]
                for tabla in GLOBALES
                if tabla in hay
            }
        )
    finally:
        connection.close()
    return conteos


def main() -> None:
    fecha = os.environ["FECHA"]
    conteos = _conteos(fecha)

    if os.environ.get("DECIDIR") != "si":
        print(f"Conteos antes de rematerializar ({fecha}):")
        for tabla, n in conteos.items():
            print(f"  {tabla:<24}{n:>12,}")
        ANTES.write_text(json.dumps(conteos), encoding="utf-8")
        return

    previos: dict[str, int] = (
        json.loads(ANTES.read_text(encoding="utf-8")) if ANTES.exists() else {}
    )
    # Una correccion deliberada puede borrar filas, y el guardia no puede
    # distinguirla de un accidente. La excepcion se pide por tabla y con motivo
    # escrito: el 2026-12-07 se borraron las dos filas `baja` mal inscriptas del
    # snapshot 2026-12-06, `nomenclador` encogio de 33.039 a 33.037 y el
    # guardia volteo la publicacion, que es lo correcto. Lo que no seria
    # correcto es un interruptor de "ignorar todo": tiene que nombrar la tabla,
    # asi que una tabla que encoge sin que nadie lo previera sigue siendo error.
    permitidas = {
        t.strip()
        for t in (os.environ.get("ENCOGER_PERMITIDO") or "").split(",")
        if t.strip()
    }
    motivo = (os.environ.get("ENCOGER_MOTIVO") or "").strip()
    if permitidas and not motivo:
        print(
            "::error::Se permitio encoger "
            + ", ".join(sorted(permitidas))
            + " sin escribir el motivo. La excepcion necesita quedar en el log"
        )
        sys.exit(1)
    if permitidas:
        print(f"Encoger permitido en {', '.join(sorted(permitidas))}: {motivo}")

    problemas: list[str] = []
    print(f"Conteos despues de rematerializar ({fecha}):")
    for tabla, n in conteos.items():
        previo = previos.get(tabla)
        if previo is None:
            marca = ""
        elif n == previo:
            marca = "  ="
        else:
            marca = f"  {n - previo:+,}"
        print(f"  {tabla:<24}{n:>12,}{marca}")
        if previo is not None and n < previo:
            if tabla in permitidas:
                print(
                    f"::notice::{tabla} paso de {previo:,} a {n:,} filas, "
                    f"permitido: {motivo}"
                )
            else:
                problemas.append(f"{tabla} paso de {previo:,} a {n:,} filas")

    if not previos:
        print(
            "::warning::No hay conteos previos para comparar; "
            "solo se verifica que ninguna tabla haya quedado vacia"
        )
        problemas.extend(f"{t} quedo vacia" for t, n in conteos.items() if n == 0)

    if problemas:
        print("::error::" + "; ".join(problemas))
        sys.exit(1)


if __name__ == "__main__":
    main()
