# API — Asistente de Reclamos EMAPA

**Versión 1.0** — primera versión estable de esta documentación.

Guía para el equipo frontend: qué hace cada endpoint, en qué orden llamarlos y
qué esperar de cada uno. Para el detalle exhaustivo de tipos (todos los campos,
sus tipos exactos y validaciones) usa siempre el Swagger autogenerado en
`/docs` — este documento explica el *flujo* y el *porqué*, cosas que Swagger
no muestra.

- **Base URL (desarrollo):** `http://localhost:8000`
- **Swagger UI:** `http://localhost:8000/docs`

---

## 1. Introducción

El backend expone dos procesos de negocio independientes:

1. **Atención de Reclamos** — flujo orquestado de varios pasos: buscar el
   reclamo, investigar los medios probatorios, generar objetivos, concluir el
   informe, proponer una conciliación y emitir la resolución.
2. **Gestión de Normativa** — carga y consulta de los reglamentos (SUNASS u
   otros) que sustentan legalmente las conclusiones del paso anterior.

Todos los endpoints devuelven JSON (salvo los de streaming, que devuelven
NDJSON — ver [sección 6](#6-endpoints-con-streaming-ndjson)).

---

## 2. Autenticación y sesión

Tres piezas de contexto controlan cada petición. Ninguna es un login del
usuario final: son configuración por-petición.

| Header / parámetro | Para qué sirve | Obligatorio |
|---|---|---|
| `Authorization: Bearer <token-emapa>` | Token del sistema EMAPA con el que el backend consulta reclamos, tarjetas de lectura, etc. | **Sí**, en todos los endpoints de `/reclamos`, `/investigacion`, `/conciliacion`, `/resolucion`, `/normativa` y `/modelos`. Debe ser un JWT vigente que SYSCO acepte (se verifica con `seleccionar-sistema` y se cachea 15 min); si no, `401`. Sin sesión no se expone nada de la memoria de reclamos. Se desactiva con `EMAPA_VERIFICAR_SESION=false` (solo desarrollo). |
| `X-LLM-Provider` | Proveedor de inferencia a usar (`local`, `openrouter`, `openai`, `gemini`). Ver `GET /modelos/proveedores`. | No — si no llega, se infiere del id del modelo. |
| `X-LLM-Api-Key` | API key del proveedor externo elegido. El backend nunca expone sus propias keys; el frontend manda la del usuario. | No — hay un fallback de key en el servidor para desarrollo. |
| `sesion_id` (query param en `GET /reclamos/reclamo/...`) | Identificador de la pestaña/sesión del frontend que abre el reclamo (ver [sección 3](#3-ciclo-de-vida-del-informe-en-memoria)). | No, pero sin él no hay protección contra doble atención simultánea. |

El token de EMAPA se guarda en el backend asociado al `codreclamo` cuando se
llama a `GET /reclamos/reclamo/...`. Todos los pasos posteriores del flujo
(investigación, conciliación, resolución) pueden omitir el header
`Authorization` y el backend recupera el token guardado — pero solo si el
informe de ese reclamo sigue en memoria (ver sección siguiente).

---

## 3. Ciclo de vida del informe en memoria

El backend mantiene el estado de cada atención (`InformeAtencion`) **en
memoria del proceso**, indexado por `codreclamo` — no hay base de datos
todavía. Entender su ciclo de vida es clave para no perder trabajo:

```
crear ──► editar/analizar ──► (recargar página) ──► cerrar
 │              │                     │                │
 GET             POST/PATCH            GET              DELETE
 /reclamos/      /investigacion/...    /reclamos/{cod}   /reclamos/{cod}
 reclamo/...     /conciliacion/...     /informe          
                 /resolucion
```

1. **Crear** — `GET /reclamos/reclamo/{codsede}/{codsuc}/{codreclamo}/{codcliente}`
   crea el informe vacío (o lo reutiliza si ya existía) y guarda el token EMAPA.
2. **Editar/analizar** — cada paso del flujo (investigar un medio, generar
   objetivos, concluir, proponer conciliación, resolver) va llenando el mismo
   informe en memoria. Los endpoints `PATCH` permiten editar a mano el
   resumen de un medio, la conclusión, la propuesta o la resolución, sin
   invocar al LLM ni borrar lo demás (ver [4.2](#42-investigacion--prefix-investigacion),
   [4.3](#43-conciliacion--prefix-conciliacion), [4.4](#44-resolucion--prefix-resolucion)).
3. **Recargar la página** — `GET /reclamos/{codreclamo}/informe` es una
   lectura pura (sin efectos secundarios) que devuelve todo el estado
   estructurado guardado hasta el momento. El frontend la usa para reconstruir
   la cola de reclamos en atención tras un refresh del navegador.
4. **Cerrar** — `DELETE /reclamos/{codreclamo}` libera el informe y el token
   de la memoria. Se llama al terminar el flujo completo (tras guardar la
   resolución), para no acumular informes de reclamos ya resueltos
   indefinidamente.

**Protección contra doble atención simultánea:** si dos pestañas/ventanas
intentan atender el mismo `codreclamo` a la vez, la segunda búsqueda
(`GET /reclamos/reclamo/...`) responde `409` — a menos que mande el mismo
`sesion_id` que registró la primera (en cuyo caso se interpreta como la misma
pestaña recargando, y se refresca la metadata sin perder el avance ya hecho).
El frontend genera un `sesion_id` propio por cada pestaña de su cola de
reclamos y lo manda como query param.

**Límite importante:** todo esto vive en memoria del proceso. Si el servidor
se reinicia, se pierde el estado de todas las atenciones en curso — no hay
persistencia a disco todavía. Esto es aceptable en el despliegue actual
porque el backend no se redespliega con frecuencia, pero es una limitación a
tener presente.

---

## 4. Referencia de endpoints

### 4.1 `reclamos` — prefix `/reclamos`

| Método | Ruta | Descripción |
|---|---|---|
| GET | `/reclamos/reclamo/{codsede}/{codsuc}/{codreclamo}/{codcliente}?sesion_id=` | Busca el reclamo en EMAPA, guarda el token y crea (o reutiliza) el informe en el store. **Punto de entrada del flujo.** `409` si otra sesión ya lo está atendiendo. |
| POST | `/reclamos/iniciar-investigacion` | Crea o recupera el informe a partir del detalle del reclamo **ya obtenido por SYSCO**, sin volver a consultar el detalle. Si `datos.data.datos_atencion.considerando` contiene un informe, rehidrata conclusión/veredicto, recupera `propuestaeps` y `datos_resolucion.resuelve`, y vuelve a consultar en paralelo los medios aplicables para reconstruir `datos` y `problemas`. En el formato propio conserva los resúmenes del documento; en texto manual los deja vacíos. Si el considerando está vacío o `PENDIENTE`, exige inspección interna y externa antes de permitir la investigación. |
| POST | `/reclamos/clasificar-rapido` | Clasificación por reglas (sin LLM), pensada para reclamos web. Si ya viene `des_cod_reclamo`, lo respeta. |
| POST | `/reclamos/informe-atencion` | **Orquesta el flujo completo en una sola llamada** (automatización, sin usuario mirando): busca el reclamo, genera objetivos, analiza los 6 medios, fundamenta y concluye. Los medios sin datos se omiten. Tag `automatizacion`. |
| GET | `/reclamos/en-memoria` | Lista los reclamos con informe vivo en memoria (`codreclamo`, `codcliente`, `sesion_id`). Fuente compartida para reconstruir la cola del frontend entre navegadores. Lectura pura. |
| GET | `/reclamos/{codreclamo}/atencion?codcliente=&sesion_id=&creado_por=` | **Abre un reclamo en una sola petición** (lo usa el frontend al abrirlo). Si el backend ya tiene su atención la devuelve (`estado: "existente"`, sin consultar SYSCO); si no, busca el reclamo en SYSCO y crea su informe (`estado: "creado"`, no investiga). Misma respuesta que `/informe` más `estado`, `datos` (detalle de SYSCO si se creó) y `evidencias`. `404` si no existe en SYSCO o falta `codcliente`; `409` si otra sesión lo creó a la vez. |
| GET | `/reclamos/{codreclamo}/informe` | Lectura pura de todo el informe en memoria (metadata, resúmenes por medio, objetivos, conclusión, propuesta, resolución, texto renderizado). Para rehidratar el frontend tras un refresh. `404` si no hay nada en memoria. |
| GET | `/reclamos/{codreclamo}/sustentacion` | Ensambla el Informe de Sustentación del Régimen de Facturación (tarjeta de lecturas + record de facturación + datos del reclamo) como estructura tabular que el frontend convierte en `.docx`. Lectura pura. `404` si no hay informe en curso. |
| DELETE | `/reclamos/{codreclamo}` | Cierra la atención: libera el informe y el token de la memoria. |

<details>
<summary>Ejemplo — <code>GET /reclamos/reclamo/...</code></summary>

Respuesta (200):
```json
{
  "codreclamo": "000456",
  "datos": { "...": "respuesta cruda de EMAPA" },
  "informe": {
    "numero": "...",
    "fecha": "2026-07-22",
    "asunto": "...",
    "reclamo": "000456",
    "suministro": "000123",
    "destinatario": null,
    "datos_reclamo": {
      "codcliente": "000123",
      "reclamante": "...",
      "tipo_reclamo": "...",
      "clasificacion_reclamo": "...",
      "motivo_reclamo": "...",
      "meses_reclamados": "...",
      "fecha_recepcion": "...",
      "estado_reclamo": "..."
    }
  },
  "error": null,
  "tiempo": 0.42
}
```
Si el reclamo no existe, `datos` es `null` y `error` trae el mensaje (la
respuesta sigue siendo 200 — el frontend debe chequear `error`, no el status
code, para este endpoint en particular). Si el reclamo ya lo está atendiendo
otra sesión, la respuesta es `409` con `{"detail": "El reclamo ... ya se está
atendiendo en otra ventana."}`.
</details>

<details>
<summary>Ejemplo — <code>GET /reclamos/{codreclamo}/informe</code></summary>

Respuesta (200):
```json
{
  "codreclamo": "000456",
  "informe": { "numero": "...", "fecha": "...", "asunto": "...", "reclamo": "...", "suministro": "...", "destinatario": "...", "datos_reclamo": { "...": "..." } },
  "objetivos": [{ "id": 1, "descripcion": "...", "medio": "tarjeta_lectura", "determinante": true }],
  "resumenes": [{ "medio_id": "tarjeta_lectura", "medio_nombre": "Tarjeta de Lecturas", "resumen": "...", "datos": {}, "problemas": [] }],
  "ventana_meses": [[2025, 1], [2025, 2]],
  "veredicto": "FUNDADO",
  "conclusion": "texto de la conclusión...",
  "problemas": [{ "medio_id": "...", "tipo": "...", "detalle": "...", "accion": "...", "responsable": "...", "base_legal": "..." }],
  "propuesta_conciliacion": "texto de la propuesta...",
  "resolucion": "texto de la resolución...",
  "informe_texto": "INFORME N.º ... (texto completo renderizado)"
}
```
Cualquier campo puede venir vacío/`null` si esa parte del flujo aún no se
ejecutó — el frontend usa esto para reconstruir cada sección de a poco.
</details>

---

### 4.2 `investigacion` — prefix `/investigacion`

Medios probatorios analizables: `inspeccion-externa`, `inspeccion-interna`,
`tarjeta-lectura`, `corte-reapertura`, `record-facturacion`, `saldo-detalle`.

| Método | Ruta | Tag | Descripción |
|---|---|---|---|
| POST | `/investigacion/objetivos` | — | Genera los objetivos de investigación a partir del motivo guardado. |
| POST | `/investigacion/{medio}/stream` | `interactivo` | Analiza un medio con progreso en vivo (NDJSON). |
| POST | `/investigacion/{medio}` | `automatizacion` | Analiza un medio, espera el resultado completo. |
| PATCH | `/investigacion/{medio}/resumen` | — | Edita a mano el resumen de un medio ya analizado (sin LLM). No borra fundamentación/conclusión/propuesta/resolución ya generadas. |
| POST | `/investigacion/fundamentar-normativa/stream` | `interactivo` | Selecciona 1-3 hallazgos determinantes y redacta el párrafo de fundamentación normativa, con eventos en vivo. |
| POST | `/investigacion/fundamentar-normativa` | `automatizacion` | Igual, pero espera el resultado completo. |
| PATCH | `/investigacion/fundamentar-normativa` | — | Edita a mano el párrafo de fundamentación normativa (sin re-seleccionar problemas ni LLM). |
| POST | `/investigacion/conclusion/stream` | `interactivo` | Evalúa objetivos vs. hallazgos y fija el veredicto, con eventos en vivo por cada problema. |
| POST | `/investigacion/conclusion` | `automatizacion` | Igual, pero espera el resultado completo. |
| PATCH | `/investigacion/conclusion` | — | Edita a mano el párrafo de conclusión (sin LLM, sin tocar el veredicto). |

**Orden importa:** `corte-reapertura`, `record-facturacion` y
`saldo-detalle` requieren que `tarjeta-lectura` se haya analizado antes (fija
la ventana de meses que los demás reutilizan).

**Edición manual vs. regenerar:** los endpoints `PATCH` no invocan al LLM ni
invalidan nada aguas abajo — el usuario decide si corrige el texto a mano o
vuelve a llamar al `POST` correspondiente para regenerarlo con IA usando los
datos ya actualizados.

<details>
<summary>Ejemplo — <code>POST /investigacion/tarjeta-lectura</code></summary>

Request:
```json
{
  "codsuc": "001",
  "codcliente": "000123",
  "codreclamo": "000456",
  "clasificacion": "CONSUMO ELEVADO",
  "meses": 12,
  "modelo": "qwen3:8b"
}
```
Response (200):
```json
{
  "medio_id": "tarjeta_lectura",
  "medio_nombre": "Tarjeta de Lecturas",
  "resumen": "texto en lenguaje natural del análisis...",
  "datos": { "...": "datos crudos de EMAPA" },
  "problemas": [
    { "tipo": "...", "detalle": "...", "articulos": [], "accion": null, "responsable": null, "base_legal": null }
  ],
  "tiempo": 3.1
}
```
</details>

<details>
<summary>Ejemplo — <code>PATCH /investigacion/tarjeta-lectura/resumen</code></summary>

Request:
```json
{ "codreclamo": "000456", "resumen": "texto corregido a mano..." }
```
Response (200):
```json
{
  "codreclamo": "000456",
  "medio_id": "tarjeta_lectura",
  "resumen": "texto corregido a mano...",
  "informe_texto": "INFORME N.º ... (texto completo re-renderizado con el resumen ya actualizado)"
}
```
`404` si ese medio todavía no se analizó (no hay bloque que editar).
</details>

<details>
<summary>Ejemplo — <code>POST /investigacion/conclusion</code> y <code>PATCH /investigacion/conclusion</code></summary>

`POST` (genera con IA):
```json
{ "codreclamo": "000456", "clasificacion": "CONSUMO ELEVADO", "modelo": "qwen3:8b" }
```
`PATCH` (edición manual):
```json
{ "codreclamo": "000456", "conclusion": "texto de conclusión corregido a mano..." }
```
Errores:
- `404` — no hay informe en curso para ese `codreclamo` (no se buscó el reclamo).
- El campo `problemas[].base_legal` viene fundamentado solo para medios
  **determinantes** (los que definen el veredicto); el resto se incluye sin
  fundamentar para no perder tiempo en artículos irrelevantes.
</details>

---

### 4.3 `conciliacion` — prefix `/conciliacion`

| Método | Ruta | Descripción |
|---|---|---|
| POST | `/conciliacion/propuesta` | Genera la propuesta de conciliación a partir de la conclusión ya guardada en el informe. Requiere `conclusion` + `veredicto` (`409` si no). |
| PATCH | `/conciliacion/propuesta` | Edita a mano el texto de la propuesta (sin LLM). |

---

### 4.4 `resolucion` — prefix `/resolucion`

| Método | Ruta | Descripción |
|---|---|---|
| POST | `/resolucion` | Genera la resolución final (considerandos redactados por el LLM; el veredicto FUNDADO/INFUNDADO ya viene fijado por la conclusión, no lo decide el LLM). Requiere `conclusion` + `veredicto` (`409` si no). |
| PATCH | `/resolucion` | Edita a mano el texto de la resolución (sin LLM). |

Request de `POST /resolucion`:
```json
{
  "codreclamo": "000456",
  "propuesta_conciliacion": "texto de la propuesta de la empresa",
  "propuesta_reclamante": "postura del cliente (opcional)",
  "observaciones": "opcional",
  "modelo": "qwen3:8b"
}
```
Request de `PATCH /resolucion`:
```json
{ "codreclamo": "000456", "resolucion": "texto corregido a mano..." }
```

---

### 4.5 `modelos` — prefix `/modelos`

| Método | Ruta | Descripción |
|---|---|---|
| GET | `/modelos/proveedores` | Catálogo de proveedores de inferencia (externos primero, local al final con `disponible`/`motivo` según hardware). Úsalo para poblar el selector de proveedor. |
| GET | `/modelos` | Modelos disponibles (locales Ollama + externos OpenRouter), cada uno con `tipo`. |
| GET | `/modelos/cargados` | Modelos actualmente en memoria (para pintar el botón encendido/apagado). |
| GET | `/modelos/local/estado` | Estado del servidor Ollama local (online, modelos descargados, aptitud de hardware). |
| POST | `/modelos/cargar` | Precarga un modelo en memoria (botón "encender"). |
| POST | `/modelos/descargar` | Libera un modelo de memoria (botón "apagar"). |

---

### 4.5.1 `evidencias` — prefix `/reclamos`

Pruebas que respaldan el veredicto, para el panel «Evidencias» del frontend y los Word de anexo y hoja para el usuario.

| Método | Ruta | Descripción |
|---|---|---|
| GET | `/reclamos/{codreclamo}/evidencias` | Lectura pura de lo ya analizado en memoria (como `/sustentacion`): serie mensual (tarjeta de lecturas + record de facturación) con el mes reclamado marcado, indicadores (promedio de los 6 meses previos, veces el promedio, rango), resultados de las inspecciones, línea de tiempo y verificaciones determinantes. No llama a EMAPA ni al LLM. 404 sin informe en curso. |
| GET | `/reclamos/{codreclamo}/evidencias/fotos?codsuc=001[&codcliente=…][&refrescar=true]` | Fotos desde SYSCO (`api-externa/ftp/generico/download/read`): foto del medidor de la lectura del mes reclamado, fotos de la inspección y formulario del reclamo. Sin firmas ni copias repetidas, reducidas a 1600 px (JPEG). Pide solo el día de la lectura reclamada y desde la recepción del reclamo hasta hoy (≈20 s la primera vez); queda 30 min en memoria. **Exige token** (`Authorization`), igual que la búsqueda del reclamo. |

---

### 4.6 Normativa — 3 routers bajo `/normativa`

#### `normativa-documentos` — `/normativa/documentos` (ingesta de un reglamento completo)

| Método | Ruta | Descripción |
|---|---|---|
| POST | `/normativa/documentos` | Sube un Markdown, lo trocea e indexa como colección nueva. `400` si la colección ya existe. |
| POST | `/normativa/documentos/pdf` | Sube un PDF (`multipart/form-data`: `file`, `coleccion`, `norma`, `is_el_peruano`), extrae texto e indexa. |
| GET | `/normativa/documentos` | Lista las colecciones (reglamentos) cargadas. |

#### `normativa-articulos` — `/normativa/articulos` (mantenimiento puntual de un artículo)

| Método | Ruta | Descripción |
|---|---|---|
| GET | `/normativa/articulos?coleccion=...` | Lista todos los artículos de una colección. |
| GET | `/normativa/articulos/buscar?article=...&numeral=...&coleccion=...` | Busca un artículo exacto. `404` si no existe. |
| PUT | `/normativa/articulos` | Crea o actualiza (upsert) un artículo. Body: `{ article, numeral?, text, palabras_clave?, titulo?, capitulo?, subcapitulo?, norma?, coleccion? }`. |
| DELETE | `/normativa/articulos?article=...&numeral=...&coleccion=...` (o `?point_id=...`) | Elimina (lógicamente) un artículo. |

#### `normativa-busqueda` — `/normativa/busqueda` (consulta, usada por el frontend y por `PasoFundamentacion`)

| Método | Ruta | Descripción |
|---|---|---|
| POST | `/normativa/busqueda` | Búsqueda semántica (embeddings). Body: `{ texto, top_k? }`. Devuelve artículos ordenados por score coseno. |
| POST | `/normativa/busqueda/palabra-clave` | Búsqueda híbrida: coincidencias exactas (substring normalizado) + semánticas. Body: `{ query, coleccion?, top_k? }`. |

---

## 5. Flujo típico de uso

```
1. GET    /reclamos/reclamo/{codsede}/{codsuc}/{codreclamo}/{codcliente}?sesion_id=
          └─ guarda el token EMAPA y crea (o reutiliza) el informe en el store
             (o POST /reclamos/iniciar-investigacion si el detalle ya se obtuvo)
2. POST   /investigacion/objetivos                 (genera los objetivos)
   POST   /investigacion/<medio>[/stream]          (uno por cada medio a analizar)
   PATCH  /investigacion/<medio>/resumen           (opcional: corregir a mano)
3. POST   /investigacion/fundamentar-normativa[/stream]
          └─ fundamenta los hallazgos determinantes (requiere medios analizados)
   PATCH  /investigacion/fundamentar-normativa     (opcional: corregir a mano)
4. POST   /investigacion/conclusion[/stream]
          └─ evalúa objetivos vs. hallazgos y fija el veredicto
   PATCH  /investigacion/conclusion                (opcional: corregir a mano)
5. POST   /conciliacion/propuesta
          └─ requiere que el informe tenga conclusión + veredicto (paso 4)
   PATCH  /conciliacion/propuesta                  (opcional: corregir a mano)
6. POST   /resolucion
          └─ requiere conclusión + veredicto (paso 4); usa la propuesta del paso 5
   PATCH  /resolucion                              (opcional: corregir a mano)
7. DELETE /reclamos/{codreclamo}
          └─ cierra la atención (tras guardar/exportar la resolución)
```

Los pasos 2, 3 y 4 tienen **dos variantes** (ver [sección 6](#6-endpoints-con-streaming-ndjson)):

- **`/stream`** (NDJSON) — para cuando hay un usuario mirando la pantalla: el
  frontend muestra progreso en vivo (preprocesamiento → resumen del LLM).
- **sin `/stream`** — para flujos automatizados sin usuario presente: se espera
  el resultado completo de una sola vez. Para automatizar **todo** el flujo en
  una sola llamada existe además `POST /reclamos/informe-atencion` (sección 4.1).

`GET /reclamos/{codreclamo}/informe` (sección 3) devuelve todo el estado
estructurado guardado hasta el momento, y sirve para rehidratar el frontend
tras un refresh.

La **Gestión de Normativa** (sección 4.6) es independiente de este flujo — se
usa para mantener la base de conocimiento que consume
`PasoFundamentacion` en el paso de conclusión.

---

## 6. Endpoints con streaming (NDJSON)

Los endpoints `/stream` responden `Content-Type: application/x-ndjson`: una
línea JSON por evento (no un solo JSON al final). Léelos con un lector de
stream (`response.body.getReader()` en fetch, o `EventSource`-like manual
parsing por `\n`), no con `response.json()`.

**`POST /investigacion/{medio}/stream`** (y `/tecnico-operacional/stream`) emite 3 eventos:
```jsonl
{"evento": "preprocesamiento", "medio_id": "...", "datos": {...}, "problemas": [...], "tiempo": 0.8}
{"evento": "resumen", "medio_id": "...", "resumen": "texto del LLM", "tiempo": 3.1}
{"evento": "evidencias", "paso": "<medio_id>", "evidencias": {...}}
```

**`POST /investigacion/fundamentar-normativa/stream`** emite, a medida que se
producen, la selección de hallazgos determinantes, sus artículos y el párrafo
final de fundamentación:
```jsonl
{"evento": "candidatos", "problemas": [...]}
{"evento": "articulos", "medio_id": "...", "detalle": "...", "articulos": [...]}
... (se repite por cada hallazgo seleccionado)
{"evento": "fundamentacion", "codreclamo": "...", "fundamentacion": "párrafo...", "tiempo": 4.7}
{"evento": "evidencias", "paso": "fundamentacion", "evidencias": {...}}
```

**`POST /investigacion/conclusion/stream`** consume la fundamentación ya
generada (no vuelve a fundamentar por problema) y emite 3 eventos:
```jsonl
{"evento": "conclusion", "veredicto": "FUNDADO", "conclusion": "..."}
{"evento": "evidencias", "paso": "conclusion", "evidencias": {...}}
{"evento": "informe", "codreclamo": "...", "informe": "texto final", "problemas": [...], "tiempo": 5.2}
```

**Evento `evidencias`**: al terminar cada paso, el stream envía la parte de
`GET /reclamos/{codreclamo}/evidencias` que ese paso cambió (mismo formato, solo
esas claves): siempre `veredicto`, `verificaciones`, `linea_tiempo` y
`disponible`, más `serie` + `indicadores` (tarjeta de lectura y récord de
facturación), `inspeccion_externa` / `inspeccion_interna`, `medios` (corte,
saldo, técnico), `fundamentacion` o `conclusion`. El cliente la mezcla con lo
que ya tiene; `GET .../evidencias` solo hace falta al abrir el reclamo y tras
pasos sin stream (objetivos, ediciones manuales).

Todos pueden emitir `{"evento": "error", "error": "..."}` en cualquier punto
del stream si algo falla a mitad de camino (la conexión HTTP sigue en 200; el
error viene en el payload, no en el status code).

---

## 7. Modelos de datos compartidos

- **`InformeAtencion`** (server-side, en memoria, indexado por `codreclamo`) —
  el estado central del flujo: metadatos del reclamo, `bloques` por medio
  analizado, `objetivos`, `conclusion`, `veredicto`, `propuesta_conciliacion`,
  `resolucion`, y `sesion_id` (dueño actual, ver sección 3). Se pierde si el
  servidor se reinicia (no hay persistencia en disco todavía).
- **`ReclamoSchema`** — datos del reclamante/propietario/motivo, tal como
  vienen de EMAPA.
- **`ProblemaNormadoSchema`** — un hallazgo detectado en un medio: `tipo`,
  `detalle`, `fuente`, `texto_original`, `articulos` (recuperados por RAG), y
  tras la conclusión también
  `accion`, `responsable`, `base_legal`.
- **`ResumenMedio`** — el aporte de un medio al informe: `medio_id`,
  `medio_nombre`, `resumen` (editable a mano), `datos` (crudos de EMAPA),
  `problemas` (lista de `ProblemaNormadoSchema`).

En los datos de `tarjeta_lectura`, `descensoConsumo` reemplaza al antiguo
`fugaReparada`: representa únicamente un descenso cuantitativo posterior a un
consumo elevado y no acredita fuga ni reparación.

### Estado de evaluación y veredicto

El análisis del récord de facturación incluye los registros mensuales de la
ventana consultada. Cuando hay preguntas asignadas a un medio, se genera su
resumen con el LLM aunque no se hayan detectado problemas. Los objetivos de
inspección usan la interna y la externa como contexto complementario en el
análisis, la fundamentación y la evaluación; esto no sustituye una inspección
interna que no pudo realizarse. El campo público `medio` conserva el medio principal.

Las respuestas del informe exponen `estado_evaluacion`, `motivos_evaluacion`
y `mensaje_evaluacion`, separados de `veredicto` y `conclusion`:

- `completada`: se generaron veredicto y conclusión, incluso con objetivos
  `no_evaluable`. Si algún determinante es `procede_correccion`, el veredicto es
  `FUNDADO`; en caso contrario, `INFUNDADO`, incluso si todos son `no_evaluable`.
  Esto no convierte los objetivos no evaluables en verificaciones satisfactorias.
- `requiere_evidencia`: estado histórico; ya no se genera por objetivos
  `no_evaluable`. Estos conservan su `resultado` y `evidencia` para futuras notas,
  sin producir avisos en `motivos_evaluacion` ni bloquear la conclusión.
- `requiere_revision`: faltan objetivos o ninguno es determinante;
  `veredicto` y `conclusion` son `null`.
- `error_evaluacion`: la respuesta del proveedor es inválida, incompleta o
  falló la comunicación; `veredicto` y `conclusion` son `null`.
- `pendiente`: la evidencia u objetivos cambiaron y aún no se reevaluó.

Ejemplo completado:

```json
{"estado_evaluacion":"completada","motivos_evaluacion":[],"veredicto":"INFUNDADO","conclusion":"En consecuencia, ..."}
```

Ejemplo completado con un objetivo no evaluable:

```json
{"estado_evaluacion":"completada","veredicto":"INFUNDADO","conclusion":"En consecuencia, con la información disponible no se acreditó una causa de corrección en los objetivos determinantes, por lo tanto se declara INFUNDADO.","motivos_evaluacion":[],"objetivos":[{"id":2,"descripcion":"¿La inspección acredita una fuga?","medio":"inspeccion_interna","determinante":true,"resultado":"no_evaluable","evidencia":"Falta inspección interna"}]}
```

Ejemplo de fallo técnico:

```json
{"estado_evaluacion":"error_evaluacion","veredicto":null,"conclusion":null,"motivos_evaluacion":[{"codigo":"ERROR_PROVEEDOR","objetivos_afectados":[1],"descripcion":"Falló la comunicación con el proveedor de evaluación.","accion_necesaria":"Reintentar cuando el proveedor esté disponible."}]}
```

Una reevaluación archiva la decisión vigente en `historial_decisiones` e
invalida sus documentos derivados. La conciliación y la resolución automáticas
responden `409` mientras no exista una evaluación `completada`. Los informes
históricos recuperados de SYSCO se marcan como `completada` con
`origen_decision="historica_sysco"` y no requieren evaluaciones inexistentes.

Los tipos exactos (opcionalidad, defaults) están en Swagger — esta sección es
solo el mapa mental de cómo se relacionan.

---

## 8. Códigos de error comunes

| Código | Cuándo aparece | Qué hacer en el frontend |
|---|---|---|
| `401` | Falta el token EMAPA en `GET /reclamos/reclamo/...`. | Pedir/renovar el token. |
| `404` | No hay informe en curso para el `codreclamo` (objetivos, medios, conclusión, conciliación, resolución, ediciones `PATCH`, `GET /reclamos/{cod}/informe`, `buscar-articulo`). | Guiar al usuario a buscar el reclamo primero, o quitarlo de la cola si es una rehidratación fallida. |
| `409` | (a) Se pide conciliación o resolución sin que la conclusión tenga `veredicto` aún. (b) Se busca un reclamo que ya está siendo atendido por otra sesión (`sesion_id` distinto). (c) SYSCO envía el informe vacío/`PENDIENTE` sin ambas inspecciones. | (a) Bloquear el botón hasta que el paso de conclusión termine. (b) Avisar al usuario y no reintentar automáticamente. (c) Completar las inspecciones faltantes. |
| `422` | El informe existente de SYSCO no permite extraer y validar una conclusión con un único veredicto literal `FUNDADO` o `INFUNDADO`. | Mostrar el error y solicitar que se revise el texto almacenado en SYSCO. |
| `400` | Body inválido (p.ej. `texto` vacío en búsqueda normativa, colección duplicada al subir un documento). | Mensaje de validación en el form. |
| `503` | El índice vectorial (Qdrant) no responde en `/normativa/busqueda`. | Reintentar / avisar que la búsqueda normativa está caída. |
| `503` / `401` (LLM) | El proveedor de inferencia externo está saturado o la API key es inválida (`X-LLM-Api-Key`). El backend distingue estos casos del 500 genérico. | Sugerir cambiar de modelo/proveedor. |
| `500` | Excepción no controlada. Siempre trae `detail` legible (nunca un stacktrace crudo). | Mostrar el `detail` y loguear para soporte. |

Todas las respuestas de error siguen el formato estándar de FastAPI:
`{ "detail": "mensaje legible" }`.
