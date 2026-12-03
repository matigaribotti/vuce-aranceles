# Límites operativos de la API de VUCE

Lo que aprendimos empujando la API de verdad, en cuatro corridas:
**2026-09-10**, **2026-12-01**, **2026-12-02** y **2026-12-03**.

Las secciones 1 y 2 son de la primera corrida y **quedaron superadas**: están
abajo tal cual se escribieron, porque muestran qué creíamos con un solo caso de
evidencia. La sección 0 también quedó corregida por la corrida del 2026-12-03,
que está primero porque es la medición más fuerte que tenemos.

---

## -1. Corrección del 2026-12-03: la tasa de error no alcanza para explicar el bloqueo

La sección 0 concluye que el 403 lo dispara la tasa de reintentos y no el
volumen. **La corrida del 2026-12-03 refuta la primera mitad de esa frase.**

`historicos` corrió completo desde un runner de GitHub Actions: 26.537
posiciones en 3 h 13 m, cero fallas permanentes, sin un solo 403. Y el ratio de
intentos fue **2,42**, prácticamente idéntico al 2,47 que el 2026-12-02 nos
costó un bloqueo en 44 minutos desde la conexión de casa.

| fecha | origen | requests | intentos/fila | resultado |
|---|---|---:|---:|---|
| 2026-12-02 | IP residencial | 16.054 | 2,47 | **403 a los 44 min** |
| 2026-12-03 | runner de Actions | 64.297 | **2,42** | sin bloqueo, 3 h 13 m |

Con el mismo ratio y **cuatro veces el volumen**, no hubo bloqueo. Entonces el
ratio no es la causa: es una propiedad del endpoint, que se degrada igual
pidiéndole desde donde sea.

### Qué queda en pie y qué no

- **En pie:** el ratio ~2,4 de `historicos` es intrínseco al endpoint, y el
  breaker que escala y abandona sigue siendo necesario (sin él la corrida del
  2026-12-02 insistió 27 veces contra un endpoint caído).
- **Caído:** que la tasa de error *dispare* el bloqueo. No lo dispara sola.
- **No sabemos** por qué una sí y la otra no. La única variable que cambió es
  la IP de origen, y lo esperable sería lo contrario: los WAF suelen tratar
  peor a una IP de centro de datos que a una residencial. No tenemos evidencia
  para afirmar el mecanismo, y tres correcciones seguidas sobre este tema son
  razón suficiente para no proponer una cuarta hipótesis sin medirla.

### Regla operativa, que no depende del mecanismo

`historicos` e `intervenciones` se corren **desde Actions**, nunca desde la
conexión de casa. Eso está medido: dos de dos bloqueos desde casa, cero de uno
desde Actions sobre cuatro veces el volumen. La IP de casa quedó bloqueada
mientras un runner obtenía token y HTTP 200 en el mismo momento, así que el
bloqueo es por IP y correr desde Actions no arriesga el acceso propio.

---

## 0. Qué dispara el bloqueo: la tasa de error, no el volumen

> **CORREGIDA por la sección -1.** El 2026-12-03 un ratio de 2,42 sobre cuatro
> veces el volumen no produjo bloqueo. La parte de esta sección que sigue
> siendo válida es que el volumen limpio no bloquea; la que no, que la tasa de
> error alcance para explicar el 403.

Tres corridas, y la variable que las separa no es el tamaño.

| fecha | endpoints | requests | intentos/fila | resultado |
|---|---|---:|---:|---|
| 2026-09-10 | `intervenciones`, `historicos` | ~105.000 | 3,8–4,1 | **403 a la ~1 h 30 m** |
| 2026-12-01 | `tree`, `tributaciones`, `preferencias` | 101.436 | **1,00** | sin bloqueo, 3 h 32 m |
| 2026-12-02 | `historicos` | 16.054 | 2,47 | **403 a los 44 min** |

**La corrida que no bloqueó es 6,3 veces más grande que la que sí.** 101.436
requests limpias a 8 req/s durante tres horas y media no produjeron ni un 403.
16.054 requests con 2,47 intentos por fila lo produjeron en 44 minutos.

El `fetch_log` guarda `attempts` por fila, así que la métrica es verificable:

```sql
SELECT snapshot_date, endpoint, COUNT(*) filas, SUM(attempts) intentos,
       ROUND(SUM(attempts)*1.0/COUNT(*), 2) ratio
FROM fetch_log GROUP BY 1, 2 ORDER BY ratio DESC;
```

Los cinco endpoints se parten en dos grupos sin zona gris: `tree`,
`tributaciones` y `preferencias` dan ratio **1,00** y nunca bloquearon;
`historicos` e `intervenciones` dan **2,47 a 4,07** y bloquearon las dos veces
que se corrieron.

### Por qué pasa

`/posiciones/historicos` y `/comex/intervenciones/posicion` se degradan bajo uso
sostenido y devuelven 5xx para *todas* las posiciones. Ante eso, el cliente
reintentaba con `MAX_ATTEMPTS=8`, de modo que cada posición podía emitir hasta
ocho requests. El circuit breaker amortiguaba —8 fallas seguidas, 90 s de
pausa— pero su enfriamiento era **fijo y no se rendía nunca**: el 2026-12-02 se
abrió **27 veces en 44 minutos**, un ciclo cada 98 segundos, insistiendo contra
un endpoint que no se recuperaba.

El resultado es un patrón de tráfico con ~60% de respuestas de error, que es
exactamente lo que un WAF busca. No nos bloquearon por pedir mucho: nos
bloquearon por insistir.

### El "techo de 1,9 req/s" no existía

La sección 2 concluye que `intervenciones` tiene un techo de 1,9 req/s
independiente de la concurrencia. **Era nuestro propio breaker.** El 2026-12-02
`historicos` midió 2,4 req/s con el breaker abriéndose cada 98 segundos: si se
descuentan las pausas, el endpoint responde a la tasa que se le pida. La
estimación de ~9 h 40 m para un pase completo de `intervenciones`, y los cuatro
tramos del workflow mensual que se diseñaron para esquivarla, no tienen
fundamento.

### Qué se cambió en el código

El breaker ahora **escala y se rinde** (`src/vuce/http.py`):

- Enfriamiento escalado por apertura consecutiva: 90 s, 180 s, 360 s, 600 s
  (`BREAKER_FACTOR`, topeado en `BREAKER_ENFRIAMIENTO_MAX`).
- Tras `BREAKER_MAX_APERTURAS` aperturas consecutivas (4) se levanta
  `EndpointDegradado` y **se abandona el endpoint**. Lo pendiente queda como no
  terminal, así que la reejecución lo retoma; los otros endpoints de la misma
  corrida siguen normalmente. Es distinto de `BloqueoIP`, que aborta todo.
- El contador vuelve a cero tras `BREAKER_RECUPERACION` éxitos seguidos (200),
  para que una degradación transitoria no acumule hacia el abandono.

Con esta lógica, la corrida del 2026-12-02 habría cortado a los ~20 minutos tras
~1.500 requests desperdiciadas, en vez de 44 minutos y ~9.500.

### Presupuesto corregido

Lo que importa no es cuántas requests mandás, es cuántas fallan.

- **`tree`, `tributaciones`, `preferencias`:** 101.436 en una jornada están
  verificadas como seguras a 8 req/s. El snapshot semanal se puede correr desde
  una IP residencial sin reparos.
- **`historicos`, `intervenciones`, `normativa`:** son el riesgo real, por su
  tasa de error, no por su tamaño. Correrlos desde una IP que importe es la
  decisión equivocada: van a IP de datacenter, o se aceptan cortes.
- **Regla operativa:** si el ratio `intentos/filas` de un endpoint pasa de
  ~1,2 durante una corrida, el riesgo ya no es el volumen que falta, es el que
  ya se mandó.

---

## 1. Hay bloqueo por IP, y no avisa

> **SUPERADA por la sección 0.** Esta sección atribuye el bloqueo al volumen
> acumulado. Con la corrida del 2026-12-01 —101.436 requests sin bloqueo— esa
> conclusión quedó refutada. Se conserva como registro.

**El hallazgo más importante, y el que más cambia el diseño.**

Tras **~105.000 requests en ~1 h 30 m**, el sitio empezó a devolver:

```
HTTP 403
<html><head><title>403 Forbidden</title></head>
<body><center><h1>403 Forbidden</h1></center>
<hr><center>openresty</center></body></html>
```

Características verificadas:

- **Es un bloqueo de IP, no de endpoint.** Devuelve 403 en *todos* los
  endpoints, incluido `POST /auth/generate`: sin token no se hace nada.
- **Es el WAF (openresty), no la aplicación.** El cuerpo es HTML de nginx, no
  el JSON de error que devuelve la API.
- **No hay ningún aviso previo.** Cero HTTP 429 en toda la corrida. El sitio
  pasa de responder normalmente a bloquear, sin escalón intermedio.

### Qué dice esto sobre RECON.md

En el reconocimiento escribí *"no observé rate limiting en ningún momento"* y
*"cero 429"*. Las dos afirmaciones eran ciertas para el volumen que había
probado, pero la conclusión que insinuaban —que no hay límite— era falsa. **El
límite existe; se aplica por volumen acumulado y se manifiesta como un ban de
IP, no como un 429.** Un reconocimiento de 20.000 requests no alcanzaba para
verlo.

También matiza el punto 7 de RECON.md: sigue siendo cierto que el sitio
responde desde IPs de datacenter, pero eso vale para el *acceso inicial*. Con
volumen sostenido te bloquea igual, venga de donde venga.

### Presupuesto seguro sugerido

No conocemos el umbral exacto. Lo que sabemos:

| Dato | Valor |
|---|---|
| Requests antes del bloqueo | ~105.000 |
| Ventana | ~1 h 30 m |
| Tasa promedio sostenida | ~19 req/s |

Hasta tener más evidencia, sugiero **no pasar de ~40.000 requests por día
desde una misma IP**, con pausas entre fases. Es conservador a propósito: el
costo de equivocarse es quedar bloqueado y no poder correr nada.

### Cuánto dura el bloqueo

**No lo sabemos.** No lo probamos porque insistir contra un WAF que acaba de
bloquearte es la forma más rápida de convertir un bloqueo temporal en uno
permanente.

Procedimiento recomendado: esperar **24 h** y hacer **una sola** request de
prueba:

```bash
.venv/bin/vuce smoke
```

Si sigue en 403, esperar otras 24 h. No automatizar reintentos contra un 403.

---

## 2. El endpoint de intervenciones tiene un techo duro

> **SUPERADA por la sección 0.** El techo de 1,9 req/s era el circuit breaker
> propio, no el servidor. El procedimiento en cuatro tramos de la sección 4 se
> diseñó alrededor de este error. Se conserva como registro.

`/comex/intervenciones/posicion` se degrada bajo uso sostenido: devuelve
HTTP 500 para *todas* las posiciones y se recupera solo. Esto ya estaba en
RECON.md; lo nuevo es la cuantificación.

### Medición

| Concurrencia | Requests | Tiempo | Tasa | Caídas |
|---:|---:|---:|---:|---:|
| 5 | 644 | 314 s | **2,0 req/s** | 3 |
| 2 | 1.635 | 854 s | **1,9 req/s** | 7 |

**Bajar la concurrencia no cambia nada.** El techo es del servidor.

El patrón es muy regular: tras cada recuperación el endpoint aguanta ~20-30 s
(unas **200 requests**) y se vuelve a caer. Parece una cuota de ~200 requests
por ventana de ~2 minutos, servida como 500 en lugar de 429 — y por eso
**1,9 req/s es el techo real**, se lo pida como se lo pida.

### Consecuencia

**66.072 requests ÷ 1,9 req/s ≈ 9 h 40 m** para un pase completo de
intervenciones sobre las 33.036 posiciones × 2 operaciones.

Mi estimación original en RECON.md (~2 h 20 m) se equivocó por un factor de 4:
extrapolé de una muestra chica que no llegó a disparar la degradación.

Esto rompe el argumento con el que separé el workflow mensual: **no entra en el
límite de 6 h de los runners de GitHub**. Por eso el workflow ahora corre en
cuatro tramos encadenados (ver §4).

---

## 3. Qué cambió en el código a partir de esto

| Cambio | Dónde | Por qué |
|---|---|---|
| Circuit breaker global | `http.py` | Ante 8 respuestas 5xx seguidas frena **todo** el cliente 90 s. Reintentar request por request no sirve cuando la caída es global: los 5 slots concurrentes martillan un endpoint muerto |
| Presupuesto de reintentos más largo | `config.py` | Era de ~31 s contra una caída documentada de ~75 s. Ahora 8 intentos con backoff hasta 120 s |
| **403 aborta la corrida** | `http.py` | Un 403 es un bloqueo de IP, no un problema de esa posición. Se levanta `BloqueoIP` y se corta todo |
| **403 nunca es terminal** | `fetch.py` | Antes se clasificaba como `permanente` junto con el resto de los 4xx. Eso hacía que **30.096 requests bloqueadas quedaran marcadas como definitivas y jamás se reintentaran**. Ahora tienen estado propio, `bloqueado` |
| Purga de fallas previas | `fetch.py` | Al reintentar un endpoint se borran sus filas no terminales, para que la cobertura reportada no quede inflada por filas duplicadas |
| `--max-minutes` | `cli.py` | Presupuesto de tiempo por endpoint: corta limpio y deja todo listo para retomar. Es lo que permite partir una corrida larga en tramos |
| Intervenciones sin consultar → `NULL` | `parse.py` | En un snapshot parcial, una posición sin datos de intervenciones no es una posición *sin* intervenciones. Antes quedaba en `false`/`0`; ahora en `NULL` |

> El bug del 403 marcado como `permanente` era el más grave de todos: habría
> dejado un hueco silencioso y permanente en el dataset. Las 30.096 filas
> afectadas ya se purgaron de `fetch_log`.

---

## 4. Cómo completar las intervenciones

Estado al 2026-09-10: **2.814 de 66.072 requests** descargadas (capítulos 01
a 03 parcialmente). Faltan ~63.300.

### Antes de empezar

1. Verificar que el bloqueo se levantó:

```bash
.venv/bin/vuce smoke
```

2. Si responde OK, **no lanzar nada más ese día**. Esperar al siguiente para
   empezar, con la IP "descansada".

### Procedimiento en tramos

Cuatro tramos de ~2 h 30 m. Cada uno retoma donde quedó el anterior, así que
el comando es **idéntico** las cuatro veces:

```bash
.venv/bin/vuce snapshot --only intervenciones --max-minutes 150
```

Correr **un tramo por día**, no cuatro seguidos: el objetivo es quedar bien
por debajo del umbral de bloqueo. A ~1,9 req/s, 150 minutos son ~17.000
requests por día, menos de la mitad del presupuesto sugerido en §1.

Al terminar cada tramo, el log dice si quedó incompleto:

```
[intervenciones] ok=17100 ... [INCOMPLETO: falta reejecutar]
```

### Cuando termine

```bash
.venv/bin/vuce parse && .venv/bin/vuce vigencias
```

```bash
.venv/bin/vuce validate && .venv/bin/vuce report && .venv/bin/vuce export
```

El validador debe mostrar `cobertura_intervenciones` en 100%.

### Verificación

Mientras la cobertura no esté completa, en `snapshots` las columnas
`tiene_intervenciones`, `intervenciones_obligatorias`,
`intervenciones_optativas` y `tiene_prohibicion` están en **`NULL`** para las
posiciones no consultadas. Para ver cuánto falta:

```sql
SELECT count(*) FILTER (WHERE tiene_intervenciones IS NULL) AS sin_consultar,
       count(*) AS total
FROM snapshots WHERE fecha_snapshot = DATE '2026-09-10';
```

---

## 5. Qué haría distinto la próxima vez

1. **Espaciar las fases.** La corrida hizo árbol, tributaciones, preferencias
   e históricos casi sin pausa. Separarlas por días habría evitado el bloqueo.
2. **Presupuesto diario explícito en el pipeline.** Hoy `--max-minutes` acota
   por tiempo; convendría acotar también por cantidad de requests acumuladas
   contra la misma IP, con estado persistido entre corridas.
3. **Tratar el primer 403 como señal de parada inmediata.** Ya está
   implementado, pero llegó tarde: en esta corrida se gastaron 30.096 requests
   contra una IP ya bloqueada.
4. **No confiar en la ausencia de 429.** Es tentador leer "cero 429" como
   "no hay límite". Acá el límite existía y se aplicaba de otra forma.

---

## 6. Lo que sí quedó completo

El bloqueo llegó tarde en la corrida. Antes de eso se descargó, sin una sola
falla:

| Endpoint | Requests | Resultado |
|---|---:|---|
| Árbol del nomenclador | 14.357 | 33.036 hojas SIM, 570 s |
| Tributaciones (I+E) | 66.072 | 100%, 980 s a 67,5 req/s |
| Preferencias (NCM8, I+E) | 21.008 | 100%, 453 s a 46,4 req/s |

Eso cubre **todas las alícuotas** —derechos, reintegros, IVA, percepciones,
tasa de estadística— y las preferencias por país y acuerdo. El dataset es
utilizable para análisis arancelario y tributario tal como está.

Lo que falta es la capa de restricciones no arancelarias (intervenciones,
licencias, prohibiciones) y la serie retrospectiva completa: de los históricos
entraron 2.772 de 33.036 antes del bloqueo.
