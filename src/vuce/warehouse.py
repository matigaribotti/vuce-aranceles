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
