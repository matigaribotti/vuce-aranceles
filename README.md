# Panel de aranceles argentinos por posición SIM

Dataset reproducible y con dimensión temporal del tratamiento arancelario y
tributario que Argentina aplica a cada posición SIM de 11 dígitos, para
importación y exportación. Corre periódicamente y acumula historia.

- **Universo:** 33.036 posiciones SIM activas (al 2026-09-10).
- **Granularidad:** posición SIM + letra verificadora (`1701.14.00.000K`), con
  `posicion_ncm8` como columna derivada para agregaciones.
- **Fuentes:** VUCE (API JSON) para el tratamiento efectivo; ARCA (Arancel
  Integrado) para el universo y las alícuotas base.

El reconocimiento previo, con la evidencia detrás de cada decisión de diseño,
está en [RECON.md](RECON.md). La definición de cada variable y su fuente legal,
en [DATA_DICTIONARY.md](DATA_DICTIONARY.md). Los límites reales de la API
—incluido el bloqueo por IP— y el trabajo pendiente, en
[LIMITES_API.md](LIMITES_API.md).

---

## Instalación

Requiere Python 3.11 o superior.

```bash
python3.11 -m venv .venv
```

```bash
.venv/bin/pip install -e .
```

En Windows: `py -3.11 -m venv .venv` y después `.venv\Scripts\pip install -e .`

Dependencias: `httpx`, `tenacity`, `polars`, `duckdb`. Nada más.

> **Nota sobre la versión de Python.** El código se desarrolló y probó con
> 3.12.13 porque esta máquina no tiene 3.11 instalado. No usa sintaxis
> posterior a 3.11 y los workflows de CI corren sobre 3.11.

---

## Uso

Antes de la primera corrida larga, verificá que la API responda desde donde
vayas a correr:

```bash
.venv/bin/vuce smoke
```

Corrida completa de punta a punta:

```bash
.venv/bin/vuce run
```

Eso encadena: snapshot, parseo, normativa (deltas), vigencias, exports y reporte.

### Comandos individuales

| Comando | Qué hace |
|---|---|
| `vuce init` | Crea el warehouse y sus tablas |
| `vuce smoke` | Verifica que la API responda desde esta máquina |
| `vuce snapshot` | Descarga un snapshot. **Reanudable** |
| `vuce parse` | Reconstruye las tablas derivadas desde `data/raw/` |
| `vuce normativa` | Norma fundante: `--full` para backfill, sin flag para deltas |
| `vuce vigencias` | Reconstruye la tabla `vigencias` |
| `vuce validate` | Valida el snapshot |
| `vuce report` | Escribe `reports/YYYY-MM-DD.md` |
| `vuce export` | Escribe parquet y csv en `data/out/` |
| `vuce run` | Todo lo anterior en orden |

Flags útiles en casi todos: `--date YYYY-MM-DD`, `--chapters 17` o
`--chapters 01-10,84`, `--verbose`.

Para probar sin bajar 33.000 posiciones:

```bash
.venv/bin/vuce run --chapters 17 --intervenciones si --historicos
```

### Primera corrida (backfill)

En este orden:

```bash
.venv/bin/vuce snapshot --intervenciones si --historicos
```

```bash
.venv/bin/vuce parse && .venv/bin/vuce normativa --full && .venv/bin/vuce vigencias
```

```bash
.venv/bin/vuce validate && .venv/bin/vuce report && .venv/bin/vuce export
```

El `--historicos` trae la serie retrospectiva de VUCE y siembra `vigencias`
con historia real desde 2021, en vez de empezar de cero.

---

## Tiempo esperado por corrida

Concurrencia 5, que es el límite que nos autoimponemos contra un sitio público.

### Medido

| Componente | Requests | Tiempo | Tasa |
|---|---:|---:|---:|
| Zip de ARCA | 1 | 2 s | — |
| Crawl del árbol (universo completo) | 14.357 | **641 s** | 22,4 req/s |

El crawl del árbol se corrió completo, de punta a punta: 14.357 requests, cero
errores, cero HTTP 429.

### Medido

Todo lo de abajo está **medido** con el techo de 8 req/s vigente, no
extrapolado. Las cifras viejas de esta tabla eran de septiembre, de antes de que
existiera el techo de velocidad, y subestimaban el tiempo a la mitad: la base
decía 1 h 50 m y son 3 h 32 m.

| Endpoint | Requests | Tiempo | Medido en |
|---|---:|---:|---|
| `tree` | 14.354 | **30 m** | 2026-12-01 |
| `preferencias` | 21.008 | **44 m** | 2026-12-01 |
| `tributaciones` | 66.074 | **138 m** · 139 m | 2026-12-01 · 2026-12-06 |
| `historicos` | 33.037 | 195 m · **250 m** | 2026-12-03 · 2026-12-06 |
| `intervenciones` | 66.074 | **496 m** (8 h 16 m) | 2026-12-05 |
| `vuce parse` (sin red) | — | **120 m** · 100 m | 2026-12-05 · 2026-12-06 |

Donde hay dos cifras, la segunda es la primera corrida completa del semanal.
Las tributaciones repitieron el tiempo al minuto. **La serie retrospectiva
tardó 250 m contra los 195 m medidos tres días antes**, un 28% más, con
reintentos de hasta 8 intentos para una misma request: su presupuesto de 300 m
quedó con 50 m de margen. No lo subí porque un corte ahí no rompe nada —la
materialización no depende de este endpoint y lo que falte se reintenta al
siguiente pase—, pero es el número a vigilar.

El semanal completo del 2026-12-06, de punta a punta: **9 h 24 m**. El árbol y
las preferencias juntos 74 m, las tributaciones 139 m, la serie retrospectiva
250 m, y la materialización con validación y publicación 100 m. No entra en un
job de 6 h y por eso corre en jobs encadenados. Las intervenciones corren
aparte, el día 1 de cada mes, también en tramos.

> **El cron es best-effort y puede atrasarse horas.** El semanal está
> programado a las 07:00 UTC del domingo y GitHub lo largó a las 16:09: nueve
> horas tarde. No rompe nada porque la fecha del snapshot se resuelve cuando el
> job arranca y no cuando se programó, pero una cadena de nueve horas largada
> con nueve de atraso termina al día siguiente. No hay que leer la hora de un
> release como la hora del cron.

Un detalle que importa al estimar: el tiempo de un endpoint **no** es sus
requests divididas por el techo de velocidad. `historicos` pide 2,4 intentos por
request e `intervenciones` 2,5, así que con el techo en 8 el ritmo efectivo es
de 2,2 a 2,9 req/s. Subir el techo no los acelera: el cuello es la latencia de
cada respuesta.

Comprimido, el crudo del snapshot con intervenciones adentro ocupa ~412 MB.

> **Sobre el viejo techo de 1,9 req/s de las intervenciones.** Se midió desde
> una conexión residencial y con el circuit breaker viejo, y por eso se lo dio
> por obsoleto. El pase completo del 2026-12-05 lo dejó en su lugar: sostuvo
> **2,2 a 2,4 req/s** con el techo configurado en 8. O sea que el número viejo
> estaba cerca, y la extrapolación que lo reemplazaba —hecha multiplicando el
> ratio de reintentos por el ritmo de otro endpoint, y que daba ~10 horas— falló
> en los dos parámetros. Lo real fueron 8 h 16 m y un ratio de 2,53.
>
> La lección quedó en el diseño y no sólo en el texto: los workflows largos
> corren en tramos encadenados, que no dependen de acertar la estimación. Ver
> [LIMITES_API.md](LIMITES_API.md) sección −1.

> El backfill de normativa resultó bastante más barato de lo estimado en
> RECON.md (donde se proyectaron ~7 h): las respuestas de `obtenerCluster` son
> chicas y se midieron entre 74 y 105 req/s. Aun así la cifra de arriba es
> conservadora porque esas mediciones fueron sobre lotes chicos y con
> conexiones ya calientes.

---

## Estructura

> Los exports incluyen csv además de parquet, como pide el brief, pero el csv
> de `preferencias` solo pesa ~250 MB contra 1,7 MB del parquet equivalente.
> Si el espacio importa (este proyecto vive en Dropbox), borrá los `.csv` de
> `data/out/` después de usarlos: se regeneran con `vuce export`.

```
src/vuce/          código
data/raw/          respuestas crudas por fecha de snapshot (NO versionado)
data/warehouse.duckdb
data/out/          exports parquet + csv
reports/           un reporte Markdown por snapshot
logs/
```

### Almacenamiento

`data/raw/` acumula ~45 MB comprimidos por semana más ~130 MB por mes:
**del orden de 4 GB por año**. No entra en un repo git y tampoco conviene en
Dropbox, donde este proyecto vive hoy.

Por eso:

- `data/raw/`, `data/warehouse.duckdb` y `logs/` están en `.gitignore`.
- Los workflows publican el crudo y el warehouse como **assets de GitHub
  Releases** (un release `raw-YYYY-MM-DD` por snapshot, más un release
  `warehouse` que se sobrescribe).
- Al repo se commitean solo los reportes y los parquet de `data/out/`.

Si preferís S3, R2 o un disco externo, el cambio está acotado a los pasos de
publicación de los workflows; el pipeline no asume dónde vive el crudo.

> **Si corrés local en Dropbox:** excluí `data/raw/` y `.venv/` de la
> sincronización, o vas a sincronizar decenas de miles de archivos y varios GB.

### Formato del crudo

Un shard NDJSON comprimido por capítulo y endpoint
(`data/raw/2026-09-10/tributaciones/17.ndjson.gz`), no un archivo por request.
Un snapshot son ~167.000 requests; esa cantidad de archivos chicos es
inmanejable en Windows, en Dropbox y en cualquier backup.

Cada línea conserva el **cuerpo textual exacto** de la respuesta, más url,
código HTTP, timestamp, intentos y sha256. El crudo sigue siendo crudo.

El formato aprovecha que los miembros gzip concatenados forman un gzip válido:
se puede appendear sin reescribir, que es lo que hace la corrida reanudable.

---

## Reanudable y append-only

- Cada request queda registrada en `fetch_log` con su estado. Al reejecutar un
  snapshot, lo que ya está en `ok` o `permanente` no se vuelve a pedir.
  Verificado: la segunda corrida sobre el mismo snapshot hace **cero requests**.
- Ningún snapshot previo se sobrescribe ni se borra.
- Las tablas derivadas (`snapshots`, `tributos`, `preferencias`, ...) sí se
  reescriben por fecha de snapshot: son materializaciones. `vuce parse` sobre
  un snapshot viejo lo reconstruye con la lógica de parseo actual sin volver a
  pedir nada a la API.

---

## Automatización

Workflows en `.github/workflows/`:

| Workflow | Cuándo | Qué hace |
|---|---|---|
| `snapshot-semanal.yml` | Domingos 07:00 UTC | Árbol, preferencias, tributaciones y serie retrospectiva, en jobs encadenados; después parseo, normativa (deltas de importación), vigencias, correspondencias y reporte |
| `intervenciones.yml` | Día 1 de cada mes, y manual | Pase completo de intervenciones en tramos encadenados, y la materialización al cerrar |
| `normativa.yml` | Manual | Norma fundante, en tramos encadenados y acotable por tributo |
| `descarga-chunk.yml` | — | Un tramo de descarga; lo llaman los dos de arriba, no se lanza solo |
| `historicos.yml` | Manual | Pase completo de la serie retrospectiva |
| `derivadas.yml` | Manual | Rearma las tablas calculadas sin pedir nada a la API ni reparsear |
| `smoke.yml` | Manual | Verifica que la IP del runner no esté bloqueada |

`backfill-normativa.yml` también se eliminó: hacía lo mismo que `normativa.yml`
pero en un solo job sin tramos, sin poder acotar por tributo y **sin grupo de
concurrencia**, así que lanzarlo mientras corría cualquier otro workflow habría
hecho que los dos se pisaran la última publicación del warehouse.

Están separados a propósito. Las intervenciones son el 76% del volumen y más de
la mitad del tiempo; juntarlas con el resto pondría el job muy por encima del
**límite de 6 horas** de los runners de GitHub.

`intervenciones.yml` reemplazó a `snapshot-mensual.yml`, que corría cuatro
tramos los días 1 a 4 de cada mes y **rehacía las tablas en cada tramo**: 2 h de
CPU cada vez, tres de ellas tiradas, y tres publicaciones de datos a medio hacer
como estado oficial del dataset. Resolvía además la fecha con `date -u +%F` y
después pedía el crudo de ese día; como el semanal corre los domingos y el día 1
casi nunca cae domingo, en una corrida automática se caía al restaurar. Ahora la
fecha sale del warehouse: el snapshot más reciente que existe.

Tampoco se shardean en paralelo: 8 shards × 5 requests simultáneas serían 40
contra un sitio público de gobierno. Los tramos de `intervenciones.yml` corren
**en serie**, encadenados con `needs`, y cada uno publica el crudo y el
warehouse antes de ceder el turno al siguiente. En paralelo se pisarían el
mismo asset de release y uno de los dos perdería lo que bajó.

El workflow semanal corre primero un job `smoke` que falla rápido si la API no
responde desde el runner, para no descubrirlo a las dos horas de corrida.

### Configuración

Definí la variable de repositorio `VUCE_CONTACT_EMAIL` con tu mail
(Settings → Secrets and variables → Actions → Variables). Va en el User-Agent
de cada request.

### Bloqueo por IP

**El sitio bloquea con un 403 del WAF (openresty) en todos los endpoints**,
incluido `/auth/generate`, y sin ningún HTTP 429 previo que avise. El bloqueo es
**por IP**: con la conexión de casa bloqueada, un runner de GitHub obtuvo token
y HTTP 200 al mismo tiempo.

**Qué lo dispara no se sabe.** Se probaron y se descartaron dos explicaciones
—el volumen acumulado y la tasa de reintentos—; el detalle de las mediciones
que las refutan está en [LIMITES_API.md](LIMITES_API.md) sección −1. La regla
operativa no depende del mecanismo: `historicos` e `intervenciones` se corren
siempre desde un runner de GitHub, nunca desde una conexión propia.

El pipeline aborta la corrida ante el primer 403 en vez de seguir gastando
requests, y esas requests **no** se marcan como fallo definitivo, así que la
reejecución las retoma. El `vuce smoke` de cada workflow verifica que la IP
esté habilitada antes de empezar.

Sugerencia operativa **para una conexión propia**, que es donde se midieron los
dos bloqueos: no más de ~40.000 requests por día y separar las fases largas por
días. Es una cota conservadora, no un umbral medido. Desde un runner, un pase de
64.297 intentos en 3 h 13 no disparó nada. Los detalles y el procedimiento de
recuperación están en [LIMITES_API.md](LIMITES_API.md).

Si igual quisieras correrlo local en Windows, es el mismo comando (`vuce run`)
y el Programador de tareas alcanza. La única diferencia es que el crudo y el
warehouse quedan en tu disco en vez de en Releases.

---

## Variables de entorno

| Variable | Default | Para qué |
|---|---|---|
| `VUCE_BASE_URL` | `https://qa.ci.vuce.gob.ar` | Host de la API |
| `ARCA_ZIP_URL` | zip del Arancel Integrado | Fuente del universo |
| `VUCE_CONTACT_EMAIL` | *(vacío)* | Mail de contacto en el User-Agent. **Definila**: sin ella el User-Agent queda sin vía de contacto |
| `VUCE_MAX_CONCURRENCY` | `5` | Requests simultáneas |
| `VUCE_REQUEST_TIMEOUT` | `45` | Timeout por request, en segundos |
| `VUCE_MAX_ATTEMPTS` | `6` | Reintentos antes de dar por agotada una request |

> `VUCE_BASE_URL` es configurable a propósito: el bundle de producción de VUCE
> apunta hoy a un host llamado `qa`, lo que sugiere una configuración de build
> no intencional que podrían corregir sin aviso. Si eso pasa, se cambia la
> variable, no el código.

---

## Advertencias para el análisis

Tres cosas que hay que leer antes de usar el dataset para estimar algo. Las
tres están desarrolladas en [DATA_DICTIONARY.md](DATA_DICTIONARY.md).

1. **Alícuota base vs. efectiva.** ARCA y la serie retrospectiva publican la
   base; el dataset trae la efectiva. Difieren en 599 posiciones.
2. **El corte en `vigencias`.** El intervalo que nace en la fecha del primer
   snapshot puede reflejar el cambio de fuente, no un cambio de política.
   Filtrar por `fuente_vigencia`.
3. **`derecho_exportacion_adicional` no se suma** al derecho de exportación
   efectivo. Es un campo residual del nomenclador.

Y si el dataset tiene `tiene_intervenciones` en `NULL`, es porque esa capa
quedó pendiente: ver [LIMITES_API.md](LIMITES_API.md) §4 para completarla.

Una última sobre el diseño: la granularidad SIM no es un capricho. Entre el 9% y el
29% de los NCM8 con más de una posición SIM tienen tributación o intervenciones
distintas entre sus posiciones. Agregar a NCM8 destruiría variación real.
