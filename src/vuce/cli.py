"""Interfaz de linea de comandos del pipeline."""

from __future__ import annotations

import argparse
import asyncio
import logging
import sys
from datetime import date, datetime
from pathlib import Path

from vuce import (
    correspondencias,
    export,
    normativa,
    pipeline,
    report,
    validate,
    vigencias,
    warehouse,
)
from vuce.config import (
    LOGS_DIR,
    SnapshotPaths,
    advertir_sin_contacto,
    ensure_dirs,
)
from vuce.fetch import FetchLog, Task, chapter_of, run_tasks
from vuce.http import VuceClient
from vuce.raw import RawWriter, verificar_shards

log = logging.getLogger("vuce")


def _configurar_logging(snapshot_date: date, verboso: bool) -> None:
    ensure_dirs()
    LOGS_DIR.mkdir(parents=True, exist_ok=True)
    formato = "%(asctime)s %(levelname)-7s %(name)-16s | %(message)s"
    handlers: list[logging.Handler] = [logging.StreamHandler(sys.stderr)]
    archivo = LOGS_DIR / f"{snapshot_date}.log"
    handlers.append(logging.FileHandler(archivo, encoding="utf-8"))
    logging.basicConfig(
        level=logging.DEBUG if verboso else logging.INFO,
        format=formato,
        handlers=handlers,
        force=True,
    )
    logging.getLogger("httpx").setLevel(logging.WARNING)
    logging.getLogger("httpcore").setLevel(logging.WARNING)
    aviso = advertir_sin_contacto()
    if aviso:
        log.warning(aviso)


def _fecha(texto: str | None) -> date:
    if texto is None:
        return date.today()
    return datetime.strptime(texto, "%Y-%m-%d").date()


def _capitulos(texto: str | None) -> set[str] | None:
    if not texto:
        return None
    salida: set[str] = set()
    for parte in texto.split(","):
        parte = parte.strip()
        if "-" in parte:
            inicio, fin = parte.split("-", 1)
            salida.update(f"{n:02d}" for n in range(int(inicio), int(fin) + 1))
        elif parte:
            salida.add(f"{int(parte):02d}")
    return salida


def _universo(snapshot_date: date, capitulos: set[str] | None) -> int:
    with warehouse.connect() as connection:
        fila = connection.execute(
            "SELECT count(*) FROM nomenclador WHERE fecha_snapshot = ? AND evento <> 'baja'",
            [snapshot_date],
        ).fetchone()
    return int(fila[0]) if fila and fila[0] else 0


# --------------------------------------------------------------------------
# Comandos
# --------------------------------------------------------------------------


def cmd_init(args: argparse.Namespace) -> int:
    warehouse.init()
    return 0


def cmd_smoke(args: argparse.Namespace) -> int:
    """Verifica que la API responda desde esta maquina o este runner.

    Pensado para correr primero en GitHub Actions y confirmar que no hay
    bloqueo por IP de datacenter antes de lanzar una corrida de horas.
    """

    async def run() -> int:
        async with VuceClient(concurrency=1) as client:
            pruebas = [
                ("tributaciones", "/tributaciones/obtenerOperacion?posicion=1701.14.00.000K&operacion=E"),
                ("arbol", "/posiciones/siguienteHijo/17011"),
                ("fecha_proceso", "/procesos/fecha"),
            ]
            fallo = False
            for nombre, path in pruebas:
                resultado = await client.get(path)
                estado = "OK" if resultado.ok else "FALLO"
                print(f"[{estado}] {nombre}: HTTP {resultado.http_code} "
                      f"({len(resultado.body)} bytes, {resultado.attempts} intento/s)")
                if not resultado.ok:
                    fallo = True
                    print(f"        {resultado.body[:200]}")
            return 1 if fallo else 0

    return asyncio.run(run())


def cmd_snapshot(args: argparse.Namespace) -> int:
    snapshot_date = _fecha(args.date)
    _configurar_logging(snapshot_date, args.verbose)
    con_intervenciones = None
    if args.intervenciones == "si":
        con_intervenciones = True
    elif args.intervenciones == "no":
        con_intervenciones = False

    resultado = asyncio.run(
        pipeline.run_snapshot(
            snapshot_date,
            con_intervenciones=con_intervenciones,
            con_historicos=args.historicos,
            capitulos=_capitulos(args.chapters),
            concurrency=args.concurrency,
            max_rps=args.max_rps,
            solo=set(args.only.split(",")) if args.only else None,
            limite_minutos=args.max_minutes,
        )
    )
    print(f"\nSnapshot {resultado.snapshot_date}: {resultado.posiciones} posiciones SIM")
    for endpoint, stats in resultado.por_endpoint.items():
        print(f"  {endpoint:<16} {stats.resumen()}")
    fallidas = sum(s.agotado for s in resultado.por_endpoint.values())
    # Un endpoint cortado por presupuesto de tiempo o abandonado por el breaker
    # tambien tiene que dar codigo distinto de cero. Si no, el workflow lo ve
    # como exito y el paso siguiente materializa un snapshot truncado: la
    # cobertura reportada seria la de lo que se pidio, no la de lo que falta.
    # Los workflows que bajan en tramos ya esperan este codigo y lo toleran con
    # `continue-on-error`, decidiendo por el conteo de pendientes.
    incompletos = [e for e, s in resultado.por_endpoint.items() if s.incompleto]
    if incompletos:
        print(f"\nIncompleto: {', '.join(incompletos)}. Reejecutar retoma donde quedo.")
    return 1 if fallidas or incompletos else 0


def _clusters(valor: str | None) -> set[int] | None:
    """Traduce `--clusters`: un alias conocido o una lista de numeros."""
    if not valor:
        return None
    if valor == "importacion":
        return set(normativa.CLUSTERS_IMPORTACION)
    return {int(x) for x in valor.replace(" ", "").split(",") if x}


def cmd_normativa(args: argparse.Namespace) -> int:
    snapshot_date = _fecha(args.date)
    _configurar_logging(snapshot_date, args.verbose)
    paths = SnapshotPaths(snapshot_date)
    clusters = _clusters(args.clusters)

    async def run() -> int:
        with warehouse.connect() as connection:
            tuplas = normativa.tuplas_pendientes(
                connection, snapshot_date, solo_cambios=not args.full, clusters=clusters
            )
            if not tuplas:
                print("No hay tuplas de normativa pendientes.")
                return 0
            print(f"Tuplas pendientes: {len(tuplas):,}")
            if args.dry_run:
                return 0
            fetch_log = FetchLog(connection, snapshot_date)
            async with VuceClient(concurrency=args.concurrency or 5) as client:
                stats = await normativa.fetch(
                    client,
                    RawWriter(),
                    fetch_log,
                    paths,
                    tuplas,
                    limite_minutos=args.max_minutes,
                )
            fetch_log.flush()
            normativa.materializar(connection, snapshot_date)
            print(stats.resumen())
            return 1 if stats.agotado else 0

    return asyncio.run(run())


def cmd_altas_bajas(args: argparse.Namespace) -> int:
    """Recalcula los eventos de alta y baja de un snapshot ya materializado.

    Es el pedazo de `vuce parse` que marca altas y bajas, aislado, para poder
    corregir un snapshot sin volver a parsear el crudo. Lo necesito porque el
    marcado reinscribia las bajas del snapshot anterior, y arreglar el codigo
    no corrige las filas ya escritas.
    """
    snapshot_date = _fecha(args.date)
    _configurar_logging(snapshot_date, args.verbose)
    from vuce.parse import marcar_altas_bajas

    with warehouse.connect() as connection:
        altas, bajas = marcar_altas_bajas(connection, snapshot_date)
        conteo = connection.execute(
            "SELECT evento, count(*) FROM nomenclador WHERE fecha_snapshot = ? "
            "GROUP BY 1 ORDER BY 1",
            [snapshot_date],
        ).fetchall()
    print(f"{snapshot_date}: {altas:,} altas, {bajas:,} bajas")
    for evento, n in conteo:
        print(f"  {evento:<10}{n:>8,}")
    return 0


def cmd_historicos_cobertura(args: argparse.Namespace) -> int:
    """Rearma la serie retrospectiva y su cobertura desde el crudo.

    Es el pedazo de `vuce parse` que toca `historicos`, aislado. Rearmar el
    snapshot entero son dos horas de CPU y aca no hace falta: estas dos tablas
    salen de los shards de un solo endpoint y no dependen del resto.
    """
    snapshot_date = _fecha(args.date)
    _configurar_logging(snapshot_date, args.verbose)
    from vuce.parse import materializar_historicos

    with warehouse.connect() as connection:
        filas = materializar_historicos(
            connection, SnapshotPaths(snapshot_date), snapshot_date
        )
        conteo = connection.execute(
            "SELECT estado, count(*) FROM historicos_cobertura "
            "WHERE fecha_snapshot = ? GROUP BY 1 ORDER BY 2 DESC",
            [snapshot_date],
        ).fetchall()
    print(f"historicos_nomenclador: {filas:,} filas")
    for estado, n in conteo:
        print(f"  {estado:<16}{n:>8,} posiciones")
    return 0


def cmd_correspondencias(args: argparse.Namespace) -> int:
    """Reconstruye la vigencia de cada posicion y las correspondencias."""
    _configurar_logging(_fecha(args.date), args.verbose)
    with warehouse.connect() as connection:
        intervalos, pares = correspondencias.construir(connection)
    print(f"posiciones_vigencia: {intervalos:,} intervalos")
    print(f"correspondencias:    {pares:,} pares")
    return 0


def cmd_historicos_pendientes(args: argparse.Namespace) -> int:
    """Posiciones cuya historia quedo sin medir, y opcionalmente las reintenta.

    `/posiciones/historicos` contesta a veces HTTP 200 con el cuerpo vacio, que
    no es una respuesta: 11 posiciones que en el snapshot 2026-09-10
    contestaron con historia contestaron vacio en el 2026-12-01. Esas quedan
    como `no_medido` en `historicos_cobertura` y se vuelven a pedir hasta que
    contesten algo, aunque sea `[]`.

    Reintentar borra las filas `ok` de `fetch_log` de esas posiciones, porque
    si no el fetcher las saltea por ya hechas. El crudo no se toca: los shards
    son append-only y `_latest` ya se queda con la respuesta que trae cuerpo.

    El pendiente se calcula leyendo el crudo y no la tabla `historicos_cobertura`.
    La tabla la escribe el parseo, asi que depender de ella obligaria a parsear
    antes de poder reintentar, y en una descarga nueva eso significa esperar dos
    horas para enterarse de que 113 posiciones no contestaron. El crudo es la
    fuente y esta disponible en cuanto termina de bajar.
    """
    snapshot_date = _fecha(args.date)
    _configurar_logging(snapshot_date, args.verbose)
    paths = SnapshotPaths(snapshot_date)
    from vuce.parse import clasificar_historicos

    async def run() -> int:
        with warehouse.connect() as connection:
            pendientes = sorted(
                posicion
                for posicion, (estado, _) in clasificar_historicos(paths).items()
                if estado == "no_medido"
            )
            if not pendientes:
                print(f"No hay posiciones sin medir en el snapshot {snapshot_date}.")
                return 0
            print(f"Posiciones sin medir: {len(pendientes):,}")
            for posicion in pendientes[:20]:
                print(f"  {posicion}")
            if len(pendientes) > 20:
                print(f"  ... y {len(pendientes) - 20:,} mas")
            if not args.reintentar:
                print("\nCorrer con --reintentar para volver a pedirlas.")
                return 0

            marcadores = ", ".join("?" * len(pendientes))
            connection.execute(
                "DELETE FROM fetch_log WHERE snapshot_date = ? "
                f"AND endpoint = 'historicos' AND posicion_sim IN ({marcadores})",
                [snapshot_date, *pendientes],
            )
            connection.commit()

            fetch_log = FetchLog(connection, snapshot_date)
            tasks = [
                Task("historicos", posicion, "-", f"/posiciones/historicos/{posicion}",
                     chapter_of(posicion))
                for posicion in pendientes
            ]
            async with VuceClient(concurrency=args.concurrency or 5) as client:
                stats = await run_tasks(
                    client, RawWriter(), fetch_log, paths, "historicos", tasks
                )
            fetch_log.flush()
            quedan = sum(
                1
                for _, (estado, _) in clasificar_historicos(paths).items()
                if estado == "no_medido"
            )
            print(stats.resumen())
            print(f"Siguen sin medir: {quedan:,} de las {len(pendientes):,} reintentadas")
            return 0

    return asyncio.run(run())


def cmd_parse(args: argparse.Namespace) -> int:
    snapshot_date = _fecha(args.date)
    _configurar_logging(snapshot_date, args.verbose)
    conteos = pipeline.parse_snapshot(snapshot_date, _capitulos(args.chapters))
    for tabla, n in conteos.items():
        print(f"  {tabla:<24} {n:,}")
    return 0


def cmd_vigencias(args: argparse.Namespace) -> int:
    _configurar_logging(_fecha(args.date), args.verbose)
    with warehouse.connect() as connection:
        total = vigencias.construir(connection)
    print(f"vigencias: {total:,} intervalos")
    return 0


def cmd_verificar_crudo(args: argparse.Namespace) -> int:
    """Lee todos los shards del snapshot y aborta si alguno esta ilegible.

    Se corre antes de una descarga larga sobre un crudo que acaba de llegar de
    otra maquina. Si el crudo esta roto, `vuce parse` se cae al final y las
    horas de descarga que haya en el medio se pierden.
    """
    snapshot_date = _fecha(args.date)
    paths = SnapshotPaths(snapshot_date)
    conteos = verificar_shards(paths.root)
    for endpoint, lineas in conteos.items():
        print(f"  {endpoint:<24} {lineas:,} respuestas")
    return 0


def cmd_validate(args: argparse.Namespace) -> int:
    snapshot_date = _fecha(args.date)
    _configurar_logging(snapshot_date, args.verbose)
    universo = _universo(snapshot_date, _capitulos(args.chapters))
    with warehouse.connect() as connection:
        chequeos = validate.validar(connection, snapshot_date, universo)
    for chequeo in chequeos:
        print(f"[{chequeo.severidad:<7}] {chequeo.nombre:<32} {chequeo.valor:<16} {chequeo.detalle}")
    return 1 if validate.peor_severidad(chequeos) == validate.ERROR else 0


def cmd_report(args: argparse.Namespace) -> int:
    snapshot_date = _fecha(args.date)
    _configurar_logging(snapshot_date, args.verbose)
    universo = _universo(snapshot_date, None)
    with warehouse.connect() as connection:
        chequeos = validate.validar(connection, snapshot_date, universo)
        path = report.generar(connection, snapshot_date, chequeos)
    print(path)
    return 0


def cmd_export(args: argparse.Namespace) -> int:
    snapshot_date = _fecha(args.date)
    _configurar_logging(snapshot_date, args.verbose)
    with warehouse.connect() as connection:
        generados = export.exportar(
            connection, snapshot_date, destino=Path(args.out) if args.out else None
        )
    print(f"{len(generados)} archivos exportados")
    return 0


def cmd_run(args: argparse.Namespace) -> int:
    """Corrida completa: snapshot, parseo, vigencias, validacion, reporte y export."""
    codigo = cmd_snapshot(args)
    cmd_parse(args)
    if not args.skip_normativa:
        args.full = False
        args.dry_run = False
        cmd_normativa(args)
    cmd_vigencias(args)
    cmd_correspondencias(args)
    cmd_export(args)
    cmd_report(args)
    return codigo


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="vuce",
        description="Panel de aranceles argentinos por posicion SIM (VUCE + ARCA)",
    )
    parser.add_argument("--verbose", action="store_true", help="Log en nivel DEBUG")
    sub = parser.add_subparsers(dest="comando", required=True)

    def comun(p: argparse.ArgumentParser) -> None:
        p.add_argument("--date", help="Fecha del snapshot (YYYY-MM-DD). Por defecto hoy")
        p.add_argument(
            "--chapters",
            help="Capitulos a procesar, ej. '17' o '01-10,84'. Por defecto todos",
        )
        p.add_argument("--verbose", action="store_true")

    p = sub.add_parser("init", help="Crea el warehouse y sus tablas")
    p.add_argument("--verbose", action="store_true")
    p.set_defaults(func=cmd_init)

    p = sub.add_parser("smoke", help="Verifica que la API responda desde esta maquina")
    p.add_argument("--verbose", action="store_true")
    p.set_defaults(func=cmd_smoke)

    p = sub.add_parser("snapshot", help="Descarga un snapshot (reanudable)")
    comun(p)
    p.add_argument(
        "--intervenciones",
        choices=("auto", "si", "no"),
        default="auto",
        help="auto = solo en el primer snapshot del mes",
    )
    p.add_argument("--historicos", action="store_true", help="Incluye la serie retrospectiva")
    p.add_argument("--concurrency", type=int, help="Requests simultaneas (default 5)")
    p.add_argument(
        "--only",
        help="Corre solo estos endpoints, separados por coma "
        "(tree, tributaciones, preferencias, intervenciones, historicos)",
    )
    p.add_argument(
        "--max-minutes",
        type=float,
        help="Presupuesto de tiempo por endpoint. Al agotarse corta limpio y "
        "el comando queda listo para retomar",
    )
    p.add_argument(
        "--max-rps", type=float, help="Techo de requests por segundo (default 8)"
    )
    p.set_defaults(func=cmd_snapshot)

    p = sub.add_parser("normativa", help="Norma fundante de cada alicuota")
    comun(p)
    p.add_argument("--full", action="store_true", help="Backfill completo en vez de deltas")
    p.add_argument("--dry-run", action="store_true", help="Solo cuenta las tuplas pendientes")
    p.add_argument("--concurrency", type=int)
    p.add_argument("--max-minutes", type=float, help="Presupuesto de tiempo; al agotarse corta limpio")
    p.add_argument(
        "--clusters",
        help="Clusters a pedir: 'importacion' o una lista como '3,5,6'. Por defecto todos",
    )
    p.set_defaults(func=cmd_normativa)

    p = sub.add_parser(
        "altas-bajas",
        help="Recalcula altas y bajas de un snapshot sin reparsear el crudo",
    )
    comun(p)
    p.set_defaults(func=cmd_altas_bajas)

    p = sub.add_parser(
        "historicos-cobertura",
        help="Rearma la serie retrospectiva y su cobertura sin reparsear el snapshot",
    )
    comun(p)
    p.set_defaults(func=cmd_historicos_cobertura)

    p = sub.add_parser(
        "correspondencias",
        help="Vigencia de cada posicion y correspondencias entre altas y bajas",
    )
    comun(p)
    p.set_defaults(func=cmd_correspondencias)

    p = sub.add_parser(
        "historicos-pendientes",
        help="Posiciones cuya historia quedo sin medir; --reintentar las vuelve a pedir",
    )
    comun(p)
    p.add_argument("--reintentar", action="store_true")
    p.add_argument("--concurrency", type=int)
    p.set_defaults(func=cmd_historicos_pendientes)

    p = sub.add_parser("parse", help="Reconstruye las tablas derivadas desde data/raw")
    comun(p)
    p.set_defaults(func=cmd_parse)

    p = sub.add_parser("vigencias", help="Reconstruye la tabla vigencias")
    comun(p)
    p.set_defaults(func=cmd_vigencias)

    p = sub.add_parser(
        "verificar-crudo",
        help="Lee todos los shards del snapshot y falla si alguno esta roto",
    )
    comun(p)
    p.set_defaults(func=cmd_verificar_crudo)

    p = sub.add_parser("validate", help="Valida un snapshot")
    comun(p)
    p.set_defaults(func=cmd_validate)

    p = sub.add_parser("report", help="Escribe el reporte Markdown del snapshot")
    comun(p)
    p.set_defaults(func=cmd_report)

    p = sub.add_parser("export", help="Exporta parquet y csv")
    comun(p)
    p.add_argument("--out", help="Directorio destino")
    p.set_defaults(func=cmd_export)

    p = sub.add_parser("run", help="Corrida completa de punta a punta")
    comun(p)
    p.add_argument("--intervenciones", choices=("auto", "si", "no"), default="auto")
    p.add_argument("--historicos", action="store_true")
    p.add_argument("--concurrency", type=int)
    p.add_argument("--skip-normativa", action="store_true")
    p.add_argument("--only")
    p.add_argument("--max-minutes", type=float)
    p.add_argument("--max-rps", type=float)
    p.add_argument("--out")
    p.set_defaults(func=cmd_run)

    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    return int(args.func(args) or 0)


if __name__ == "__main__":
    raise SystemExit(main())
