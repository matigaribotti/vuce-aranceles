"""Sobre que snapshot trabajar cuando nadie lo dijo explicitamente.

`MODO` elige entre los dos casos, que son opuestos:

- `ultimo`: el snapshot mas reciente que **existe**, leido de `nomenclador`.
  Es lo que necesita un workflow que completa un snapshot ya tomado.
- `nuevo`: la fecha de hoy en UTC. Es lo que necesita un workflow que **crea**
  un snapshot nuevo, como el semanal.

En los dos casos la fecha se resuelve **una sola vez** y se pasa a los demas
jobs. Resolverla por separado en cada job es un error latente: una cadena que
arranca a las 07:00 UTC y dura quince horas puede cruzar la medianoche, y
entonces un job publicaria el crudo bajo una fecha distinta de la que uso para
bajarlo.

Elegir mal el modo es lo que rompia el workflow mensual que esto reemplaza:
usaba la fecha de hoy y despues pedia el crudo de ese dia, pero el mensual
**completa** un snapshot que tomo el semanal. El semanal corre los domingos, el
dia 1 del mes casi nunca cae domingo, y el job se caia al restaurar un crudo que
no existia. Falla silenciosa y sistematica, porque el cron estaba apagado y
nadie la veia.

En modo `ultimo` se pregunta a `nomenclador` y no a `fetch_log`: una fecha
aparece en `nomenclador` cuando el snapshot quedo materializado, que es la
condicion para que su crudo este publicado y se pueda restaurar.
"""

from __future__ import annotations

import os
from datetime import datetime, timezone

import duckdb


def _salida(fecha: str) -> None:
    destino = os.environ.get("GITHUB_OUTPUT")
    if destino:
        with open(destino, "a", encoding="utf-8") as fh:
            fh.write(f"fecha={fecha}\n")


def main() -> None:
    explicita = (os.environ.get("FECHA_PEDIDA") or "").strip()
    if explicita:
        print(f"Fecha pedida explicitamente: {explicita}")
        _salida(explicita)
        return

    if os.environ.get("MODO") == "nuevo":
        fecha = datetime.now(timezone.utc).date().isoformat()
        print(f"Snapshot nuevo, fecha de hoy en UTC: {fecha}")
        _salida(fecha)
        return

    connection = duckdb.connect("data/warehouse.duckdb", read_only=True)
    try:
        fila = connection.execute(
            "SELECT max(fecha_snapshot) FROM nomenclador"
        ).fetchone()
    finally:
        connection.close()

    if not fila or fila[0] is None:
        raise SystemExit(
            "El warehouse no tiene ningun snapshot materializado, "
            "asi que no hay sobre que trabajar. Corre primero el semanal."
        )

    fecha = fila[0].isoformat()
    print(f"Snapshot mas reciente del warehouse: {fecha}")
    _salida(fecha)


if __name__ == "__main__":
    main()
