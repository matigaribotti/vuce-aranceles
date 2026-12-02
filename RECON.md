# RECON.md — Fase 1, reconocimiento

> **Corrección posterior (2026-12-02, tras tres corridas reales).**
> Este encabezado reemplaza una corrección anterior del 2026-09-10 que
> atribuía el bloqueo al **volumen acumulado**. Con un caso más de evidencia,
> esa explicación es falsa.
>
> 1. **"No observé rate limiting en ningún momento"** (§7) sigue siendo cierto
>    en lo literal: no existe el 429. Existe un **403 del WAF**, y lo que lo
>    dispara **no es el volumen, es la tasa de error.** Las tres corridas:
>
>    | fecha | requests | intentos/fila | resultado |
>    |---|---:|---:|---|
>    | 2026-09-10 `intervenciones` + `historicos` | ~105.000 | 3,8–4,1 | **403** |
>    | 2026-12-01 `tree`+`tributaciones`+`preferencias` | 101.436 | **1,00** | sin bloqueo |
>    | 2026-12-02 `historicos` | 16.054 | 2,47 | **403 a los 44 min** |
>
>    101.436 requests limpias no molestaron a nadie. 16.054 con reintentos nos
>    costaron el acceso en 44 minutos. El volumen de la corrida que **no**
>    bloqueó es 6,3 veces el de la que sí.
> 2. **El "techo de 1,9 req/s" de `intervenciones`** (§6 y la corrección
>    anterior) **no es un límite del servidor: era nuestro propio circuit
>    breaker.** El 2026-12-02 `historicos` midió 2,4 req/s con el breaker
>    abriéndose 27 veces en 44 minutos. Descontadas las pausas, el endpoint
>    nunca impuso un techo. La estimación de ~9 h 40 m para un pase completo
>    de `intervenciones` queda sin fundamento.
> 3. **`/posiciones/historicos` se degrada igual que
>    `/comex/intervenciones/posicion`.** §7 solo documentaba el segundo. Son los
>    dos únicos endpoints que devuelven 5xx bajo uso sostenido, y son
>    exactamente los dos que nos hicieron ganar un 403.
>
> Todo lo demás —el mapa de endpoints, el esquema, el universo de posiciones,
> la divergencia base vs. efectiva— se confirmó en las corridas reales. Los
> números medidos y el procedimiento corregido están en
> [LIMITES_API.md](LIMITES_API.md).

Fecha de reconocimiento: **2026-09-10**
Fecha de proceso de datos declarada por VUCE (`/procesos/fecha`): **2026-09-10 00:00:00**
Fecha de actualización declarada por ARCA: **10/09/2026**

Todo lo que sigue está verificado empíricamente contra los servidores. Los números
de conteo, latencia y tamaño salen de corridas reales, no de estimaciones a ojo.

---

## 1. robots.txt y términos de uso

| Host | `robots.txt` | Resultado |
|---|---|---|
| `www.vuce.gob.ar` | No existe | Devuelve HTTP 200 con el shell del SPA (fallback de la SPA). No hay directivas. |
| `qa.ci.vuce.gob.ar` (API) | No existe | Página de error HTML con `<meta name="robots" content="noindex,nofollow">`. |
| `www.arca.gob.ar` | No existe | Página 404 genérica. |
| `serviciosweb.afip.gob.ar` | No existe | Página 404 genérica. |

**Ningún host publica `robots.txt`.** No hay `Disallow` que respetar porque no hay archivo.
La home de VUCE declara `<meta name="robots" content="index, follow">`.

No encontré un documento de términos de uso que prohíba el acceso automatizado. Señales
relevantes del lado del servidor:

- `Access-Control-Allow-Origin: *` en el host de ARCA.
- Sin Cloudflare, sin Akamai, sin desafío JS, sin CAPTCHA en ninguno de los dos sitios.
- El token de la API está hardcodeado en el bundle público (ver §2). No hay barrera de acceso.

**Recomendación:** el respeto acá es operativo, no legal. Mantener concurrencia ≤ 5,
User-Agent identificable con mail de contacto, y backoff. Es un servicio público de
consulta y el volumen del proyecto (§6) no es trivial: conviene correr fuera de horario
laboral argentino.

---

## 2. El endpoint real

La URL `https://www.vuce.gob.ar/posicion?posicion=...&operacion=exportacion` es una ruta
de una SPA Vue. No hay HTML server-side: la página se arma con ~30 llamadas XHR.

**No hace falta Selenium ni Playwright.** La API JSON es directamente accesible con `curl`.

### Host de la API

```
https://qa.ci.vuce.gob.ar
```

Sí, dice `qa`. No es un error de reconocimiento mío: el bundle de **producción**
(`https://www.vuce.gob.ar/index13224.js`) crea el cliente axios con ese `baseURL`
hardcodeado, y el navegador confirma que la web pública consume ese host. Hay un segundo
host, `https://qa.api.ci.vuce.gob.ar`, que sólo se usa para el portal de trámites
autenticado (`/portal/*`) y no nos interesa.

> **Riesgo a registrar:** que el sitio productivo apunte a un host llamado `qa` sugiere una
> configuración de build no intencional. Podrían corregirla y mover el tráfico a otro host
> en cualquier momento. El fetcher debe tomar el `baseURL` de config, no hardcodearlo, y el
> validador debe fallar ruidosamente si el host deja de responder.

### Autenticación

Requiere header `x-api-key` con un JWT. El token se obtiene sin credenciales de usuario:

```bash
curl -s -X POST https://qa.ci.vuce.gob.ar/auth/generate \
  -H "Content-Type: application/json" \
  -d '{"email":"vuce@vuce.gob.ar"}'
```

Devuelve `{"status":"OK","data":"<JWT>"}`. El mail `vuce@vuce.gob.ar` está hardcodeado en
el bundle público; no es una cuenta mía ni tuya. Payload del JWT:

```json
{"email":"vuce@vuce.gob.ar","iat":1789054388,"exp":1789140788}
```

**Vigencia: 24 horas exactas.** No hay cookie de sesión. No hay CSRF. Sin el header:
`HTTP 401 {"status":"ERROR","message":"El token ingresado no es valido o ha expirado"}`.

El fetcher tiene que renovar el token cuando falten menos de ~1h para `exp`, porque una
corrida completa dura más que eso (§6).

### cURL mínimo reproducible

```bash
TOK=$(curl -s -X POST https://qa.ci.vuce.gob.ar/auth/generate \
  -H "Content-Type: application/json" -d '{"email":"vuce@vuce.gob.ar"}' \
  | python -c "import sys,json;print(json.load(sys.stdin)['data'])")

curl -s "https://qa.ci.vuce.gob.ar/tributaciones/obtenerOperacion?posicion=1701.14.00.000K&operacion=E" \
  -H "x-api-key: $TOK" \
  -H "User-Agent: vuce-arancel-research/0.1 (+$VUCE_CONTACT_EMAIL)"
```

### Endpoints relevantes

Todos GET. `{p}` = posición con puntos (`1701.14.00.000K`), `{d}` = sin puntos
(`17011400000K`), `{op}` = `I` | `E`.

| Endpoint | Devuelve |
|---|---|
| `/posiciones/siguienteHijo` | 21 secciones (raíz del nomenclador) |
| `/posiciones/siguienteHijo/{nodo}` | Hijos del nodo. **En el último nivel devuelve las hojas SIM con el registro arancelario completo.** Clave para el crawl. |
| `/tributaciones/obtenerOperacion?posicion={p}&operacion={op}` | Alícuotas **efectivas** aplicadas, por concepto tributario |
| `/tributaciones/obtenerCluster?posicion={p}&operacion={op}&cluster={c}` | **Norma fundante** de ese concepto + resumen interpretativo |
| `/preferencias?operacion={op}&posicion={d}` | Preferencias arancelarias por país y acuerdo |
| `/comex/intervenciones/posicion?posicion={p}&operacion={op}` | Intervenciones, licencias y prohibiciones |
| `/cice/posicion/{p}` | Ficha de la posición con alícuotas **base** (ver §3, advertencia) |
| `/posiciones/historicos/{p}` | **Historial retrospectivo de cambios de alícuota con fecha** |
| `/cice/sufijos/{p}` | Sufijos de valor + unidad de medida |
| `/posiciones/ramos/{p}` | Ramo |
| `/posiciones/aranceles/codigoAfip/{p}` | Código AFIP (TRAM) |
| `/posiciones/cuotas/{p}` | Contingentes arancelarios |
| `/procesos/fecha` | Fecha del último proceso de datos de VUCE |
| `/secciones/notasLegales/{p}` | Notas legales de sección y capítulo |

Posición inexistente → `HTTP 400 {"status":"ERROR","message":"Position not found in Database"}`.

---

## 3. Esquema de la respuesta

### 3.1 Hoja del árbol (`/posiciones/siguienteHijo/{nodo}`) — 22 campos

| Campo | Tipo | Significado arancelario |
|---|---|---|
| `posicion` | str | SIM 11 dígitos + letra verificadora |
| `descripcion` | str | Descripción de la apertura SIM |
| `texto_partida` | str | Cadena descriptiva concatenada SIM→capítulo |
| `derechos_exportacion` | str num | Derecho de exportación (%) |
| `derecho_exportacion_adicional` | str num \| null | Derecho de exportación adicional (%). `12.00` en 11.159 posiciones, `null` en 21.803, `0.00` en 74. **Semántica a confirmar antes de usar** |
| `arancel_externo_comun` | str num | AEC (%) — valor **base** MERCOSUR |
| `derechos_importacion_extrazona` | str num | DIE (%) — valor **efectivo** aplicado |
| `derechos_importacion_intrazona` | str num | DII (%) — valor **efectivo** aplicado |
| `reintegros_extrazona` | str num | Reintegro extrazona (%) |
| `reintegros_intrazona` | str num | Reintegro intrazona (%) |
| `derechos_importacion_especifico_minimo` | str num \| null | DIEM |
| `unidad` | str | Código de unidad estadística (`01` = KILOGRAMO) |
| `la` | int | Licencia automática. 1 → 20.047 pos, 0 → 12.408, null → 581 |
| `bk` / `bit` | int | Bien de capital / Bien de informática y telecomunicaciones (SIM) |
| `bk_ncm` / `bit_ncm` | int | Ídem a nivel NCM |
| `dumping` | int | Tiene medida antidumping. 1 → 1.294 posiciones |
| `activo` | int | 1 en las 33.036 posiciones devueltas |
| `actualizado` | date | **Fecha de última modificación de esa posición.** Clave para `vigencias` |
| `pos_padre` | str | Nodo padre en el árbol |
| `secciones_id` | int \| null | Casi siempre null |
| `limite_de` | int | 0 en las 33.036 |

### 3.2 Tributación (`/tributaciones/obtenerOperacion`)

Una fila por concepto:

```json
{"posicion":"17","operacion":"I","subcluster":239,"valor":"21.00","descripcion":"IVA","cluster":13}
```

El campo `posicion` de cada fila **no es la posición consultada**: es el nivel del
nomenclador donde está definida esa alícuota. Distribución medida sobre 300 posiciones ×
2 operaciones (3.510 filas):

| Largo de `posicion` | Nivel | Filas | % |
|---|---|---|---|
| 2 | Capítulo | 1.160 | 33,0% |
| 4 | Partida | 5 | 0,1% |
| 8 | NCM 8 | 422 | 12,0% |
| 11–12 | SIM | 1.923 | 54,8% |

Esto es una variable en sí misma: dice a qué altura del nomenclador se legisló cada
alícuota. Vale la pena persistirla como `nivel_definicion`.

**Catálogo de conceptos (`cluster`) observado en 300 posiciones × 2 operaciones:**

| cluster | Sigla | Concepto | Op | Frecuencia |
|---|---|---|---|---|
| 3 | AEC | Arancel Externo Común | I | 300/300 |
| 5 | DII | Derecho de Importación Intrazona | I | 300/300 |
| 6 | DIE | Derecho de Importación Extrazona | I | 300/300 |
| 12 | IIBB | Percepción Ingresos Brutos | I | 297/300 |
| 13 | IVA | IVA | I | 298/300 |
| 14 | IVA AD | IVA adicional | I | 288/300 |
| 15 | Ganancias | Percepción Ganancias | I | 300/300 |
| 36 | TE | Tasa de Estadística | I | 300/300 |
| 11 | — | Impuestos Internos | I | 10/300 |
| 53 | — | Lista Nacional de excepciones al AEC | I | 9/300 |
| 58 | — | Lista Nacional de Excepciones al AEC – Dec. 460/23 | I | 1/300 |
| 60 | — | IVA – Exentos conforme opción | I | 1/300 |
| 61 | — | DIE – Consumo de Bienes Usados | I | 44/300 |
| 4 | DE | Derecho de Exportación | E | 300/300 |
| 16 | RI | Reintegro Intrazona | E | 300/300 |
| 43 | RE | Reintegro Extrazona | E | 300/300 |
| 57 | — | Derecho de Exportación – MiPyMES | E | 160/300 |
| 59 | — | Derechos de Exportación – Ad valorem a EEUU | E | 2/300 |

Los 5 conceptos de baja frecuencia (11, 53, 58, 60, 61) no están en tu lista de variables
mínimas y son económicamente relevantes. Sugiero modelar `snapshots` en formato largo por
`cluster` en lugar de una columna fija por tributo, y derivar las columnas anchas en
`vigencias`.

### 3.3 Norma fundante — **sí, la expone**

`/tributaciones/obtenerCluster?posicion={p}&operacion={op}&cluster={c}` devuelve:

```json
{"data":{"normativa":[
  {"texto":"Dec. 557/23","anio":2023,"numero":557,"abreviatura":"Dec.",
   "id_infoleg":392049,"titulo_resumido":"DISPOSICIONES",
   "texto_resumido":"APRUEBASE LA NOMENCLATURA COMUN DEL MERCOSUR..."}],
 "resumen":[{"titulo":"DII...","resumen":"<p>...</p>"}]}}
```

Da número, año, abreviatura (Ley/Dec./Res.) y **`id_infoleg`**, que permite linkear al
texto oficial. Es la respuesta a tu pregunta: la fundamentación legal de cada alícuota
está disponible, pero **requiere una llamada adicional por (posición, operación, cluster)**.
El costo de eso está calculado en §6 y es la decisión más cara del proyecto.

### 3.4 Historial retrospectivo — hallazgo importante

`/posiciones/historicos/{p}` devuelve la serie histórica de cambios ya construida por VUCE:

```json
[{"actualizado":"2021-02-05","cambio":"Punto de referencia inicial","derechos_exportacion":"4.50","arancel_externo_comun":"20.00", ...},
 {"actualizado":"2025-01-27","cambio":"Derecho De Exportación","observacion":"Modificación","derechos_exportacion":"0.00", ...},
 {"actualizado":"2025-03-07","cambio":"Derecho Importación Extrazona-Derecho Importación Intrazona","derechos_importacion_extrazona":"16.00", ...}]
```

**Esto permite sembrar `vigencias` con historia real desde 2021 en el primer snapshot**, en
vez de esperar a acumular semanas. Cubre sólo las variables del nomenclador (DE, AEC, DIE,
DII, reintegros, DIEM, unidad, descripción) — no cubre IVA, percepciones, TE ni preferencias.
Costo: 33.036 requests, ~1.200 bytes cada una. Lo recomiendo fuerte para la Fase 2.

### 3.5 Preferencias

Formato ya casi largo, agrupado por id de país. Por entrada: `pais` (id, descripción,
abreviatura ISO2, flags `mercosur`/`grupo_paises`), `acuerdo` (id, sigla tipo `AAP.CE/36`,
link a ALADI), `tipo_preferencia` (ej. `ALADI`), `pp` (% de preferencia), `obs`,
`nomenclatura` (año de la nomenclatura en que se negoció, ej. `1993`) y `posicion` (la
posición del acuerdo, que **puede diferir** de la consultada porque está expresada en una
nomenclatura vieja). Ese campo `nomenclatura` hay que conservarlo: sin él las preferencias
no son comparables entre sí.

### 3.6 Intervenciones, licencias y prohibiciones

`/comex/intervenciones/posicion` devuelve una fila por intervención con el objeto `regimen`
embebido (incluye `resumen` en texto largo y el `organismo_detalle` completo). Campos
discriminantes: `tipo_intervencion` (1 = obligatoria, 2 = optativa), `activa`,
`tipo_destinacion`, `estado_mercaderia`, `pais_origen`, `pais_destino`, `documento_ingreso`.

Sobre 60 posiciones × 2 operaciones aparecieron **81 regímenes distintos**. Las prohibiciones
viven acá, como regímenes (`683 Prohibición - Importación de mercaderías`,
`681 Prohibición - Importacion de Agentes plaguicidas`), no como campo aparte.

Sobre licencias: la **LA** sale del flag `la` del árbol. **No encontré un régimen
explícito de Licencia No Automática en la muestra de 60 posiciones.** Puede ser efecto del
tamaño de muestra o de la desregulación de 2024-2025. Antes de comprometer la columna
`licencia (LA/LNA)` del data dictionary habría que barrer el catálogo completo de regímenes.

---

## 4. Universo de posiciones SIM

### ARCA — sí, hay descarga masiva, y es la fuente correcta para el universo

No está linkeada como tal en la página; la encontré en el HTML:

```
https://serviciosweb.afip.gob.ar/aduana/arancelintegrado/archivos/arancel.zip
```

**Un solo request, 982 KB**, sin autenticación, se regenera diariamente (a las 02:00).
Contiene tres archivos delimitados por `@`, fechados `DDMMAAAA`:

| Archivo | Líneas | Contenido |
|---|---|---|
| `nomenclador_10092026.txt` | 47.503 | Nomenclador completo (nodos + hojas SIM) |
| `capitulo_10092026.txt` | 97 | Notas de capítulo y sección |
| `sufijos_10092026.txt` | 49.224 | Sufijos de valor por apertura |

Layout del nomenclador (confirmado contra el PDF de diseño oficial de DIPHSI):
`ID(=2) @ P.A.(C16) @ DE @ Reint.extrazona @ DI extrazona @ Reint.intrazona @ DI intrazona
@ DI específico mínimo @ unidad estadística(C2) @ unidad derecho específico(C2) @ descripción`.
Las alícuotas son numéricas de 6 con formato `EEE.DD`.

### Conteos exactos

| | Conteo |
|---|---|
| Líneas totales del nomenclador ARCA | 47.503 |
| **Posiciones SIM (11 dígitos + letra) en ARCA** | **33.241** |
| **Posiciones SIM activas en VUCE** | **33.036** |
| NCM 8 dígitos distintos | **10.504** |
| Registros de sufijos de valor | 49.224 |

El conteo de VUCE sale de un crawl completo del árbol que corrí de punta a punta:
**14.357 requests, 0 errores, 641 segundos a concurrencia 5** (~22 req/s).

### Diferencia entre los dos universos

`VUCE ⊂ ARCA`, exactamente. Las 33.036 posiciones de VUCE están todas en ARCA.
Las 205 que sobran en ARCA son **todas** del pseudo-capítulo `00` (`0000.01.01.000V`
"RACIONES PARA DESAYUNO", `0001.00.00.000U`, etc.): códigos de rancho, provisiones de a
bordo y consumo, que no son mercadería NCM. No son un problema de cobertura: son un
capítulo que VUCE deliberadamente no publica.

**Conclusión: construí el universo desde el zip de ARCA (1 request/día) y filtrá el
capítulo `00`. No crawlees VUCE para enumerar.** El crawl del árbol sigue siendo útil, pero
por los datos que trae, no por la enumeración (§6).

---

## 5. Cobertura comparada: ARCA vs VUCE

### 5.1 ARCA no alcanza. Y el motivo no es el que parece.

Comparé las 33.036 posiciones comunes campo a campo. No coinciden:

| Variable | Posiciones donde ARCA ≠ VUCE | % |
|---|---|---|
| Derecho de importación extrazona | **599** | 1,81% |
| Derecho de importación específico mínimo | 443 | 1,34% |
| Derecho de importación intrazona | 6 | 0,02% |
| Derecho de exportación | 0 | 0% |
| Reintegros extrazona / intrazona | 0 | 0% |

Investigué las discrepancias una por una y el patrón es sistemático, no ruido:

| Posición | ARCA | `/cice/posicion` | Árbol VUCE | `/tributaciones` |
|---|---|---|---|---|
| `8403.90.00.000D` (DIE) | 12,60 | 12,60 | **2,00** | **DIE = 2** |
| `1701.14.00.000K` (DII) | 16,00 | 16,00 | **20,00** | **DII = 20** |

**ARCA y `/cice/posicion` publican la alícuota base del AEC. El árbol y `/tributaciones`
publican la alícuota efectivamente aplicada** cuando una norma nacional la modifica
(listas de excepción al AEC, régimen azucarero, etc.).

Para econometría de comercio esto es exactamente la variable que importa: la tasa que
efectivamente enfrenta el importador. **Usar ARCA como fuente de alícuotas te daría el
valor equivocado en ~600 posiciones sin ningún aviso.** Y `/cice/posicion` tiene el mismo
problema, así que tampoco sirve como fuente de alícuotas — sólo como fuente de descripción.

Nota derivada: en las 33.036 posiciones, `arancel_externo_comun` es **idéntico** a
`derechos_importacion_extrazona` en el payload del árbol (0 discrepancias). O sea que el
campo `aec` del árbol trae el efectivo, no el base. El base sólo lo tenés en ARCA. Si querés
las dos series —AEC teórico y arancel aplicado— necesitás las dos fuentes.

### 5.2 Qué tiene cada fuente

| Variable | ARCA | VUCE |
|---|---|---|
| posicion_sim, ncm8, letra verificadora | ✅ | ✅ |
| descripción, unidad de medida | ✅ | ✅ |
| sufijos de valor | ✅ (49.224) | ✅ |
| derecho_exportacion | ✅ | ✅ |
| reintegros extra/intrazona | ✅ | ✅ |
| DI extrazona / intrazona | ⚠️ **base** | ✅ **efectivo** |
| DIEM | ⚠️ | ✅ |
| AEC como serie separada del aplicado | ✅ | ❌ |
| derecho_exportacion_adicional | ❌ | ✅ |
| tasa_estadistica | ❌ | ✅ |
| iva, iva_adicional | ❌ | ✅ |
| percepcion_ganancias, percepcion_iibb | ❌ | ✅ |
| impuestos internos | ❌ | ✅ |
| licencia automática (`la`) | ❌ | ✅ |
| intervenciones previas | ❌ | ✅ |
| prohibiciones | ❌ | ✅ |
| preferencias por país/acuerdo | ❌ | ✅ |
| **norma fundante + id_infoleg** | ❌ | ✅ |
| flags BK / BIT / dumping | ❌ | ✅ |
| capítulo, sección | ✅ | ✅ |
| ramo, código AFIP (TRAM) | ❌ | ✅ |
| cuotas / contingentes | ❌ | ✅ |
| **historial retrospectivo de cambios** | ❌ | ✅ |

**Respuesta a tu pregunta: no, ARCA no cubre todo. Hay que scrapear VUCE.** ARCA cubre
~7 de las ~25 variables que pediste, y en 2 de ellas con el valor equivocado para tu uso.

**Arquitectura sugerida:** ARCA para el universo y para la serie AEC base (1 request/día);
VUCE para todo lo demás.

### 5.3 ¿Se puede agregar a NCM 8 para ahorrar requests? No.

Testé si el payload es uniforme entre las posiciones SIM de un mismo NCM8, comparando sólo
los valores económicos (ignorando el eco de la posición consultada). 150 grupos NCM8 con
≥2 SIM, 3 SIM por grupo:

| Endpoint | Uniforme dentro del NCM8 |
|---|---|
| **preferencias (E)** | **150/150 (100%)** |
| **preferencias (I)** | **150/150 (100%)** |
| tributaciones (I) | 136/150 (90,7%) |
| tributaciones (E) | 132/150 (88,0%) |
| intervenciones (E) | 122/150 (81,3%) |
| intervenciones (I) | 106/150 (70,7%) |

Dos conclusiones operativas:

1. **Tu decisión de granularidad SIM está empíricamente justificada.** Entre el 9% y el 29%
   de los NCM8 con múltiples SIM tienen tratamiento tributario o de intervenciones distinto
   entre sus posiciones. Agregar a NCM8 destruiría variación real. Ejemplos concretos:
   `8535.90.90.*`, `9018.90.91.*`, `4412.31.00.*`, `0813.30.00.*`.
2. **Preferencias sí se puede pedir a nivel NCM8** (100% uniforme en la muestra). Eso baja
   ese componente de 66.072 a 21.008 requests y ahorra ~700 MB por snapshot. Igual conviene
   guardar el resultado replicado a nivel SIM en el warehouse, y dejar un chequeo aleatorio
   en el validador por si la uniformidad se rompe.

---

## 6. Estimación de requests y tiempo por snapshot

### Rendimiento medido (concurrencia 5)

| Workload | Requests | Tiempo | Tasa | Payload medio |
|---|---|---|---|---|
| Crawl del árbol | 14.357 | 641 s | 22,4 req/s | ~2 KB |
| Mixto (trib+pref+interv+cice+hist) | 1.800 | 167 s | 10,8 req/s | — |
| Mixto (trib+interv) | 1.800 | 226 s | 8,0 req/s | — |

Latencia individual: **150–220 ms**. Tamaños de respuesta medidos sobre 300 posiciones:

| Endpoint | Media | Máximo |
|---|---|---|
| tributaciones (I) | 1.017 B | 1.608 B |
| tributaciones (E) | 495 B | 714 B |
| `/cice/posicion` | 1.787 B | 3.550 B |
| historicos | 1.224 B | 3.453 B |
| **preferencias** | **16.742 B** | 193.678 B |
| **intervenciones** | **20.378 B** | 79.109 B |

### Presupuesto de un snapshot semanal

| Componente | Requests | Tiempo est. | Raw sin comprimir |
|---|---|---|---|
| ARCA `arancel.zip` | 1 | 2 s | 1 MB |
| Crawl del árbol VUCE | 14.357 | 11 min | ~29 MB |
| tributaciones (I + E) × 33.036 | 66.072 | ~55 min | ~50 MB |
| preferencias (I + E) × 10.504 NCM8 | 21.008 | ~44 min | ~351 MB |
| intervenciones (I + E) × 33.036 | 66.072 | ~2 h 18 min | ~1.348 MB |
| **Total** | **167.510** | **≈ 4 h 10 min** | **≈ 1,78 GB** |

Comprimido con gzip: **~150–200 MB por snapshot**. A 52 snapshots/año: **8–10 GB/año**.

### Dos cosas que hay que decidir antes de codificar

**(a) `intervenciones` es el 76% del volumen y el 55% del tiempo.** El payload repite el
objeto `regimen` completo —con su texto `resumen` y el organismo— en cada fila y en cada
posición. Sólo hay 81 regímenes distintos en 60 posiciones; el catálogo completo debe ser de
unos pocos cientos. Opciones:

- Bajarlo a frecuencia mensual. El snapshot semanal cae a **~1 h 50 min y ~430 MB**.
- Guardar el crudo comprimido pero fuera del repo git (release artifact / almacenamiento
  externo), y en git sólo el parquet normalizado.
- Ambas.

Tu restricción de append-only y crudo-siempre es correcta, pero 10 GB/año en un repo de
GitHub no es viable. Necesito que elijas dónde vive `data/raw/`.

**(b) La norma fundante cuesta más que todo el resto junto.** Requiere una llamada
`obtenerCluster` por cada (posición, operación, cluster). Deduplicando por el nivel donde
está definida la alícuota (§3.2): las de capítulo colapsan a ~800 combinaciones únicas, las
de NCM8 a ~15.000, pero las de nivel SIM —el 55% de las filas— no deduplican:
**≈ 225.000 requests adicionales, ~7 h**.

Mi recomendación: **backfill completo una sola vez** en el snapshot inicial, y después
pedir `obtenerCluster` **sólo para las tuplas cuyo `valor` cambió** respecto del snapshot
anterior. En régimen normal eso son cientos de requests por semana, no cientos de miles.

### Snapshot inicial (una vez)

| Componente | Requests | Tiempo |
|---|---|---|
| Snapshot regular | 167.510 | ~4 h 10 min |
| `/posiciones/historicos/` × 33.036 (siembra de `vigencias` desde 2021) | 33.036 | ~28 min |
| Backfill de norma fundante | ~225.000 | ~7 h |
| **Total inicial** | **≈ 425.500** | **≈ 11 h 40 min** |

---

## 7. ¿Responde desde IPs de datacenter?

Probé ambos hosts desde infraestructura de datacenter (fuera de tu conexión residencial):

| Host | Resultado |
|---|---|
| `serviciosweb.afip.gob.ar` (`arancel.zip`) | ✅ **Descarga completa, 959,7 KB.** Sin bloqueo. |
| `qa.ci.vuce.gob.ar` (API) | ✅ Responde. Devolvió `HTTP 401` **de aplicación** (falta el header `x-api-key`), no una página de WAF ni un desafío. |

**No hay evidencia de bloqueo por IP de datacenter.** El 401 es la respuesta normal del
backend cuando falta el token: el host acepta la conexión, hace TLS y ejecuta el middleware
de auth. No hay Cloudflare, ni Akamai, ni challenge JS, ni fingerprinting de TLS.

Honestamente: la prueba desde datacenter no incluyó el `POST /auth/generate` porque la
herramienta que usé no hace POST. **Es un indicio fuerte pero no una prueba concluyente.**
Antes de comprometer el pipeline a GitHub Actions, un job smoke de 30 segundos que pida el
token y una posición lo resuelve definitivamente. Lo dejo como primer paso de la Fase 2.

### Advertencia sobre GitHub Actions independiente de la IP

**Los runners hosted tienen un límite duro de 6 horas por job.** Un snapshot de ~4 h 10 min
entra, pero con poco margen: si la API se degrada (ver abajo) el job se corta a la mitad.
Y el snapshot inicial de ~11 h 40 min **no entra de ninguna manera**.

Recomendación: shardear por capítulo con `strategy.matrix` (p. ej. 8 shards de ~12 capítulos,
~35 min cada uno), y consolidar en un job final. Eso además hace el pipeline naturalmente
reanudable, que es lo que ya pediste, y elimina el problema del token de 24 h.

### Estabilidad observada

Durante el reconocimiento hice **~20.000 requests** contra la API. Resultado:

- Crawl del árbol: 14.357 requests, `{200: 14357}`. **Cero errores, cero 429.**
- **No observé rate limiting en ningún momento.** Ni un solo HTTP 429.
- **Pero `/comex/intervenciones/posicion` devolvió HTTP 500 de forma intermitente** después
  de un rato de uso sostenido, para *todas* las posiciones, y **se recuperó solo a los ~75
  segundos** sin que yo cambiara nada. No es rate limiting con 429: es el backend de
  intervenciones degradándose bajo carga.

Consecuencia de diseño: el fetcher tiene que tratar el 500 como reintentable con backoff
exponencial —cosa que ya está en tus restricciones— y el `fetch_log` tiene que distinguir
"falló definitivamente" de "falló y se recuperó", para que el validador no reporte cobertura
incompleta por un 500 transitorio. Dado que este endpoint es además el más caro (§6a),
refuerza el argumento de bajarlo a frecuencia mensual.

---

## Resumen ejecutivo

1. **No hace falta navegador.** API JSON limpia en `https://qa.ci.vuce.gob.ar`, token
   público de 24 h vía `POST /auth/generate` con un mail hardcodeado en el bundle.
2. **No hay `robots.txt` en ningún host** ni términos que prohíban el acceso automatizado.
3. **Universo: 33.036 posiciones SIM activas** (VUCE), subconjunto exacto de las 33.241 de
   ARCA. Construilo desde `arancel.zip` de ARCA: 1 request contra 14.357.
4. **ARCA no alcanza**: le faltan ~18 de tus ~25 variables y publica la alícuota **base**
   donde vos necesitás la **efectiva** (difieren en 599 posiciones de importación).
5. **La granularidad SIM está justificada con datos**: 9–29% de los NCM8 multi-SIM tienen
   tratamiento heterogéneo entre sus posiciones.
6. **La norma fundante existe** con `id_infoleg`, pero cuesta ~225.000 requests hacerla
   completa. Backfill una vez + deltas.
7. **Hay historia retrospectiva desde 2021** en `/posiciones/historicos/`: podés sembrar
   `vigencias` en el primer snapshot en vez de esperar meses.
8. **~167.500 requests y ~4 h 10 min por snapshot semanal, ~1,78 GB crudo.** El 76% del
   volumen es `intervenciones`.
9. **Sin bloqueo aparente por IP de datacenter**, pero falta el smoke test de POST y el
   límite de 6 h de Actions obliga a shardear.

## Lo que necesito que decidas antes de la Fase 2

1. **¿Dónde vive `data/raw/`?** 8–10 GB/año no entran en un repo git. ¿Release artifacts,
   almacenamiento externo, o bajamos `intervenciones` a mensual?
2. **¿Norma fundante completa o sólo sobre cambios?** Backfill de ~7 h una vez, o sólo
   para las alícuotas que cambian.
3. **¿Siembro `vigencias` con `/posiciones/historicos/` (2021→hoy)?** +33.036 requests
   una vez. Mi recomendación es que sí.
4. **¿Traigo la serie AEC base de ARCA además de la efectiva de VUCE?** Son dos variables
   distintas y ahora mismo sólo la efectiva está en tu lista.
5. **Confirmame `derecho_exportacion_adicional`**: 12,00 en 11.159 posiciones. No sé qué
   norma es y no quiero documentarlo mal en el DATA_DICTIONARY.

Una nota fuera de tu checklist: el brief dice Python 3.11 sobre Windows, pero esta máquina
es macOS. Voy a escribir el código portable (sin dependencias de plataforma, `pathlib`,
sin rutas con backslash) y a probarlo acá. Decime si el target real de ejecución es tu
Windows local, GitHub Actions, o los dos.
