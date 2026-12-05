"""Esquema y conexion del warehouse DuckDB."""

from __future__ import annotations

from contextlib import contextmanager
from collections.abc import Iterator
from pathlib import Path

import duckdb

from vuce.config import WAREHOUSE_PATH, ensure_dirs

SCHEMA = """
-- Checkpointing del fetcher. Una fila por request logica del snapshot.
-- `endpoint` y `attempts` no estaban en la especificacion original pero son
-- necesarios: hay varios endpoints por posicion, y hace falta distinguir
-- "fallo definitivo" de "fallo y se recupero tras reintentos".
CREATE TABLE IF NOT EXISTS fetch_log (
    snapshot_date DATE      NOT NULL,
    endpoint      VARCHAR   NOT NULL,
    posicion_sim  VARCHAR   NOT NULL,
    operacion     VARCHAR   NOT NULL,
    status        VARCHAR   NOT NULL,   -- ok | http_error | agotado
    http_code     INTEGER   NOT NULL,
    raw_path      VARCHAR   NOT NULL,
    sha256        VARCHAR   NOT NULL,
    attempts      INTEGER   NOT NULL,
    ts            TIMESTAMP NOT NULL
);

-- Universo de posiciones vigentes por fecha, con altas y bajas.
CREATE TABLE IF NOT EXISTS nomenclador (
    fecha_snapshot        DATE    NOT NULL,
    posicion_sim          VARCHAR NOT NULL,
    posicion_ncm8         VARCHAR NOT NULL,
    sufijo                VARCHAR,
    letra_verificadora    VARCHAR NOT NULL,
    capitulo              VARCHAR NOT NULL,
    seccion               VARCHAR,
    descripcion           VARCHAR,
    unidad_medida         VARCHAR,
    unidad_medida_desc    VARCHAR,
    fuente                VARCHAR NOT NULL,   -- arca | vuce
    evento                VARCHAR NOT NULL,   -- alta | vigente | baja
    PRIMARY KEY (fecha_snapshot, posicion_sim, fuente)
);

-- Registro plano de cada corrida: una fila por posicion x operacion x fecha.
CREATE TABLE IF NOT EXISTS snapshots (
    fecha_snapshot                        DATE    NOT NULL,
    posicion_sim                          VARCHAR NOT NULL,
    operacion                             VARCHAR NOT NULL,
    posicion_ncm8                         VARCHAR NOT NULL,
    sufijo                                VARCHAR,
    letra_verificadora                    VARCHAR NOT NULL,
    descripcion                           VARCHAR,
    capitulo                              VARCHAR,
    seccion                               VARCHAR,
    unidad_medida                         VARCHAR,
    derecho_importacion_extrazona         DOUBLE,
    derecho_importacion_intrazona         DOUBLE,
    arancel_externo_comun                 DOUBLE,   -- efectivo (VUCE)
    arancel_externo_comun_base            DOUBLE,   -- base MERCOSUR (ARCA)
    derecho_importacion_especifico_minimo DOUBLE,
    derecho_exportacion                   DOUBLE,
    derecho_exportacion_adicional         DOUBLE,   -- residual, ver DATA_DICTIONARY
    tasa_estadistica                      DOUBLE,
    reintegro_extrazona                   DOUBLE,
    reintegro_intrazona                   DOUBLE,
    iva                                   DOUBLE,
    iva_adicional                         DOUBLE,
    percepcion_ganancias                  DOUBLE,
    percepcion_iibb                       DOUBLE,
    impuestos_internos                    DOUBLE,
    licencia_automatica                   BOOLEAN,
    tiene_intervenciones                  BOOLEAN,
    intervenciones_obligatorias           INTEGER,
    intervenciones_optativas              INTEGER,
    tiene_prohibicion                     BOOLEAN,
    tiene_dumping                         BOOLEAN,
    es_bien_capital                       BOOLEAN,
    es_bien_informatica                   BOOLEAN,
    fecha_actualizacion_posicion          DATE,
    PRIMARY KEY (fecha_snapshot, posicion_sim, operacion)
);

-- Formato largo de tributos: preserva TODOS los conceptos que devuelve la API,
-- incluidos los que no tienen columna propia en `snapshots`, y el nivel del
-- nomenclador donde esta definida cada alicuota.
CREATE TABLE IF NOT EXISTS tributos (
    fecha_snapshot     DATE    NOT NULL,
    posicion_sim       VARCHAR NOT NULL,
    operacion          VARCHAR NOT NULL,
    cluster            INTEGER NOT NULL,
    subcluster         INTEGER,
    concepto           VARCHAR NOT NULL,
    concepto_normalizado VARCHAR,
    valor              DOUBLE,
    valor_texto        VARCHAR,
    posicion_definicion VARCHAR,
    nivel_definicion   VARCHAR,           -- capitulo | partida | ncm8 | sim
    PRIMARY KEY (fecha_snapshot, posicion_sim, operacion, cluster, subcluster)
);

-- Norma que fundamenta cada alicuota. Backfill completo una vez y luego solo
-- para las tuplas cuyo valor cambio respecto del snapshot anterior.
CREATE TABLE IF NOT EXISTS normativa (
    posicion_definicion VARCHAR NOT NULL,
    operacion           VARCHAR NOT NULL,
    cluster             INTEGER NOT NULL,
    orden               INTEGER NOT NULL,
    abreviatura         VARCHAR,
    numero              INTEGER,
    anio                INTEGER,
    texto               VARCHAR,
    titulo_resumido     VARCHAR,
    texto_resumido      VARCHAR,
    id_infoleg          INTEGER,
    primera_vez_visto   DATE    NOT NULL,
    PRIMARY KEY (posicion_definicion, operacion, cluster, orden)
);

CREATE TABLE IF NOT EXISTS preferencias (
    fecha_snapshot   DATE    NOT NULL,
    posicion_sim     VARCHAR NOT NULL,
    posicion_ncm8    VARCHAR NOT NULL,
    operacion        VARCHAR NOT NULL,
    acuerdo          VARCHAR NOT NULL,
    acuerdo_id       INTEGER,
    tipo_preferencia VARCHAR,
    pais_origen      VARCHAR NOT NULL,
    pais_id          INTEGER,
    pais_iso2        VARCHAR,
    es_mercosur      BOOLEAN,
    alicuota         DOUBLE,             -- % de preferencia (`pp`)
    nomenclatura     VARCHAR,            -- nomenclatura en que se negocio
    posicion_acuerdo VARCHAR,
    observaciones    VARCHAR
);

CREATE TABLE IF NOT EXISTS intervenciones (
    fecha_snapshot      DATE    NOT NULL,
    posicion_sim        VARCHAR NOT NULL,
    operacion           VARCHAR NOT NULL,
    intervencion_id     INTEGER NOT NULL,
    regimen_id          INTEGER,
    regimen             VARCHAR,
    organismo_id        INTEGER,
    organismo           VARCHAR,
    tipo_intervencion   INTEGER,          -- 1 obligatoria | 2 optativa
    obligatoria         BOOLEAN,
    es_prohibicion      BOOLEAN,
    activa              BOOLEAN,
    tipo_destinacion    INTEGER,
    estado_mercaderia   INTEGER,
    pais_origen         INTEGER,
    pais_destino        INTEGER,
    PRIMARY KEY (fecha_snapshot, posicion_sim, operacion, intervencion_id)
);

-- Tabla principal para analisis econometrico. Una fila por posicion x
-- operacion x combinacion de alicuotas, con valid_to NULL = vigente.
CREATE TABLE IF NOT EXISTS vigencias (
    posicion_sim                          VARCHAR NOT NULL,
    operacion                             VARCHAR NOT NULL,
    posicion_ncm8                         VARCHAR NOT NULL,
    valid_from                            DATE    NOT NULL,
    valid_to                              DATE,
    fuente_vigencia                       VARCHAR NOT NULL, -- historicos | snapshots
    hash_payload                          VARCHAR NOT NULL,
    derecho_importacion_extrazona         DOUBLE,
    derecho_importacion_intrazona         DOUBLE,
    arancel_externo_comun                 DOUBLE,
    derecho_importacion_especifico_minimo DOUBLE,
    derecho_exportacion                   DOUBLE,
    tasa_estadistica                      DOUBLE,
    reintegro_extrazona                   DOUBLE,
    reintegro_intrazona                   DOUBLE,
    iva                                   DOUBLE,
    iva_adicional                         DOUBLE,
    percepcion_ganancias                  DOUBLE,
    percepcion_iibb                       DOUBLE,
    unidad_medida                         VARCHAR,
    descripcion                           VARCHAR,
    motivo_cambio                         VARCHAR,
    PRIMARY KEY (posicion_sim, operacion, valid_from)
);

-- Serie retrospectiva de cambios que publica VUCE (`/posiciones/historicos/`),
-- con datos desde 2021. Permite sembrar `vigencias` sin esperar a acumular
-- snapshots. Cubre solo las variables del nomenclador: no trae IVA,
-- percepciones, tasa de estadistica ni preferencias.
CREATE TABLE IF NOT EXISTS historicos_nomenclador (
    posicion_sim                          VARCHAR NOT NULL,
    fecha                                 DATE    NOT NULL,
    motivo                                VARCHAR,
    descripcion                           VARCHAR,
    unidad_medida                         VARCHAR,
    derecho_exportacion                   DOUBLE,
    arancel_externo_comun                 DOUBLE,
    derecho_importacion_extrazona         DOUBLE,
    derecho_importacion_intrazona         DOUBLE,
    reintegro_extrazona                   DOUBLE,
    reintegro_intrazona                   DOUBLE,
    derecho_importacion_especifico_minimo DOUBLE,
    capturado_en                          DATE    NOT NULL,
    PRIMARY KEY (posicion_sim, fecha)
);

-- Desde y hasta cuando existio cada posicion, a resolucion de snapshot. Sirve
-- para reconstruir el universo de posiciones de un momento dado, que es lo que
-- define la muestra de un analisis.
--
-- `valid_from` es el primer snapshot en que se observo y `valid_to` el primero
-- en que ya no estaba: la fecha real del cambio esta en algun punto entre dos
-- snapshots y no se interpola. `desde_censurada` marca las posiciones que ya
-- existian cuando empezamos a mirar, cuyo `valid_from` es la fecha en que
-- arranco el dataset y no la fecha en que nacieron.
CREATE TABLE IF NOT EXISTS posiciones_vigencia (
    posicion_sim    VARCHAR NOT NULL,
    valid_from      DATE    NOT NULL,
    valid_to        DATE,
    desde_censurada BOOLEAN NOT NULL,
    PRIMARY KEY (posicion_sim, valid_from)
);

-- Con que posiciones se corresponde una que se partio, se fusiono o se
-- recodifico. Permite llevar un dato registrado bajo un codigo al universo de
-- posiciones de otro momento, sin reescribir el dato original.
--
-- ARCA no publica tabla de correlacion, asi que **esto es inferido** y la
-- columna `metodo` dice con que fuerza: `descripcion_identica` comparten los 8
-- digitos del NCM y la descripcion caracter por caracter; `mismo_ncm8`
-- comparten solo los digitos; `manual` se cargo a mano contra una norma.
--
-- `prefijo_comun` es cuantos caracteres comparten las dos descripciones desde
-- el principio. Esta para que el umbral de confianza lo elija quien analiza y
-- no yo: la division del 2026-12-01 partio "Squeezy/Squeeze/Squishy o
-- similares" en "Squeezy Dumplings" y "Los demas", y los dos pares salen
-- `mismo_ncm8` aunque el primero comparta 81 caracteres y el segundo cero.
CREATE TABLE IF NOT EXISTS correspondencias (
    posicion_vieja    VARCHAR NOT NULL,
    posicion_nueva    VARCHAR NOT NULL,
    fecha             DATE    NOT NULL,
    metodo            VARCHAR NOT NULL,
    tipo              VARCHAR,
    prefijo_comun     INTEGER NOT NULL,
    descripcion_vieja VARCHAR,
    descripcion_nueva VARCHAR,
    PRIMARY KEY (posicion_vieja, posicion_nueva, fecha)
);

-- Que contesto `/posiciones/historicos` para cada posicion, que no es lo mismo
-- que cuantos eventos trajo. La API tiene dos formas de no decir nada y solo
-- una es una respuesta:
--
--   `[]`            -> `sin_cambios`: dice que no hay historia registrada.
--   cuerpo vacio    -> `no_medido`: no es una respuesta, es un fallo silencioso.
--
-- Tratarlas igual metia 102 posiciones en el panel como si no hubieran
-- cambiado nunca entre 2021 y 2026, sin evidencia de eso: falsos controles.
-- Que el cuerpo vacio es un fallo y no un dato esta medido: 11 posiciones que
-- en el snapshot 2026-09-10 contestaron con historia real contestaron vacio en
-- el 2026-12-01.
CREATE TABLE IF NOT EXISTS historicos_cobertura (
    fecha_snapshot DATE    NOT NULL,
    posicion_sim   VARCHAR NOT NULL,
    estado         VARCHAR NOT NULL,   -- con_historia | sin_cambios | no_medido
    eventos        INTEGER NOT NULL,
    PRIMARY KEY (fecha_snapshot, posicion_sim)
);

CREATE TABLE IF NOT EXISTS validaciones (
    fecha_snapshot DATE    NOT NULL,
    chequeo        VARCHAR NOT NULL,
    severidad      VARCHAR NOT NULL,   -- ok | warning | error
    valor          VARCHAR,
    detalle        VARCHAR,
    ts             TIMESTAMP NOT NULL
);
"""


@contextmanager
def connect(path: Path | None = None, read_only: bool = False) -> Iterator[duckdb.DuckDBPyConnection]:
    ensure_dirs()
    target = path or WAREHOUSE_PATH
    connection = duckdb.connect(str(target), read_only=read_only)
    try:
        if not read_only:
            connection.execute(SCHEMA)
        yield connection
    finally:
        connection.close()


def init(path: Path | None = None) -> None:
    with connect(path) as connection:
        tables = connection.execute(
            "SELECT table_name FROM information_schema.tables "
            "WHERE table_schema = 'main' ORDER BY table_name"
        ).fetchall()
    print(f"Warehouse listo en {path or WAREHOUSE_PATH}")
    for (name,) in tables:
        print(f"  - {name}")
