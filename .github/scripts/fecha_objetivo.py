"""Sobre que snapshot trabajar cuando nadie lo dijo explicitamente.

Devuelve el snapshot mas reciente que **existe**, leyendolo de `nomenclador`.

No puede ser la fecha de hoy. El workflow mensual que esto reemplaza hacia
`date -u +%F` y despues pedia el crudo de ese dia: el semanal corre los
domingos, el dia 1 del mes casi nunca cae domingo, y el job se caia al
restaurar un crudo que no existia. Falla silenciosa y sistematica, porque el
cron estaba apagado y nadie la veia.

`nomenclador` es la tabla correcta para preguntarlo y no `fetch_log`: una fecha
aparece en `nomenclador` cuando el snapshot quedo materializado, que es la
condicion para que su crudo este publicado y se pueda restaurar.
"""

from __future__ import annotations

import os

import duckdb


def main() -> None:
    explicita = (os.environ.get("FECHA_PEDIDA") or "").strip()
    if explicita:
        print(f"Fecha pedida explicitamente: {explicita}")
        destino = os.environ.get("GITHUB_OUTPUT")
        if destino:
            with open(destino, "a", encoding="utf-8") as fh:
                fh.write(f"fecha={explicita}\n")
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
    destino = os.environ.get("GITHUB_OUTPUT")
    if destino:
        with open(destino, "a", encoding="utf-8") as fh:
            fh.write(f"fecha={fecha}\n")


if __name__ == "__main__":
    main()
