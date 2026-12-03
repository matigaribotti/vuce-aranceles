# CHANGELOG de datos

Un registro por snapshot: que cambio en el nomenclador, que cambio en las
alicuotas y que de eso es **politica tributaria** y que es **correccion de la
fuente**. La distincion no es cosmetica: un cambio de medicion que se interpreta
como cambio de politica produce un resultado econometrico falso.

Append-only. Ninguna entrada se reescribe.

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
