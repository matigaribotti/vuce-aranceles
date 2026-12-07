# CHANGELOG de datos

Un registro por snapshot: que cambio en el nomenclador, que cambio en las
alicuotas y que de eso es **politica tributaria** y que es **correccion de la
fuente**. La distincion no es cosmetica: un cambio de medicion que se interpreta
como cambio de politica produce un resultado econometrico falso.

Append-only. Ninguna entrada se reescribe.

---

## 2026-12-06 (snapshot): primer semanal automático, y la baja que se reinscribía

El primer semanal corrió solo y completo: **9 h 24 m**, los seis jobs en verde,
cobertura 100% en los cuatro endpoints y cero requests perdidas. Arrancó a las
16:09 UTC y no a las 07:00 programadas —el cron de GitHub se atrasó nueve
horas—, lo que no afecta los datos porque la fecha se resuelve cuando el job
arranca.

### Lo que cambió en la semana

215 posiciones × operación con al menos un cambio de alícuota, casi todas
**derecho de exportación bajando de 2,62% a 2,25%** (y de 1,75% a 1,50% en
fertilizantes y abrasivos). Una posición nueva, `3904.22.00.000L`, con derecho
de importación extrazona del 14%.

**La reconsulta automática de la historia no medida funcionó:** de las 113
posiciones que en el snapshot del 1 de diciembre contestaron con el cuerpo
vacío, 112 contestaron esta vez. Queda 1.

### Corrección: las bajas se reinscribían en cada snapshot

El marcado de altas y bajas leía todas las filas del snapshot anterior —sus
propias filas `baja` incluidas— y volvía a insertarlas. Las dos bajas del 1 de
diciembre reaparecieron como bajas del 6 de diciembre, y el reporte anunció dos
bajas en una semana en la que no se dio de baja nada.

Repetido todas las semanas, **una serie de "bajas por período" armada desde
`nomenclador` habría sido pura invención**: cada posición perdida se contaría de
nuevo cada siete días. `posiciones_vigencia` no se contaminó —ahí cada posición
tiene un solo intervalo, con fin el 1 de diciembre—, así que el daño estaba
acotado a la tabla de eventos.

Ahora una posición solo se da de baja si en el snapshot previo estaba viva. La
misma condición faltaba para las altas: una posición dada de baja que reaparece
tiene que contar como alta, y antes pasaba sin marcar. El marcado quedó
idempotente y expuesto como `vuce altas-bajas`, así que un snapshot ya
materializado se corrige sin reparsear el crudo.

**Las dos filas incorrectas del 6 de diciembre se eliminaron** y el snapshot
quedó en 0 altas / 0 bajas, que es lo que corresponde. Es la primera corrección
de filas ya escritas del proyecto: no fue un dato de la fuente mal leído sino un
evento derivado mal calculado, y se rehizo con el mismo código que lo genera.

El primer intento de publicarla **falló, y falló bien**: el guardia que bloquea
toda publicación en la que una tabla pierda filas vio que `nomenclador` pasaba
de 33.039 a 33.037 y cortó. Una corrección que borra filas es legítima, pero el
guardia no puede distinguirla de un accidente. Ahora la excepción se pide
nombrando la tabla y escribiendo el motivo, que queda en el log de la corrida:
una tabla que encoge sin que nadie lo previera sigue siendo un error que
bloquea. No hay interruptor de "ignorar todo".

### Corrección: el denominador de `alicuotas_sin_norma` engañaba

El chequeo contaba sobre lo preguntado en el snapshot. En un snapshot de deltas
eso son 441 tuplas, 439 de ellas la reconsulta de las que nunca trajeron norma,
así que el reporte decía "439 de 441" —cierto y leído al revés—. Ahora el
denominador son las alícuotas con norma conocida: **439 de 99.083**.

---

## 2026-12-06: la normativa de importación, y dos defectos que destapó

### Backfill completo de la norma fundante

Las 99.083 tuplas de los seis clusters de importación quedaron preguntadas:
**328.176 filas de normativa sobre 98.644 tuplas**, en 4 h 02 m y dos tramos,
sin una sola request perdida (99.083 respuestas HTTP 200, todas en el primer
intento). Desde este snapshot el dataset no dice solamente que una posición
paga 14%: dice por qué decreto o resolución lo paga.

Cobertura por cluster (tuplas con norma): AEC 33.037, intrazona 33.031,
extrazona 32.510, lista nacional de excepciones 66.

**439 tuplas contestaron sin norma.** No son un faltante: la fuente responde y
no publica cuál norma fundamenta esa alícuota. Casi todas son el derecho
extrazona definido a nivel NCM8 (319) y las listas nacionales de excepciones
(102). Los clusters de bienes usados (7 tuplas) y la lista del Dec. 460/23
(19 tuplas) no trajeron norma en ningún caso.

Esto importa para quien analice: **un `INNER JOIN` entre `tributos` y
`normativa` borra esas 439 alícuotas en silencio.** El reporte de cada snapshot
ahora publica el número en el chequeo `alicuotas_sin_norma`, y el diccionario
de datos explica cómo distinguir "se preguntó y no hay norma" de "no se
preguntó".

### Defecto 1: el pendiente de normativa nunca llegaba a cero

El contador definía pendiente como "tupla de `tributos` sin filas en
`normativa`". Una tupla que contesta sin norma no deja filas, así que esas 439
quedaban pendientes para siempre. El tramo 2 las volvió a listar, no avanzó, la
cadena se cortó con una advertencia y **el job de cierre quedó salteado con la
descarga completa**: la normativa se publicó igual porque se materializa en
cada tramo, pero el reporte y los exports de esa corrida no se generaron.

Ahora una tupla deja de estar pendiente cuando se preguntó en ese snapshot,
tenga norma o no. Se filtra por fecha de snapshot, así que el siguiente las
vuelve a preguntar una vez: una norma puede publicarse después, y 439 requests
por snapshot no son nada. Es la misma política que para la historia no medida.

### Defecto 2: el guardia de publicación habría volteado el semanal

El paso que cuenta filas antes de rematerializar abre el warehouse en modo
lectura, así que no puede aplicar el esquema. Al preguntar por
`posiciones_vigencia` —agregada al código el 5 de diciembre y todavía ausente
del warehouse publicado— tiraba un error de catálogo y volteaba el paso.

La primera corrida del semanal, programada para el 2026-12-06 a las 07:00 UTC,
se habría caído ahí: **el defecto estaba en el camino de toda materialización,
no en una rama rara.** Ahora una tabla que no existe no se compara, que es lo
correcto: no puede haber encogido algo que no estaba. `historicos_cobertura`
entró además a la lista de tablas vigiladas, que no estaba.

---

## 2026-12-05 (segunda entrada): trazabilidad de posiciones y cobertura de la historia

Cuatro cambios de estructura, ninguno de ellos una corrección de datos ya
publicados: nada de lo que había se reescribió.

### 1. Universo de posiciones con trazabilidad

Dos tablas nuevas, `posiciones_vigencia` y `correspondencias`. La primera dice
desde y hasta cuándo existió cada posición; la segunda, con qué posiciones se
corresponde una que se partió, se fusionó o se recodificó.

Cada observación sigue guardada bajo la posición que tenía **en el momento del
registro** —la única forma de que siga siendo cierta—, y estas tablas son el
puente para traducirla al universo de cualquier otro momento.

Dos advertencias que viven en el esquema y no en la cabeza de nadie:

- La vigencia se observa **a resolución de snapshot**. Una posición que aparece
  entre el 10 de septiembre y el 1 de diciembre figura desde el 1 de diciembre;
  la fecha real está en algún punto de esos 82 días y no se interpola.
- `desde_censurada` marca los 33.036 intervalos cuyo inicio es la fecha en que
  el dataset empezó a mirar y no la fecha en que la posición nació. Sin esa
  marca, cualquier cálculo de antigüedad da un número inventado.

**Las correspondencias son inferidas y la tabla lo dice.** ARCA no publica tabla
de correlación: su zip trae el nomenclador, las notas de capítulo y los sufijos,
nada más. La columna `metodo` distingue `descripcion_identica` de `mismo_ncm8`, y
`prefijo_comun` cuenta cuántos caracteres comparten las dos descripciones **para
que el umbral de confianza lo elija quien analiza**. El único caso del dataset
hasta hoy: `9503.00.80.100A` ("Squeezy/Squeeze/Squishy o similares") se partió en
`9503.00.80.110D` ("Squeezy Dumplings", 81 caracteres en común) y
`9503.00.80.190E` ("Los demás", cero). `2306.90.90.000N` se dio de baja sin
sucesor visible y no genera fila, que también es información.

### 2. La API tiene dos formas de no decir nada, y sólo una es una respuesta

Tabla nueva `historicos_cobertura`. Hasta ahora una posición que contestaba `[]`
y una que contestaba con el cuerpo vacío terminaban igual en el panel: cero
eventos, indistinguibles.

| `estado` | contestó | cómo leerlo | 2026-12-01 |
|---|---|---|---:|
| `con_historia` | lista con eventos | hay historia | 32.920 |
| `sin_cambios` | `[]` | la API **afirma** que no hay | 4 |
| `no_medido` | HTTP 200, cuerpo vacío | **no se sabe** | 113 |

Que el cuerpo vacío es un fallo y no un dato está medido: **11 posiciones que en
el snapshot 2026-09-10 contestaron con historia real contestaron vacío en el
2026-12-01**. Su historia la tenemos sólo porque el pase de septiembre alcanzó a
capturarla. Leer las 113 como "no cambiaron" sería meter falsos controles en el
panel.

El validador las reporta como aviso en vez de dejarlas enterradas bajo una
cobertura del 100%, y `vuce historicos-pendientes --reintentar` las vuelve a
pedir. Quedan pendientes hasta que contesten algo, aunque sea `[]`.

**Corolario sobre `historicos`: no es un backfill que se cierra.** El pase del
2026-12-01 trajo 646 eventos de 220 posiciones fechados **entre** nuestros dos
snapshots. Por nuestra cuenta sólo sabríamos que esos cambios ocurrieron en una
ventana de 82 días; la serie retrospectiva da el día exacto y la norma. Para un
event study esa diferencia es la identificación. El endpoint pasa a correr en
cada snapshot.

### 3. Normativa acotada por tributo

`normativa.yml` reemplaza a `backfill-normativa.yml`: corre en tramos
encadenados y acepta `clusters`. Cada cluster de `tributos` es un tributo
distinto, así que la norma se puede pedir por tributo: el alias `importacion`
son **99.083 tuplas de las 225.770** del universo completo. Entran el derecho
extrazona e intrazona, el AEC y las dos listas nacionales de excepciones al AEC;
esas últimas no son un derecho cobrado pero son la norma por la que una posición
se aparta del AEC, que es el objeto de estudio.

### 4. El workflow mensual tenía una falla que el cron apagado tapaba

`snapshot-mensual.yml` resolvía la fecha con `date -u +%F` y después pedía el
crudo de ese día. El semanal corre los domingos y el día 1 del mes casi nunca
cae domingo: en corrida automática se caía al restaurar 6 de cada 7 meses.
Además rehacía las tablas en cada uno de sus cuatro tramos —2 h de CPU por
tramo, tres tiradas— y publicaba datos a medio hacer como estado oficial.

Se eliminó. El cron del día 1 vive ahora en `intervenciones.yml`, que rehace las
tablas una sola vez y sólo con la descarga completa, y la fecha la resuelve
leyendo el snapshot más reciente que existe en `nomenclador`.

---

## 2026-12-05

**Las intervenciones del snapshot 2026-12-01 están completas.** El endpoint
`/comex/intervenciones/posicion` dice qué organismos tienen que autorizar cada
posición y bajo qué régimen: es la pata **no arancelaria** del dataset.

| | antes | ahora |
|---|---:|---:|
| `intervenciones` (filas) | 28.002 | **659.669** |
| posiciones cubiertas, 2026-12-01 | 0 | **33.037** (100%) |

Las 28.002 filas previas son del snapshot 2026-09-10 y cubren sólo 1.407
posiciones: ese pase se abandonó a mitad de camino. **No se completó
retroactivamente a propósito.** Consultar hoy la API y fechar el resultado en
septiembre sería afirmar que observamos en septiembre algo que observamos en
diciembre, y las intervenciones cambian con el tiempo. El parcial de septiembre
queda como lo que es: 1.407 posiciones genuinamente observadas ese día.

Cobertura: 66.074 de 66.074 requests exitosas, cero errores permanentes, cero
con los reintentos agotados.

**Cuatro columnas de `snapshots` dejaron de ser NULL** para el 2026-12-01:
`tiene_intervenciones`, `intervenciones_obligatorias`, `intervenciones_optativas`
y `tiene_prohibicion`. Antes estaban en NULL porque las intervenciones no se
habían consultado, no porque la posición no tuviera. Esa distinción sigue
vigente para el snapshot 2026-09-10, donde 31.629 posiciones nunca se
consultaron.

Las 33.037 posiciones tienen al menos una intervención en las dos operaciones.
En importación hay 3,73 obligatorias en promedio y 354 posiciones con
prohibición; en exportación, 4,64 y 83. Ninguna tabla arancelaria cambió:
`vigencias` quedó en 153.844 intervalos y `historicos_nomenclador` en 84.072.

### Ritmo medido, que corrige lo estimado

El pase tardó **8 h 16 m** a **2,2-2,4 req/s** sostenidos, con 166.854 intentos
sobre 66.074 requests (ratio 2,53). Yo había proyectado ~10 h suponiendo que el
cuello era la tasa de reintentos (3,80, medida sobre la muestra de septiembre) y
que el ritmo sería el que `historicos` sostuvo en el runner (6,9 intentos/s).
Las dos suposiciones fallaron: el ratio real fue 2,53 y el ritmo nunca se acercó
al techo configurado de 8 req/s. **El cuello es cuánto tarda cada respuesta, no
a qué ritmo se puede pedir**, así que subir `max_rps` no lo acelera. El número
viejo del README (1,9 req/s) estaba más cerca que mi extrapolación.

### Dos defectos del propio workflow, encontrados por esta corrida

1. **El conteo de pendientes nunca llegaba a cero.** Contaba el universo como
   todas las filas de `nomenclador` de la fecha, y ahí entran las filas `baja`:
   posiciones que estaban en el snapshot anterior y ya no están en este, que
   por eso no se piden nunca. Eran 2 posiciones por 2 operaciones, así que la
   cadena cerró informando "4 pendientes" sobre una descarga completa.
2. **La puerta de la materialización se abría desde un tramo que no corrió.**
   Comparaba `faltan == '0'`, y un job salteado deja sus outputs en null: en
   las expresiones de GitHub Actions `null == '0'` es **verdadero**, porque
   castea los dos a número. Los tres tramos que corrieron informaron 26.078, 4
   y 4 pendientes y aun así la materialización arrancó, por el tramo 4 que
   estaba salteado. Dio el resultado correcto por casualidad, porque la
   descarga estaba completa y esos 4 pendientes eran el defecto anterior. Con
   un pase realmente incompleto habría publicado datos parciales como estado
   oficial. Ahora la condición compara contra `'si'`, que ningún null puede
   igualar.

---

## 2026-12-03

**La serie retrospectiva está completa.** `historicos` pasó de 6.500 a 33.037
posiciones bajo el snapshot `2026-12-01`, bajadas desde un runner de GitHub
Actions.

| tabla | antes | ahora |
|---|---:|---:|
| `historicos_nomenclador` | 7.323 | **84.066** |
| `vigencias` | 75.231 | **153.838** |

`vigencias` más que duplicó: 117.734 intervalos vienen de la serie
retrospectiva y 36.104 de snapshots propios. El panel ahora arranca el
**2021-02-05** en lugar del 2026-09-10.

Recordatorio para la estimación: en los intervalos con `fuente_vigencia =
'historicos'` las columnas tributarias (IVA, percepciones, tasa de estadística)
son NULL porque **no fueron observadas**, no porque valgan cero.

### El bloqueo no se explica por la tasa de error

Mismo ratio de intentos (2,42 contra 2,47), cuatro veces el volumen, sin
bloqueo. Corrige la conclusión del 2026-12-02. Detalle en
[LIMITES_API.md](LIMITES_API.md) sección -1.

### Dos huecos conocidos en la serie retrospectiva

1. **113 posiciones** contestan HTTP 200 con cuerpo vacío de forma consistente.
   La API usa esa respuesta para "sin historial registrado", así que en el
   panel no tienen intervalos retrospectivos. **No debe leerse como "no
   cambiaron"**: hay que volver a consultarlas en el próximo snapshot antes de
   tratarlas como dato cerrado.
2. **2 posiciones** (`3003.90.72.600A` y `3003.90.73.300R`) perdieron su
   historia por un defecto del parseo, ya corregido. La API devolvió 1.352 y
   1.349 caracteres de historia el 2026-12-02 y vacío el 2026-12-03, y la regla
   de deduplicación se quedaba con la última aparición. Ahora se queda con la
   última **que trae cuerpo**: un cuerpo vacío es ausencia de evidencia y no
   refuta lo ya observado. Se recuperan al rematerializar.

Ese mismo defecto implica que **la respuesta vacía es intermitente**, no
determinística. Es la razón por la que el punto 1 queda abierto.

---

## 2026-12-02

Corrida de `historicos` **bloqueada por el WAF a los 44 minutos**. No agrega
datos nuevos al panel, pero corrige el modelo de riesgo del proyecto.

- `historicos` bajo el snapshot `2026-12-01`: **6.500 de 33.037** posiciones
  (19,7%), todas con status `ok`. Las 26.537 restantes quedan **no terminales**,
  así que la reejecución las retoma sin volver a pedir las 6.500.
- `vigencias` **no se reconstruyó**: con la serie retrospectiva incompleta,
  rematerializar produciría intervalos que después hay que rehacer. El
  warehouse queda como lo dejó el snapshot del 2026-12-01.

### El bloqueo no es por volumen, es por tasa de error

El 2026-12-01 bajamos 101.436 requests a 8 req/s en 3 h 32 m sin un solo 403.
El 2026-12-02 bajamos 16.054 y nos bloquearon en 44 minutos. La diferencia está
en los reintentos: ratio 1,00 contra 2,47. Detalle en
[LIMITES_API.md](LIMITES_API.md) sección 0.

Consecuencia para los datos: la serie retrospectiva de `historicos` se va a
completar en varias corridas parciales, con días de distancia entre ellas, y
cada posición va a tener su historia leída en una fecha distinta. El
`fetched_at` de cada registro crudo lo preserva. Para una serie retrospectiva
—donde el contenido es la historia pasada de la posición, no su estado de
hoy— esto es inocuo, pero conviene tenerlo presente al auditar provenance.

---

## 2026-12-01

Primer snapshot que cierra el ciclo completo sin fallos. 101.436 requests,
cobertura 100%, cero errores permanentes, cero reintentos agotados.

- Posiciones SIM: **33.037** (+1 neto respecto del 2026-09-10)
- Altas: 3 · Bajas: 2
- Posiciones x operacion con al menos un cambio de alicuota: **1.628**

### Nomenclador

| | Posicion SIM | Descripcion |
|---|---|---|
| alta | `9503.00.80.110D` | Juguete estrujable "Squeezy Dumplings" |
| alta | `9503.00.80.190E` | Los demas |
| alta | `9503.00.99.996P` | Los demas, de plastico |
| baja | `2306.90.90.000N` | Los demas |
| baja | `9503.00.80.100A` | Juguete estrujable "Squeezy/Squeeze/Squishy" o similares |

Las altas y bajas del capitulo 95 son un desdoblamiento, no una creacion: la
posicion `9503.00.80.100A` se reemplaza por `110D` y `190E`. Para una serie de
tratamiento arancelario esto es discontinuidad de identificador, no cambio de
politica.

### Cambios de alicuota por variable

| Variable | Posiciones x op | Transicion dominante |
|---|---:|---|
| `iva_adicional` | 1.242 | 10,5 -> 10 (1.089) y 10,5 -> 20 (153) |
| `derecho_exportacion` | 214 | 3,38 -> 2,62 (196) y 2,25 -> 1,75 (15) |
| `iva` | 148 | 21 -> 10,5 |
| `arancel_externo_comun` | 39 | 18 -> 0 (19), 20 -> 0 (11), 12,6 -> 12 (9) |
| resto | 9 | altas/bajas de posicion y 1 `tasa_estadistica` 3 -> 0 |

### AVISO: el 76% de los cambios es correccion de la fuente, no politica

**`iva_adicional`: los 1.242 cambios son casi con certeza una correccion de
datos de VUCE.** La evidencia:

1. El valor 10,5 **desaparecio por completo** del campo. En septiembre 1.242
   posiciones lo tenian; en diciembre, cero. Un cambio de politica que vacia un
   valor y reparte sus casos entre dos valores distintos (10 y 20) no es un
   cambio de politica: es una reclasificacion.
2. **10,5% no es una alicuota valida de percepcion de IVA.** La percepcion
   adicional de IVA a la importacion es 10% o 20%. 10,5% es la alicuota
   *reducida del IVA*, no de su percepcion. VUCE estaba publicando la alicuota
   del tributo en el campo de su percepcion.
3. El solapamiento con los 148 casos de `iva` 21 -> 10,5 es de solo 18
   posiciones, asi que no se trata de un movimiento conjunto de ambos campos.

**Implicancia para el analisis.** Cualquier estimacion que use `iva_adicional`
con corte en este snapshot va a leer 1.242 saltos simultaneos el 2026-12-01 que
no corresponden a ninguna norma. Hasta que el backfill de `normativa` permita
atribuir cada alicuota a su norma fundante y confirmarlo, tratar ese campo como
**no comparable entre el 2026-09-10 y el 2026-12-01**. Los otros 386 cambios
(derechos de exportacion, IVA, AEC) no muestran este patron y son consistentes
con normativa real.

Los dos cortes de derecho de exportacion comparten factor: 3,38 -> 2,62 y
2,25 -> 1,75 son ambos una reduccion del 22,5%. Es la firma de una sola norma
que recorta proporcionalmente, no de 211 decisiones separadas.

### Nota sobre el intervalo

Entre este snapshot y el anterior pasaron **82 dias**, no una semana: el
proyecto estuvo detenido desde el bloqueo de IP del 2026-09-10 (ver
LIMITES_API.md). Todo cambio listado aca ocurrio en algun momento de esa
ventana, y las fechas de `valid_from` en `vigencias` para estos intervalos
marcan **cuando lo observamos**, no cuando entro en vigencia. La atribucion
temporal fina requiere la norma fundante.

### Pendiente en este snapshot

- `intervenciones`: 0 filas. Excluido deliberadamente del snapshot semanal por
  volumen; corre aparte (LIMITES_API.md seccion 4).
- `normativa`: 0 filas. Sin backfill todavia.
- `historicos`: sin ampliar. La serie retrospectiva sigue siendo la de
  septiembre (7.323 registros, 2.772 posiciones de 33.037).

---

## 2026-09-10

Primer snapshot del proyecto. Base de comparacion, sin snapshot anterior contra
el cual diferenciar.

- Posiciones SIM: 33.036
- Cobertura `tributaciones`: 100% (66.072/66.072)
- `intervenciones`: 28.002 filas, cobertura parcial (2.814 de 66.072 requests).
  La corrida se corto por bloqueo de IP del WAF tras ~105.000 requests.
- `historicos`: 7.323 registros, que siembran `vigencias` hacia atras hasta el
  2021-02-05.
- `divergencia_arca_vuce`: 620 posiciones donde el arancel aplicado por VUCE
  difiere del AEC base de ARCA. Es el objeto de estudio, no un error de
  captura (DATA_DICTIONARY.md, seccion "alicuota base vs. efectiva").
