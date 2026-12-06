# Diccionario de datos

Cada variable con su definición, su fuente exacta (endpoint y campo) y su
fundamento legal cuando el sitio lo expone.

Convención transversal: **todas las alícuotas están en puntos porcentuales**
(`16.00` = 16%), salvo `derecho_importacion_especifico_minimo`, que es un
derecho específico, y `preferencias.alicuota`, que es un *porcentaje de
preferencia* sobre el arancel, no una alícuota.

Un `NULL` en una columna tributaria significa **"no corresponde a esta
operación"** o **"no observado en este tramo"**, nunca "cero". La distinción
importa: cero es una política, `NULL` es ausencia de dato.

---

## Fuentes

| Fuente | Host | Qué aporta | Frecuencia |
|---|---|---|---|
| ARCA — Arancel Integrado | `serviciosweb.afip.gob.ar` | Universo de posiciones, sufijos, **alícuotas base** del AEC | 1 request/día |
| VUCE — árbol del nomenclador | `qa.ci.vuce.gob.ar` | Alícuotas **efectivas**, flags LA/BK/BIT/dumping, fecha de última modificación | Semanal |
| VUCE — tributaciones | ídem | Alícuotas efectivas por concepto, y nivel del nomenclador donde están definidas | Semanal |
| VUCE — preferencias | ídem | Preferencias por país y acuerdo | Semanal |
| VUCE — intervenciones | ídem | Intervenciones, licencias, prohibiciones | **Mensual** |
| VUCE — históricos | ídem | Serie retrospectiva de cambios desde 2021 | Una vez (backfill) |
| VUCE — obtenerCluster | ídem | **Norma fundante** con `id_infoleg` | Backfill + deltas |

### Advertencia central: alícuota base vs. alícuota efectiva

ARCA, `/cice/posicion` y `/posiciones/historicos` publican la **alícuota base**
del Arancel Externo Común. El árbol del nomenclador y `/tributaciones`
publican la **efectivamente aplicada** cuando una norma nacional la modifica
(listas de excepción al AEC, régimen azucarero, bienes de capital).

Difieren en **599 de 33.036 posiciones** (1,81%) para derecho de importación
extrazona. Ejemplos verificados:

| Posición | Concepto | Base (ARCA) | Efectiva (VUCE) |
|---|---|---:|---:|
| `8403.90.00.000D` | DI extrazona | 12,60 | **2,00** |
| `1701.14.00.000K` | DI intrazona | 16,00 | **20,00** |

**Las columnas del dataset traen la efectiva.** La base está disponible aparte
en `snapshots.arancel_externo_comun_base`, para quien quiera estudiar la brecha.

---

## Tabla `snapshots`

Registro plano de cada corrida: una fila por `posicion_sim` × `operacion` ×
`fecha_snapshot`. Es el insumo de `vigencias`, no la tabla de análisis.

### Identificación

| Columna | Tipo | Definición | Fuente |
|---|---|---|---|
| `fecha_snapshot` | DATE | Fecha de la corrida | Generada |
| `posicion_sim` | VARCHAR | Posición SIM, 11 dígitos + letra verificadora (`1701.14.00.000K`) | ARCA `nomenclador`, campo P.A. |
| `operacion` | VARCHAR | `I` importación, `E` exportación | Parámetro de consulta |
| `posicion_ncm8` | VARCHAR | NCM 8 dígitos, derivado (`17011400`). Para agregaciones | Derivado |
| `sufijo` | VARCHAR | Los 3 dígitos de apertura SIM sobre el NCM8 (`000`) | Derivado |
| `letra_verificadora` | VARCHAR | Dígito verificador alfabético (`K`) | Derivado |
| `descripcion` | VARCHAR | Descripción de la apertura SIM | árbol `.descripcion` / ARCA |
| `capitulo` | VARCHAR | Capítulo NCM, 2 dígitos | Derivado |
| `seccion` | VARCHAR | Sección NCM en romanos (`IV`) | Derivado del mapa capítulo→sección |
| `unidad_medida` | VARCHAR | Código de unidad estadística (`01` = kilogramo) | árbol `.unidad` / ARCA |

### Derechos de importación

| Columna | Definición | Fuente | Norma |
|---|---|---|---|
| `derecho_importacion_extrazona` | DIE. Arancel aplicado a mercadería de fuera del MERCOSUR | `tributaciones` cluster 6, respaldo árbol | `obtenerCluster` |
| `derecho_importacion_intrazona` | DII. Arancel aplicado a mercadería intra-MERCOSUR | `tributaciones` cluster 5 | `obtenerCluster` |
| `arancel_externo_comun` | AEC efectivamente aplicado | `tributaciones` cluster 3 | Dec. 557/23 y modif. |
| `arancel_externo_comun_base` | AEC **base** del nomenclador, sin excepciones nacionales | ARCA `nomenclador`, campo 5 | Dec. 557/23 |
| `derecho_importacion_especifico_minimo` | DIEM. Derecho específico mínimo (no ad valorem) | árbol `.derechos_importacion_especifico_minimo` | — |

### Derechos y estímulos a la exportación

| Columna | Definición | Fuente | Norma |
|---|---|---|---|
| `derecho_exportacion` | DE. Retención a la exportación | `tributaciones` cluster 4 | `obtenerCluster` |
| `derecho_exportacion_adicional` | **No usar sin verificar.** Ver nota abajo | árbol `.derecho_exportacion_adicional` | — |
| `reintegro_extrazona` | RE. Reintegro a exportaciones extrazona | `tributaciones` cluster 43 | Dec. 557/23 Anexo I |
| `reintegro_intrazona` | RI. Reintegro a exportaciones intra-MERCOSUR | `tributaciones` cluster 16 | ídem |

> **`derecho_exportacion_adicional`.** Vale `12.00` en 11.159 posiciones,
> `0.00` en 74 y `NULL` en 21.803. **No se suma al derecho de exportación
> efectivo**: `1109.00.00.000G` tiene `adicional = 12.00` y `/tributaciones`
> reporta `DE = 1.00`, no 13. Es un campo residual de la tabla del nomenclador
> y no tiene un `cluster` propio, así que el sitio tampoco expone qué norma lo
> fundamenta. Se conserva por fidelidad al origen y se documenta como no
> utilizable para calcular la carga tributaria.

### Impuestos y percepciones (solo importación)

| Columna | Definición | Fuente |
|---|---|---|
| `tasa_estadistica` | TE. Tasa de estadística | `tributaciones` cluster 36 |
| `iva` | Alícuota general de IVA | cluster 13 |
| `iva_adicional` | IVA adicional (percepción RG 2937) | cluster 14 |
| `percepcion_ganancias` | Percepción de Impuesto a las Ganancias | cluster 15 |
| `percepcion_iibb` | Percepción de Ingresos Brutos | cluster 12 |
| `impuestos_internos` | Impuestos internos | cluster 11 |

### Restricciones no arancelarias

| Columna | Tipo | Definición | Fuente |
|---|---|---|---|
| `licencia_automatica` | BOOLEAN | Sujeta a Licencia Automática (LA) | árbol `.la` |
| `tiene_intervenciones` | BOOLEAN | Tiene al menos una intervención registrada | derivado |
| `intervenciones_obligatorias` | INTEGER | Cantidad con `tipo_intervencion = 1` | `intervenciones` |
| `intervenciones_optativas` | INTEGER | Cantidad con `tipo_intervencion = 2` | ídem |
| `tiene_prohibicion` | BOOLEAN | Algún régimen es de prohibición | ídem, por texto del régimen |
| `tiene_dumping` | BOOLEAN | Alcanzada por medida antidumping | árbol `.dumping` |
| `es_bien_capital` | BOOLEAN | Bien de capital (BK) | árbol `.bk` |
| `es_bien_informatica` | BOOLEAN | Bien de informática y telecomunicaciones (BIT) | árbol `.bit` |
| `fecha_actualizacion_posicion` | DATE | Última modificación de la posición según VUCE | árbol `.actualizado` |

> **Sobre Licencias No Automáticas (LNA).** El flag `la` cubre la licencia
> automática. Para la LNA no existe un campo propio: aparecería como un
> régimen dentro de `intervenciones`. En el relevamiento de 60 posiciones
> (81 regímenes distintos) **no se observó un régimen explícito de LNA**, lo
> que puede deberse al tamaño de la muestra o a la desregulación de 2024-2025.
> Antes de usar una variable LNA hay que barrer el catálogo completo de
> regímenes; por eso no se creó una columna que hoy sería engañosa.

---

## Tabla `vigencias`

**Tabla principal para análisis econométrico.** Una fila por `posicion_sim` ×
`operacion` × combinación de alícuotas, con `valid_from` / `valid_to`
(`NULL` = vigente). Intervalos semiabiertos: `[valid_from, valid_to)`.

| Columna | Definición |
|---|---|
| `valid_from` | Fecha desde la que rige esa combinación |
| `valid_to` | Fecha hasta la que rigió; `NULL` = vigente |
| `fuente_vigencia` | `historicos` o `snapshots`. **Leer la advertencia** |
| `hash_payload` | SHA-256 truncado del vector de alícuotas. Es lo que define un cambio |
| `motivo_cambio` | Texto del cambio que informa VUCE (solo en tramos `historicos`) |

Las columnas de alícuotas son las mismas de `snapshots`.

> **Advertencia sobre `fuente_vigencia`.** La serie se arma encadenando dos
> fuentes. Los tramos `historicos` vienen de la serie retrospectiva de VUCE,
> que **publica alícuotas base** —igual que ARCA— y no incluye IVA,
> percepciones ni tasa de estadística (quedan `NULL`). Los tramos `snapshots`
> vienen de las corridas propias y traen el vector completo con alícuotas
> efectivas.
>
> En consecuencia, **el intervalo que nace en la fecha del primer snapshot
> puede reflejar el cambio de fuente y no un cambio de política.** Para
> `1701.14.00.000K` importación, la DII salta de 16 a 20 en ese corte: la
> política no cambió, cambió de dónde sale el número. Filtrar por
> `fuente_vigencia` antes de interpretar ese punto como un evento. El validador
> reporta cuántos intervalos están en esa condición
> (`corte_historicos_snapshots`).

---

## Tabla `tributos` (formato largo)

La verdad completa y sin recortes de lo que devuelve la API. `snapshots` es una
proyección ancha de esta tabla y **descarta los conceptos de baja frecuencia**;
si el análisis los necesita, salen de acá.

| Columna | Definición |
|---|---|
| `cluster` | Id del concepto tributario en VUCE |
| `subcluster` | Id de la regla concreta que fija el valor |
| `concepto` | Sigla o nombre tal como lo devuelve la API |
| `concepto_normalizado` | Nombre estable mapeado en `config.CLUSTER_LABELS` |
| `valor` | Alícuota, en puntos porcentuales |
| `posicion_definicion` | **Posición del nomenclador donde está definida la alícuota** |
| `nivel_definicion` | `capitulo`, `partida`, `ncm8` o `sim` |

> `posicion_definicion` es una variable de interés en sí misma: dice a qué
> altura del nomenclador se legisló cada alícuota. Medido sobre 300 posiciones
> × 2 operaciones: 33,0% se define a nivel capítulo, 12,0% a nivel NCM8 y
> 54,8% a nivel SIM.

### Catálogo de conceptos

| cluster | `concepto_normalizado` | Op | Frecuencia relevada |
|---:|---|---|---|
| 3 | `arancel_externo_comun` | I | 300/300 |
| 5 | `derecho_importacion_intrazona` | I | 300/300 |
| 6 | `derecho_importacion_extrazona` | I | 300/300 |
| 12 | `percepcion_iibb` | I | 297/300 |
| 13 | `iva` | I | 298/300 |
| 14 | `iva_adicional` | I | 288/300 |
| 15 | `percepcion_ganancias` | I | 300/300 |
| 36 | `tasa_estadistica` | I | 300/300 |
| 11 | `impuestos_internos` | I | 10/300 |
| 53 | `lista_nacional_excepciones_aec` | I | 9/300 |
| 58 | `lista_nacional_excepciones_aec_dec460_23` | I | 1/300 |
| 60 | `iva_exentos_conforme_opcion` | I | 1/300 |
| 61 | `derecho_importacion_extrazona_bienes_usados` | I | 44/300 |
| 4 | `derecho_exportacion` | E | 300/300 |
| 16 | `reintegro_intrazona` | E | 300/300 |
| 43 | `reintegro_extrazona` | E | 300/300 |
| 57 | `derecho_exportacion_mipymes` | E | 160/300 |
| 59 | `derecho_exportacion_advalorem_eeuu` | E | 2/300 |

Un `cluster` que aparezca y no esté en la tabla se guarda igual, con
`concepto_normalizado = NULL`. El diccionario se actualiza, el pipeline no se
rompe.

---

## Tabla `normativa`

Norma que fundamenta cada alícuota. Se une a `tributos` por
`(posicion_definicion, operacion, cluster)`.

| Columna | Definición |
|---|---|
| `abreviatura` | `Dec.`, `Ley.`, `Res.` |
| `numero`, `anio` | Número y año de la norma |
| `texto` | Cita corta (`Dec. 557/23`) |
| `titulo_resumido`, `texto_resumido` | Título y resumen oficiales |
| `id_infoleg` | **Id en InfoLEG**: `https://servicios.infoleg.gob.ar/infolegInternet/verNorma.do?id={id_infoleg}` |
| `orden` | Posición en la lista; una alícuota puede tener varias normas |
| `primera_vez_visto` | Snapshot en que se capturó |

**Cobertura, y por qué hay que cruzarla con `LEFT JOIN`.** No toda alícuota
tiene norma publicada. En el snapshot 2026-12-01 se preguntaron las 99.083
tuplas de los clusters de importación y 439 volvieron con respuesta pero sin
norma: la fuente contesta y no dice cuál la fundamenta. Un `INNER JOIN` entre
`tributos` y `normativa` las borra en silencio, y el resultado parece decir
que esas alícuotas no existen. El chequeo `alicuotas_sin_norma` del reporte
publica el número de cada snapshot.

Que una tupla no esté acá puede significar dos cosas distintas, y se
distinguen por `fetch_log`: si tiene fila `ok` para el endpoint `normativa`,
se preguntó y la fuente no publicó norma; si no la tiene, nunca se preguntó.
Los clusters de exportación e impuestos internos están en el segundo caso por
decisión: se recolectan solo los seis de importación (ver `CLUSTERS_IMPORTACION`
en `src/vuce/normativa.py`).

---

## Tabla `preferencias` (formato largo)

| Columna | Definición |
|---|---|
| `acuerdo` | Sigla del acuerdo (`AAP.CE/36`, `SGP`) |
| `tipo_preferencia` | Marco (`ALADI`, `SGP`) |
| `pais_origen` | País que otorga o recibe la preferencia |
| `pais_iso2` | Código ISO-2 |
| `es_mercosur` | El país es miembro del MERCOSUR |
| `alicuota` | **Porcentaje de preferencia** (`pp`), no una alícuota |
| `nomenclatura` | Año de la nomenclatura en que se negoció (`1993`, `2017`) |
| `posicion_acuerdo` | Posición tal como figura en el acuerdo |

> `nomenclatura` y `posicion_acuerdo` son imprescindibles: las preferencias se
> negociaron en nomenclaturas de distintos años y `posicion_acuerdo` puede no
> coincidir con la posición consultada. Compararlas entre sí sin controlar por
> nomenclatura produce comparaciones falsas.

> **Granularidad.** Las preferencias se piden a nivel NCM8 y se replican a las
> posiciones SIM de ese NCM8. El supuesto de uniformidad se verificó en
> 150/150 grupos y el validador lo re-chequea en cada corrida
> (`preferencias_replicadas`).

> El bloque `reos` (reglas de origen) que devuelve el mismo endpoint **no se
> modela**. Queda en el crudo por si se quiere incorporar.

---

## Tabla `intervenciones`

| Columna | Definición |
|---|---|
| `intervencion_id`, `regimen_id` | Ids en VUCE |
| `regimen` | Nombre del régimen |
| `organismo` | Organismo que interviene (SENASA, INAL, ...) |
| `tipo_intervencion` | 1 obligatoria, 2 optativa |
| `obligatoria` | `tipo_intervencion = 1` |
| `es_prohibicion` | El nombre del régimen contiene "prohibic"/"prohibid" |
| `activa` | La intervención está vigente |
| `tipo_destinacion`, `estado_mercaderia` | Condiciones de aplicación |
| `pais_origen`, `pais_destino` | Ids de país si la intervención es específica |

> `es_prohibicion` se deriva por texto porque VUCE no expone un campo. Es una
> heurística: verificar antes de usarla como variable dependiente.

---

## Tabla `nomenclador`

Histórico de altas y bajas. Una fila por `fecha_snapshot` × `posicion_sim` ×
`fuente`, con `evento` en `alta`, `vigente` o `baja`.

`fuente` es `arca` si la posición está en ARCA pero no apareció en el árbol de
VUCE, y `vuce` si apareció en ambos.

---

## Tabla `historicos_nomenclador`

Volcado de la serie retrospectiva de VUCE. Es acumulativa y se reemplaza por
posición, no por snapshot. Alimenta el arranque de `vigencias`.

Cubre solo variables del nomenclador y, como se advirtió, con alícuotas base.

**No es sólo un backfill.** Además del tramo anterior al primer snapshot propio
—que sí se baja una vez—, trae eventos **entre** snapshots con su fecha exacta.
El snapshot del 2026-12-01 trajo 646 eventos de 220 posiciones fechados entre el
2026-09-22 y el 2026-12-01: cambios que por nuestra cuenta sólo sabríamos
ubicados en una ventana de 82 días. Por eso el endpoint corre en cada snapshot y
no una sola vez.

---

## Tabla `historicos_cobertura`

Qué contestó `/posiciones/historicos` para cada posición, que **no es lo mismo**
que cuántos eventos trajo. Una fila por `fecha_snapshot` × `posicion_sim`.

La API tiene dos formas de no decir nada y sólo una es una respuesta:

| `estado` | qué contestó | cómo leerlo |
|---|---|---|
| `con_historia` | una lista con eventos | hay historia, y está en `historicos_nomenclador` |
| `sin_cambios` | `[]` | la API **afirma** que no hay historia registrada |
| `no_medido` | HTTP 200 con el cuerpo vacío | **no se sabe**. No es una respuesta |

Tratar `no_medido` como "no cambió" mete falsos controles en el panel. Que el
cuerpo vacío sea un fallo y no un dato está medido: **11 posiciones que en el
snapshot 2026-09-10 contestaron con historia real contestaron vacío en el
2026-12-01**. Su historia la tenemos sólo porque el pase de septiembre alcanzó a
capturarla.

En el snapshot 2026-12-01: 32.920 `con_historia`, 4 `sin_cambios` y 113
`no_medido`. El validador las reporta como aviso y
`vuce historicos-pendientes --reintentar` las vuelve a pedir.

---

## Tabla `posiciones_vigencia`

Desde y hasta cuándo existió cada posición. Sirve para reconstruir el universo
de posiciones de un momento dado, que es lo que define la muestra de un
análisis.

| columna | qué es |
|---|---|
| `valid_from` | primer snapshot en que se observó |
| `valid_to` | primer snapshot en que ya **no** estaba; `NULL` = vigente |
| `desde_censurada` | `true` si `valid_from` es el primer snapshot del dataset y no un nacimiento |

**La resolución es la de los snapshots, no la del cambio real.** Una posición
que aparece entre el 10 de septiembre y el 1 de diciembre figura como vigente
desde el 1 de diciembre; la fecha verdadera está en algún punto de esos 82 días
y no se interpola.

`desde_censurada` importa para cualquier cálculo de antigüedad: en el estado
actual 33.036 de los 33.039 intervalos la tienen en `true`, porque ya existían
cuando el dataset empezó a mirar.

---

## Tabla `correspondencias`

Con qué posiciones se corresponde una que se partió, se fusionó o se recodificó.
Permite llevar un dato registrado bajo un código al universo de posiciones de
otro momento **sin reescribir el dato original**, que queda guardado bajo la
posición que tenía en el momento del registro.

**Esto es inferido, no declarado.** ARCA no publica tabla de correlación: su zip
trae el nomenclador, las notas de capítulo y los sufijos, nada más. La columna
`metodo` dice con qué fuerza:

| `metodo` | qué comparten |
|---|---|
| `descripcion_identica` | los 8 dígitos del NCM y la descripción, carácter por carácter |
| `mismo_ncm8` | los 8 dígitos del NCM, pero no la descripción |
| `manual` | se cargó a mano contra una norma; no la produce el pipeline |

`tipo` es `division`, `fusion`, `recodificacion` o `reorganizacion` según
cuántas posiciones hay de cada lado dentro del mismo NCM8.

`prefijo_comun` cuenta cuántos caracteres comparten las dos descripciones desde
el principio, **para que el umbral de confianza lo elija quien analiza**. La
división del 2026-12-01 partió `9503.00.80.100A`
("Squeezy/Squeeze/Squishy o similares") en `9503.00.80.110D` ("Squeezy
Dumplings") y `9503.00.80.190E` ("Los demás"): los dos pares son `mismo_ncm8`,
pero uno comparte 81 caracteres y el otro cero.

Una baja sin ninguna alta en su mismo NCM8 no genera fila, y eso también es
información: `2306.90.90.000N` tiene su `valid_to` puesto y ningún sucesor
visible.

---

## Tabla `fetch_log`

Checkpointing del fetcher, y la base de los porcentajes de cobertura.

| `status` | Significado |
|---|---|
| `ok` | HTTP 200 |
| `permanente` | 4xx no reintentable, típicamente posición inexistente |
| `agotado` | Se agotaron los reintentos tras 429/5xx o error de transporte |

`attempts` guarda cuántos intentos hicieron falta: permite distinguir "falló y
se recuperó" de "falló definitivamente". Es relevante porque
`/comex/intervenciones/posicion` devuelve 500 intermitentes bajo uso sostenido.

---

## Tabla `validaciones`

Un registro por chequeo y snapshot, con `severidad` en `ok`, `warning` o
`error`. Es lo que alimenta el reporte Markdown.
