"""Validacion de un snapshot.

Reporta cobertura, fallas, alicuotas fuera de rango y altas/bajas de
posiciones respecto del snapshot previo. Los resultados quedan en la tabla
`validaciones` y se devuelven para el reporte en Markdown.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import date, datetime, timezone

import duckdb

from vuce.config import OPERACIONES

log = logging.getLogger(__name__)

OK = "ok"
WARNING = "warning"
ERROR = "error"

# Una alicuota ad valorem fuera de [0, 100] es un error de datos o de parseo.
ALICUOTAS_ACOTADAS = (
    "derecho_importacion_extrazona",
    "derecho_importacion_intrazona",
    "arancel_externo_comun",
    "derecho_exportacion",
    "tasa_estadistica",
    "reintegro_extrazona",
    "reintegro_intrazona",
    "iva",
    "iva_adicional",
    "percepcion_ganancias",
    "percepcion_iibb",
)


@dataclass
class Chequeo:
    nombre: str
    severidad: str
    valor: str
    detalle: str


def _cobertura(
    connection: duckdb.DuckDBPyConnection, snapshot_date: date, universo: int
) -> list[Chequeo]:
    chequeos: list[Chequeo] = []
    filas = connection.execute(
        """
        SELECT endpoint,
               count(*) FILTER (WHERE status = 'ok')          AS ok,
               count(*) FILTER (WHERE status = 'permanente')  AS permanente,
               count(*) FILTER (WHERE status = 'agotado')     AS agotado
        FROM fetch_log WHERE snapshot_date = ?
        GROUP BY endpoint ORDER BY endpoint
        """,
        [snapshot_date],
    ).fetchall()
    if not filas:
        return [
            Chequeo("cobertura", ERROR, "0", "No hay ninguna request registrada en fetch_log")
        ]

    esperado = {
        "tributaciones": universo * len(OPERACIONES),
        "intervenciones": universo * len(OPERACIONES),
        "historicos": universo,
    }
    for endpoint, ok, permanente, agotado in filas:
        total_esperado = esperado.get(str(endpoint))
        if total_esperado:
            pct = 100.0 * ok / total_esperado
            severidad = OK if pct >= 99.5 else (WARNING if pct >= 95.0 else ERROR)
            detalle = (
                f"{ok}/{total_esperado} exitosas; "
                f"{permanente} con error permanente, {agotado} con reintentos agotados"
            )
            chequeos.append(
                Chequeo(f"cobertura_{endpoint}", severidad, f"{pct:.2f}%", detalle)
            )
        else:
            chequeos.append(
                Chequeo(
                    f"cobertura_{endpoint}",
                    OK if agotado == 0 else WARNING,
                    str(ok),
                    f"{ok} exitosas, {permanente} permanentes, {agotado} agotadas",
                )
            )
    return chequeos


def _historia_no_medida(
    connection: duckdb.DuckDBPyConnection, snapshot_date: date
) -> list[Chequeo]:
    """Posiciones cuya historia retrospectiva no se pudo medir.

    No es lo mismo que una request fallida: estas contestaron HTTP 200, pero
    con el cuerpo vacio, que no es una respuesta. Aparecen en el panel como si
    no hubieran cambiado nunca, o sea como falsos controles, asi que tienen que
    salir en el reporte y no quedar enterradas en una cobertura del 100%.
    """
    filas = connection.execute(
        "SELECT estado, count(*) FROM historicos_cobertura "
        "WHERE fecha_snapshot = ? GROUP BY 1",
        [snapshot_date],
    ).fetchall()
    if not filas:
        return []
    conteo = {str(estado): int(n) for estado, n in filas}
    no_medidas = conteo.get("no_medido", 0)
    total = sum(conteo.values())
    if not no_medidas:
        return [
            Chequeo(
                "historia_no_medida",
                OK,
                "0",
                f"Las {total:,} posiciones contestaron algo: "
                f"{conteo.get('con_historia', 0):,} con historia y "
                f"{conteo.get('sin_cambios', 0):,} declaradas sin cambios",
            )
        ]
    return [
        Chequeo(
            "historia_no_medida",
            WARNING,
            str(no_medidas),
            f"{no_medidas:,} de {total:,} posiciones contestaron HTTP 200 con el "
            "cuerpo vacio, que no es una respuesta: su historia no se midio. "
            "**No leerlas como sin cambios.** Se reintentan con "
            "`vuce historicos-pendientes --reintentar`",
        )
    ]


def _fallas(
    connection: duckdb.DuckDBPyConnection, snapshot_date: date
) -> list[Chequeo]:
    filas = connection.execute(
        """
        SELECT endpoint, http_code, count(*) AS n,
               min(posicion_sim) AS ejemplo_min, max(posicion_sim) AS ejemplo_max
        FROM fetch_log
        WHERE snapshot_date = ? AND status <> 'ok'
        GROUP BY endpoint, http_code ORDER BY n DESC
        """,
        [snapshot_date],
    ).fetchall()
    if not filas:
        return [Chequeo("posiciones_fallidas", OK, "0", "Ninguna request quedo sin resolver")]
    chequeos = []
    for endpoint, http_code, n, ejemplo_min, ejemplo_max in filas:
        severidad = WARNING if int(http_code) == 400 else ERROR
        chequeos.append(
            Chequeo(
                f"fallas_{endpoint}_http{http_code}",
                severidad,
                str(n),
                f"HTTP {http_code} en {n} requests de `{endpoint}` "
                f"(ej. {ejemplo_min} .. {ejemplo_max})",
            )
        )
    return chequeos


def _rango_alicuotas(
    connection: duckdb.DuckDBPyConnection, snapshot_date: date
) -> list[Chequeo]:
    chequeos: list[Chequeo] = []
    total = 0
    for columna in ALICUOTAS_ACOTADAS:
        filas = connection.execute(
            f"""
            SELECT posicion_sim, operacion, {columna}
            FROM snapshots
            WHERE fecha_snapshot = ?
              AND {columna} IS NOT NULL
              AND ({columna} < 0 OR {columna} > 100)
            ORDER BY abs({columna}) DESC LIMIT 5
            """,
            [snapshot_date],
        ).fetchall()
        if not filas:
            continue
        cuenta = connection.execute(
            f"SELECT count(*) FROM snapshots WHERE fecha_snapshot = ? "
            f"AND {columna} IS NOT NULL AND ({columna} < 0 OR {columna} > 100)",
            [snapshot_date],
        ).fetchone()[0]
        total += int(cuenta)
        ejemplos = ", ".join(f"{p} ({o}) = {v}" for p, o, v in filas)
        chequeos.append(
            Chequeo(
                f"rango_{columna}",
                ERROR,
                str(cuenta),
                f"{cuenta} valores fuera de [0, 100]. Ejemplos: {ejemplos}",
            )
        )
    if total == 0:
        chequeos.append(
            Chequeo("rango_alicuotas", OK, "0", "Todas las alicuotas ad valorem en [0, 100]")
        )
    return chequeos


def _altas_bajas(
    connection: duckdb.DuckDBPyConnection, snapshot_date: date
) -> list[Chequeo]:
    previo = connection.execute(
        "SELECT max(fecha_snapshot) FROM nomenclador WHERE fecha_snapshot < ?",
        [snapshot_date],
    ).fetchone()
    if not previo or previo[0] is None:
        return [
            Chequeo(
                "altas_bajas",
                OK,
                "-",
                "Primer snapshot: no hay con que comparar el nomenclador",
            )
        ]
    fecha_previa = previo[0]
    altas = connection.execute(
        "SELECT count(*) FROM nomenclador WHERE fecha_snapshot = ? AND evento = 'alta'",
        [snapshot_date],
    ).fetchone()[0]
    bajas = connection.execute(
        "SELECT count(*) FROM nomenclador WHERE fecha_snapshot = ? AND evento = 'baja'",
        [snapshot_date],
    ).fetchone()[0]
    severidad = OK if (altas + bajas) < 500 else WARNING
    return [
        Chequeo(
            "altas_bajas",
            severidad,
            f"{altas} altas / {bajas} bajas",
            f"Respecto del snapshot del {fecha_previa}",
        )
    ]


def _uniformidad_preferencias(
    connection: duckdb.DuckDBPyConnection, snapshot_date: date
) -> list[Chequeo]:
    """Las preferencias se piden a nivel NCM8 asumiendo que son uniformes entre
    las SIM de ese NCM8. El supuesto se verifico en el reconocimiento
    (150/150 grupos); esto re-chequea que siga valiendo."""
    filas = connection.execute(
        """
        SELECT count(*) FROM (
            SELECT posicion_ncm8, operacion, count(DISTINCT posicion_sim) AS sims,
                   count(*) / nullif(count(DISTINCT posicion_sim), 0) AS por_sim
            FROM preferencias WHERE fecha_snapshot = ?
            GROUP BY posicion_ncm8, operacion
            HAVING count(*) % nullif(count(DISTINCT posicion_sim), 0) <> 0
        )
        """,
        [snapshot_date],
    ).fetchone()
    desparejos = int(filas[0]) if filas else 0
    return [
        Chequeo(
            "preferencias_replicadas",
            OK if desparejos == 0 else WARNING,
            str(desparejos),
            "Grupos NCM8 cuya replicacion a posiciones SIM quedo despareja",
        )
    ]


def _divergencia_arca(
    connection: duckdb.DuckDBPyConnection, snapshot_date: date
) -> list[Chequeo]:
    """ARCA publica el AEC base y VUCE el efectivamente aplicado. Que difieran
    es lo esperado; se reporta la magnitud para poder seguirla en el tiempo."""
    fila = connection.execute(
        """
        SELECT count(*) FROM snapshots
        WHERE fecha_snapshot = ? AND operacion = 'I'
          AND arancel_externo_comun_base IS NOT NULL
          AND derecho_importacion_extrazona IS NOT NULL
          AND abs(arancel_externo_comun_base - derecho_importacion_extrazona) > 1e-9
        """,
        [snapshot_date],
    ).fetchone()
    n = int(fila[0]) if fila else 0
    return [
        Chequeo(
            "divergencia_arca_vuce",
            OK,
            str(n),
            "Posiciones donde el arancel aplicado por VUCE difiere del AEC base de ARCA "
            "(esperado: la diferencia es el objeto de estudio, no un error)",
        )
    ]


def _corte_de_fuente_vigencias(
    connection: duckdb.DuckDBPyConnection,
) -> list[Chequeo]:
    """`/posiciones/historicos/` publica alicuotas base, igual que ARCA. El
    primer intervalo con `fuente_vigencia = 'snapshots'` puede mostrar un salto
    que es cambio de fuente y no cambio de politica."""
    fila = connection.execute(
        """
        SELECT count(*) FROM vigencias v
        WHERE v.fuente_vigencia = 'snapshots'
          AND EXISTS (
              SELECT 1 FROM vigencias p
              WHERE p.posicion_sim = v.posicion_sim AND p.operacion = v.operacion
                AND p.valid_to = v.valid_from AND p.fuente_vigencia = 'historicos'
          )
        """
    ).fetchone()
    n = int(fila[0]) if fila else 0
    return [
        Chequeo(
            "corte_historicos_snapshots",
            OK if n == 0 else WARNING,
            str(n),
            "Intervalos que nacen en el corte entre la serie retrospectiva (alicuotas "
            "base) y los snapshots propios (alicuotas efectivas). Filtrar por "
            "`fuente_vigencia` antes de interpretarlos como cambios de politica",
        )
    ]


def _alicuotas_sin_norma(
    connection: duckdb.DuckDBPyConnection, snapshot_date: date
) -> list[Chequeo]:
    """Alicuotas que se preguntaron y volvieron sin norma que las fundamente.

    A diferencia de la historia no medida, aca la respuesta **si** es una
    respuesta: HTTP 200 con un payload que no trae lista `normativa`. O sea que
    la fuente no publica la norma de esa alicuota, no que falte bajarla.
    Distinguir las dos cosas importa porque un cruce que una `tributos` con
    `normativa` las pierde en silencio, y quien lea el resultado va a pensar
    que esas alicuotas no existen.

    El denominador son las alicuotas **con norma conocida**: las que ya tienen
    fila en `normativa` de cualquier snapshot, mas las que se preguntaron en
    este. Contar solo lo preguntado en este snapshot daba un numero cierto y
    enganoso: en el 2026-12-06 los deltas pidieron 441 tuplas, 439 de ellas la
    reconsulta de las que nunca trajeron norma, y el reporte decia "439 de 441"
    cuando lo que corresponde leer es 439 de 99.085.

    Un cluster que nunca se pidio no entra en ninguno de los dos lados: no es
    una alicuota sin norma, es una alicuota sin medir.
    """
    fila = connection.execute(
        """
        SELECT count(*) FILTER (WHERE NOT tiene), count(*)
        FROM (
          SELECT DISTINCT t.posicion_definicion, t.operacion, t.cluster,
                 EXISTS (
                   SELECT 1 FROM normativa n
                   WHERE n.posicion_definicion = t.posicion_definicion
                     AND n.operacion = t.operacion AND n.cluster = t.cluster
                 ) AS tiene
          FROM tributos t
          WHERE t.fecha_snapshot = ? AND t.posicion_definicion <> ''
            AND (
              EXISTS (
                SELECT 1 FROM normativa n2
                WHERE n2.posicion_definicion = t.posicion_definicion
                  AND n2.operacion = t.operacion AND n2.cluster = t.cluster
              )
              OR EXISTS (
                SELECT 1 FROM fetch_log f
                WHERE f.snapshot_date = ? AND f.endpoint = 'normativa'
                  AND f.status IN ('ok', 'permanente')
                  AND f.posicion_sim = t.posicion_definicion || '|' || CAST(t.cluster AS VARCHAR)
                  AND f.operacion = t.operacion
              )
            )
        ) p
        """,
        [snapshot_date, snapshot_date],
    ).fetchone()
    if not fila or not fila[1]:
        return []
    sin_norma, preguntadas = int(fila[0]), int(fila[1])
    if not sin_norma:
        return [
            Chequeo(
                "alicuotas_sin_norma",
                OK,
                "0",
                f"Las {preguntadas:,} alicuotas medidas trajeron su norma",
            )
        ]
    return [
        Chequeo(
            "alicuotas_sin_norma",
            WARNING,
            str(sin_norma),
            f"{sin_norma:,} de {preguntadas:,} alicuotas con norma conocida "
            "volvieron sin norma: la fuente contesta y no publica cual la "
            "fundamenta. "
            "**No son tuplas que falte bajar.** Un cruce con `normativa` las "
            "pierde salvo que sea un LEFT JOIN",
        )
    ]


def validar(
    connection: duckdb.DuckDBPyConnection, snapshot_date: date, universo: int
) -> list[Chequeo]:
    chequeos: list[Chequeo] = []
    chequeos += _cobertura(connection, snapshot_date, universo)
    chequeos += _historia_no_medida(connection, snapshot_date)
    chequeos += _alicuotas_sin_norma(connection, snapshot_date)
    chequeos += _fallas(connection, snapshot_date)
    chequeos += _rango_alicuotas(connection, snapshot_date)
    chequeos += _altas_bajas(connection, snapshot_date)
    chequeos += _uniformidad_preferencias(connection, snapshot_date)
    chequeos += _divergencia_arca(connection, snapshot_date)
    chequeos += _corte_de_fuente_vigencias(connection)

    connection.execute("DELETE FROM validaciones WHERE fecha_snapshot = ?", [snapshot_date])
    ahora = datetime.now(timezone.utc)
    connection.executemany(
        "INSERT INTO validaciones VALUES (?, ?, ?, ?, ?, ?)",
        [
            (snapshot_date, c.nombre, c.severidad, c.valor, c.detalle, ahora)
            for c in chequeos
        ],
    )
    connection.commit()
    return chequeos


def peor_severidad(chequeos: list[Chequeo]) -> str:
    if any(c.severidad == ERROR for c in chequeos):
        return ERROR
    if any(c.severidad == WARNING for c in chequeos):
        return WARNING
    return OK
