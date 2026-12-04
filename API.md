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

### Estadísticas de atenciones

`GET /admin/estadisticas/resumen?desde=2026-11-01&hasta=2026-11-30&agrupacion=dia`

Requiere sesión SYSCO y el permiso administrativo existente
`administrar_inferencia`, igual que la página actual de Estadísticas.
No requiere una selección de inferencia activa ni llama a ningún proveedor.

- `desde` y `hasta`: fechas inclusivas en horario de Lima (UTC-05:00).
  Sin `hasta`, se usa hoy; sin `desde`, el primer día del mes de `hasta`.
  El intervalo máximo es de 3660 días.
- `agrupacion`: `dia`, `semana` (desde el lunes) o `mes` calendario.
  Se incluyen períodos sin finalizaciones con cero. El primer/último período
  puede ser parcial: solo se cuentan fechas dentro del intervalo solicitado.
- `totales`: `atenciones_finalizadas`, `reclamos_unicos` y `en_atencion`.
- `serie_temporal`: `periodo` (inicio del día, semana o mes),
  `atenciones_finalizadas` y `reclamos_unicos`.
- `por_usuario`: `usuario`, `atenciones_finalizadas`, `reclamos_unicos`
  y `en_atencion`. `usuario: null` reúne los registros sin creador conocido.
- `criterios`: explicita las fuentes y límites de estas métricas.
- `generado_en`: instante UTC de preparación de la respuesta.

Una atención finalizada es una fila de `casos` con `estado = finalizado`;
se usa `actualizado_en` como fecha de cierre porque la base actual no tiene
un hito de confirmación independiente. Esto mide cierres en Yumi y no acredita
que el reclamo se haya resuelto o registrado en SYSCO. Una reapertura puede
crear otra atención del mismo reclamo; `reclamos_unicos` deduplica por
`codreclamo` dentro de cada total, período o usuario, por lo que estos valores
únicos no necesariamente son aditivos entre grupos.

El usuario se obtiene de `creado_por`: es quien abrió la atención, no una
asignación actual verificada. `en_atencion` es la carga abierta actual, sin
filtrar por las fechas del período; por ello también aparecen usuarios que
solo tienen casos abiertos. No indica presencia o conexión en este momento.
Los resultados abarcan la base de casos de esta instalación.

La respuesta lleva `Cache-Control: no-store`. Devuelve `401` sin sesión,
`403` sin permiso administrativo, `422` para filtros inválidos y `503` si
la persistencia de casos está desactivada. Solo realiza consultas sobre
las tablas existentes: no agrega migraciones, seguimiento de fases ni costos.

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

La sesión SYSCO autentica al usuario. La selección de inferencia pertenece a
una configuración central persistente, compartida por todas las sesiones.

| Header / parámetro | Para qué sirve | Obligatorio |
|---|---|---|
| `Authorization: Bearer <token-emapa>` | Token del sistema EMAPA con el que el backend consulta reclamos, tarjetas de lectura, etc. | **Sí**, en todos los endpoints de `/reclamos`, `/investigacion`, `/conciliacion`, `/resolucion`, `/normativa` y `/modelos`. Debe ser un JWT vigente que SYSCO acepte (se verifica con `seleccionar-sistema` y se cachea 15 min); si no, `401`. Sin sesión no se expone nada de la memoria de reclamos. Se desactiva con `EMAPA_VERIFICAR_SESION=false` (solo desarrollo). |
| `X-LLM-Provider` / `X-LLM-Api-Key` | Headers legados, ignorados: no cambian la selección ni la credencial central. | No. |
| `modelo` (cuerpo, query o formulario de generación) | Campo legado que no sustituye el modelo central. Proxy resuelve sus propios modelos. | No. |
| `sesion_id` (query param en `GET /reclamos/reclamo/...`) | Identificador de la pestaña/sesión del frontend que abre el reclamo (ver [sección 3](#3-ciclo-de-vida-del-informe-en-memoria)). | No, pero sin él no hay protección contra doble atención simultánea. |

Todas las peticiones protegidas requieren Authorization, también las de
generación. El token asociado al reclamo no sustituye la autenticación HTTP.

### 2.1 Administración central de inferencia

| Método | Ruta | Acceso y resultado |
|---|---|---|
| GET | `/sesion/me` | Sesión válida; devuelve `usuario_id`, `empresa_id` y `permisos`. |
| GET | `/inferencia/configuracion` | Sesión válida; selección vigente sin credenciales. |
| GET | `/admin/inferencia` | Permiso `administrar_inferencia`; misma vista administrativa segura. |
| POST | `/admin/inferencia/validar-credencial` | Permiso `administrar_inferencia`; comprueba una credencial sin guardar ni activar cambios. |
| GET | `/admin/inferencia/proveedores` | Permiso `administrar_inferencia`; lista conexiones guardadas sin claves. |
| GET | `/admin/inferencia/proveedores/{id}` | Permiso `administrar_inferencia`; consulta la conexión de un proveedor. |
| PUT | `/admin/inferencia/proveedores/{id}` | Permiso `administrar_inferencia`; valida y guarda una conexión sin cambiar la selección global. |
| PUT | `/admin/inferencia` | Permiso `administrar_inferencia`; establece proveedor y modelo usando su conexión guardada. |

El servidor concede `administrar_inferencia` únicamente a las cuentas de
`YUMI_INFERENCIA_ADMINISTRADORES`, en formato `empresa:codusu` separado por
comas. La configuración inicial autorizada es `001:JUANPI`; el valor
predeterminado del código es vacío (nadie autorizado).

Después de validar el token con SYSCO, la identidad se obtiene de `codemp`
y `codusu`. Ambos códigos se comparan exactamente, conservando mayúsculas
y ceros iniciales. No hay fallback a `sub` (SYSCO lo comparte entre cuentas),
`jti`, nombre visible, roles, headers ni campos del formulario. Si falta
alguno de los códigos, la sesión no recibe el permiso administrativo.
Con `EMAPA_VERIFICAR_SESION=false` tampoco se conceden estos permisos.

Ejemplo de `GET /sesion/me` para la cuenta autorizada:

```json
{"usuario_id":"JUANPI","empresa_id":"001","permisos":["administrar_inferencia"]}
```

CESAR en la misma empresa, o JUANPI en otra empresa, reciben `permisos: []`
y 403 en las operaciones administrativas. Siguen pudiendo consultar la
selección vigente y generar informes con ella. La lista solo se modifica
en el servidor y se carga al arrancar; cambiarla requiere reiniciar.
El proveedor y modelo centrales siguen cambiándose sin reinicio mediante
`PUT /admin/inferencia`. Las publicaciones registran un autor con ámbito
de empresa, por ejemplo `actualizado_por: "001:JUANPI"`.

#### Guardar conexión y establecer proveedor

Primero se guarda la conexión, sin modelo ni cambios en la selección global.
Ejemplo: `PUT /admin/inferencia/proveedores/openrouter`:

```json
{
  "api_key": "<clave-del-proveedor>",
  "parametros_proveedor": {},
  "version_esperada": 0
}
```

El backend valida la conexión, cifra la clave y devuelve `proveedor_id`,
`credencial_configurada`, `parametros_proveedor`, `version`,
`actualizado_por` y `actualizado_en`. No devuelve la clave ni su cifrado.
El autor y la fecha proceden del servidor. `GET` de esa ruta devuelve 404
si aún no existe conexión; `GET /admin/inferencia/proveedores` lista solo
las guardadas.

`version_esperada: 0` crea una conexión; para actualizarla se envía su propia
`version`. Omitir `api_key` o enviarla como null conserva la clave de ese
proveedor; una cadena vacía se rechaza. Los parámetros omitidos o null se
conservan; un objeto explícito los reemplaza completos. Los parámetros
admitidos son no secretos y se validan mediante una lista explícita.
Nunca se acepta una URL de validación del cliente ni se hereda otra conexión.

Después, `PUT /admin/inferencia` establece la selección compartida:

```json
{
  "proveedor": "openrouter",
  "modelo": "openai/gpt-4o-mini",
  "version_esperada": 0
}
```

Esta solicitud solo acepta proveedor, modelo y revisión global. La conexión
externa ya debe estar guardada; si falta, devuelve 409. No acepta `api_key`
ni `parametros_proveedor`, no modifica conexiones y no repite la validación
remota al establecer. Una respuesta exitosa contiene:

```json
{
  "proveedor": "openrouter",
  "modelo": "openai/gpt-4o-mini",
  "credencial_configurada": true,
  "version": 1,
  "version_proveedor": 1,
  "actualizado_por": "<identidad-validada>",
  "actualizado_en": "2026-11-28T15:00:00Z",
  "parametros_proveedor": {}
}
```

Las revisiones global y del proveedor son independientes. Guardar una
conexión no incrementa la revisión global ni cambia el proveedor/modelo
seleccionado. Si se actualiza una conexión que está en uso, las nuevas
peticiones usan esa conexión actualizada; las ya iniciadas conservan su copia.
`parametros_proveedor` y `version_proveedor` de la respuesta global son
datos derivados de la conexión actual, no una copia histórica.
Proxy y Local devuelven `version_proveedor: null`.

Los modelos externos se validan estructuralmente; el descubrimiento es una
operación separada. Solo el resultado de credencial `valida` permite guardar
una conexión. No se ejecuta inferencia ni se garantiza saldo, cuota o acceso
al modelo.

#### Validación independiente de credenciales

Solicitud a `POST /admin/inferencia/validar-credencial`:

```json
{
  "proveedor": "openrouter",
  "api_key": "<clave-del-proveedor>",
  "parametros_proveedor": {},
  "version_esperada": 0
}
```

No requiere un modelo. `api_key` es opcional únicamente para reutilizar la
credencial guardada del mismo proveedor; una cadena vacía se rechaza y nunca
se recurre al entorno. `version_esperada` es opcional en esta operación y
corresponde a la revisión de ese proveedor, no a la selección global.
Sigue siendo obligatoria al guardar una conexión o establecer la selección.

La comprobación devuelve HTTP 200 con un resultado seguro:

```json
{
  "proveedor": "openrouter",
  "estado": "valida",
  "alcance": "autenticacion",
  "mensaje": "OpenRouter reconoció la credencial. No se ha comprobado el modelo ni el saldo disponible."
}
```

Estados: `valida`, `rechazada`, `permisos_insuficientes` y
`no_comprobada`. Un timeout, límite de uso, servicio caído, respuesta
inesperada o falta de estrategia se representa como `no_comprobada`;
no significa que la clave sea inválida. Un 403 del proveedor corresponde a una
restricción de la operación de comprobación: no garantiza que se hayan
determinado los permisos de inferencia.

Los alcances son `autenticacion` y `acceso_servicio`. Este último confirma
acceso de lectura al servicio/recurso comprobado, no una generación exitosa.
El resultado no se persiste como garantía permanente y el backend vuelve a
validar la credencial efectiva al guardar la conexión. No existe un campo del cliente
que permita saltarse esa comprobación.

| Proveedor | Operación de comprobación | Alcance |
|---|---|---|
| OpenRouter | `GET https://openrouter.ai/api/v1/key` | Autenticación; rechaza claves identificadas como de administración. |
| Cloudflare | Verificación del tipo de token y lectura de `/accounts/{account_id}/ai/finetunes` | Acceso de lectura a Workers AI de la cuenta configurada. |
| Groq | `GET https://api.groq.com/openai/v1/files` | Autenticación mediante una operación de solo lectura. |
| Mistral | `GET https://api.mistral.ai/v1/files?page_size=1` | Autenticación mediante una operación de solo lectura. |
| Gemini | `GET https://generativelanguage.googleapis.com/v1beta/files?pageSize=1` | Autenticación mediante `x-goog-api-key`. |
| DeepSeek | `GET https://api.deepseek.com/user/balance` | Autenticación; avisa si el proveedor indica saldo insuficiente. |
| SiliconFlow | `GET https://api.siliconflow.cn/v1/user/info` | Autenticación; si el endpoint no está disponible, devuelve `no_comprobada`. |
| Cerebras | `GET https://api.cerebras.ai/v1/files?limit=1` | Autenticación mediante una operación de solo lectura. |
| GitHub Models | `GET https://api.github.com/user` | Reconocimiento del token por GitHub; no comprueba permisos de Models. |
| OpenCode Zen / Plugsky | Sin estrategia independiente implementada | `no_comprobada`; no se permite guardar sus conexiones hasta incorporar esa estrategia. |

Las consultas de archivos solo comprueban la respuesta autenticada: no
descargan contenido, crean archivos ni guardan/devuelven sus metadatos.
Ninguna estrategia llama al catálogo para inferir la validez de la clave.
No se generan tokens de inferencia para comprobar credenciales. Proxy y Local
no utilizan este validador; el Proxy utiliza las conexiones guardadas.

Referencias oficiales: [OpenRouter](https://openrouter.ai/docs/api/api-reference/api-keys/get-current-api-key),
[Groq](https://console.groq.com/docs/api-reference),
[Mistral](https://docs.mistral.ai/api/endpoint/files),
[Gemini](https://ai.google.dev/api/files),
[DeepSeek](https://api-docs.deepseek.com/api/get-user-balance/),
[SiliconFlow](https://siliconflow.readme.io/reference/user-info),
[Cerebras](https://inference-docs.cerebras.ai/api-reference/file/list-files) y
[GitHub](https://docs.github.com/en/rest/users/users#get-the-authenticated-user).

#### Parámetros de Cloudflare

Se admiten API Tokens de usuario y de cuenta. No se admite la Global API Key
con email. El `account_id` es obligatorio, con 32 caracteres hexadecimales;
`tipo_token` admite `usuario` (predeterminado) o `cuenta`.

Guardar con `PUT /admin/inferencia/proveedores/cloudflare`:

```json
{
  "api_key": "<api-token-cloudflare>",
  "parametros_proveedor": {
    "account_id": "<account-id-de-32-caracteres-hexadecimales>",
    "tipo_token": "usuario"
  },
  "version_esperada": 0
}
```

La validación usa `GET /client/v4/user/tokens/verify` para tokens de usuario
y `GET /client/v4/accounts/{account_id}/tokens/verify` para tokens de cuenta.
Después comprueba el acceso de lectura a Workers AI en esa cuenta, sin listar
modelos ni ejecutar inferencia. Las llamadas de inferencia y descubrimiento
usan ese mismo Account ID; no sustituyen sus valores por los del `.env`.

Referencias: [token de usuario](https://developers.cloudflare.com/api/resources/user/subresources/tokens/methods/verify/),
[token de cuenta](https://developers.cloudflare.com/api/resources/accounts/subresources/tokens/methods/verify/) y
[lectura de Workers AI](https://developers.cloudflare.com/api/resources/ai/subresources/finetunes/methods/list/).

`GET /modelos/proveedores` incluye, por proveedor:
`validacion_credencial_disponible`, `motivo_validacion_no_disponible`,
`parametros_requeridos`, `parametros_predeterminados` y `opciones_parametros`.
El frontend puede utilizarlos para pedir los campos adecuados.

La bandeja usa `GET /modelos/proveedor/{id}`: clave y parámetros se obtienen
de la conexión guardada de ese proveedor, esté o no seleccionado globalmente.
Sin conexión no se llama al catálogo público ni se recurre al entorno.
La respuesta incluye `version_proveedor`; si falla, `descubierto: false`,
lista vacía, `error` seguro y `codigo_error`:
`configuracion_requerida`, `configuracion_invalida`, `credencial_rechazada`,
`permisos_insuficientes`, `limite_uso` o `proveedor_no_disponible`.
Un fallo al descifrar devuelve 503. No se confunden los fallos temporales con
credenciales rechazadas.

`POST` en esa ruta se conserva como vista previa explícita de un borrador,
sin guardarlo. Los datos omitidos se completan únicamente con la conexión
del mismo proveedor; sin clave suministrada o guardada no se consulta.
La bandeja del Proxy siempre usa `GET`, no el borrador.
Los filtros conservan los modelos de chat gratuitos y de pago. La respuesta
del catálogo nunca se utiliza para validar la credencial.

#### Catálogo consultado para el selector

El backend no fija un proveedor/modelo predeterminado para el formulario ni
inserta `openai/gpt-4o-mini` u otras opciones manualmente. Cada opción de
`/modelos/proveedor/{id}` procede de la consulta realizada a ese proveedor,
después de adaptar los identificadores y aplicar los filtros de chat.
Se incluyen modelos gratuitos y de pago. La selección publicada por el
administrador sigue siendo la que utilizan las demás sesiones.

`GET /modelos/proveedores` devuelve `modelos: []` para los proveedores
externos. Sirve para seleccionar el proveedor y conocer sus requisitos;
las opciones de modelo se solicitan aparte. Local conserva su lista de
modelos instalados y Proxy no requiere seleccionar un modelo en este flujo.

Cada modelo consultado contiene `id`, `nombre`, `gratuito` y `precios`.
La gratuidad se representa así:

- `true`: la respuesta aporta información explícita de gratuidad.
- `false`: la respuesta aporta información explícita de precio/tier de pago.
- `null`: no se puede determinar la gratuidad; no debe mostrarse como
  gratuito ni de pago por defecto.

Se eliminó el campo `predeterminado` de cada opción. El frontend debe conservar
la selección publicada o permitir elegir una opción consultada, sin agregar
el modelo vigente a la lista si no apareció en esa consulta. La configuración
vigente puede mostrarse por separado.

`descubierto: true` indica una consulta exitosa y puede acompañar una lista
vacía si el proveedor no devolvió modelos compatibles. No garantiza acceso
al modelo ni saldo o cuota. Si falla la consulta, se devuelve:

```json
{
  "proveedor": "openrouter",
  "modelos": [],
  "descubierto": false,
  "error": "No se pudo consultar el catálogo de modelos del proveedor."
}
```

Los errores de conexión/parámetros también dejan la lista vacía. No se
sustituye por referencias estáticas ni se modifica la configuración publicada.
Las listas de settings se conservan para el combo Proxy. `GET /modelos` sigue
siendo una referencia legada del combo y modelos locales, no una fuente de
opciones para el selector administrativo de modelos externos.

#### Precios de OpenRouter por millón de tokens

Implementado inicialmente para OpenRouter. La misma consulta de catálogo
aporta `pricing.prompt` y `pricing.completion` en USD por token; el backend
los multiplica por 1 000 000 con Decimal y devuelve los importes como texto
para conservar precisión. No se añaden llamadas externas para consultar precios
ni se guardan tarifas en SQLite.

Ejemplo ilustrativo de un modelo cuyo precio por token es `0.0000001` de
entrada y `0.0000005` de salida:

```json
{
  "id": "identificador-devuelto-por-openrouter",
  "nombre": "Nombre devuelto por OpenRouter",
  "gratuito": false,
  "precios": {
    "moneda": "USD",
    "unidad_tokens": 1000000,
    "entrada": "0.10",
    "salida": "0.50",
    "entrada_variable": false,
    "salida_variable": false,
    "tarifas_condicionales": false
  }
}
```

El frontend puede mostrar `Entrada: US$0.10 / millón` y
`Salida: US$0.50 / millón`. Conservamos decimales adicionales cuando son
necesarios; no se redondean importes pequeños a cero.

- `precios: null`: no hay tarifas de entrada/salida utilizables, o el
  proveedor todavía no tiene integración de precios.
- Un componente `null` con su bandera `*_variable: false` significa
  precio desconocido. Puede haber una tarifa conocida y otra desconocida.
- OpenRouter usa `-1` para precios dinámicos: devolvemos el componente
  `null` con `*_variable: true`. Debe mostrarse «Variable», nunca como
  precio negativo ni gratuito.
- Un precio cero conocido se devuelve como `"0.00"`.
- `tarifas_condicionales: true` indica que el proveedor publicó `overrides`,
  por ejemplo por longitud de contexto u horario. Los importes enviados son
  las tarifas base, no el cálculo de una petición concreta.
- Los cargos por petición, imágenes, herramientas y las tarifas de caché no
  están sumados a entrada/salida. No se multiplican cargos por petición por
  un millón. La gratuidad considera cargos adicionales y excepciones
  publicadas, sin interpretar sus condiciones como importes.

La visualización del frontend se implementa en su chat correspondiente. Los
demás proveedores, Local y Proxy mantienen `precios: null` en esta entrega.
Referencia: [objeto de precios de OpenRouter y excepciones condicionales](https://openrouter.ai/docs/guides/overview/models).

#### Investigación de precios para los demás proveedores

Revisión documental al **28 de noviembre de 2026**. No se ejecutaron peticiones
de prueba a las APIs de inferencia ni se utilizaron credenciales reales.
«No documentado» significa que no aparece en el esquema consultado; no prueba
que el proveedor carezca de toda API de precios.

| Proveedor | Qué publica la documentación | Siguiente implementación posible |
|---|---|---|
| Cerebras | `GET /v1/models` no documenta precios. `GET /public/v1/models?format=openrouter` sí devuelve `pricing.prompt/completion` por token en USD. El formato HuggingFace usa otra unidad: por millón. | Consultar el catálogo público con formato explícito y asociar por ID con los modelos elegibles. No mezclar unidades ni tomar una tarifa pública por un precio contratado. |
| OpenCode | Los catálogos actuales `/inference/v1/models` y `/console/api/v1/models` incluyen `cost.text.input.price` y `cost.text.output.price` en USD por millón; también pueden tener caché y multiplicadores. | Adaptar los endpoints actuales y leer esos campos directamente, sin volver a multiplicar por un millón. Nuestra integración conserva por ahora la URL legada de Zen. |
| Cloudflare Workers AI | Model Search admite `format=openrouter`, pero su esquema documenta los elementos como desconocidos. La página de precios sí publica equivalencias por modelo, unidades y facturación en neuronas. | Evaluar el formato marketplace y confirmar campos/unidades antes de normalizar. La documentación por sí sola no confirma precios en cada elemento de la respuesta que usamos actualmente. |
| Groq | El ejemplo y esquema de `GET /openai/v1/models` no contienen precio. La página de modelos soportados publica tarifas de entrada/salida y casos con precio empresarial. | Haría falta una fuente adicional de tarifas, mantenida y asociada por ID; no atribuir gratuidad al nivel gratuito de una cuenta. |
| Mistral | `GET /v1/models` no documenta precios. Hay una página de tarifas; `GET /v1/admin/usage` incluye catálogo de precios y moneda del informe mensual, pero requiere clave administrativa. | Integración adicional y con permisos separados; no exigir una clave administrativa para la inferencia ordinaria. El informe mensual no sustituye directamente el catálogo actual de modelos. |
| Gemini | El recurso Model describe capacidades y límites, sin campos de precio. Las tarifas oficiales distinguen planes, modalidades, caché y batch. | Necesita una fuente adicional y reglas por modalidad/plan. Mantener desconocido cuando no se pueda obtener una tarifa aplicable. |
| DeepSeek | `GET /models` documenta capacidades y límites, sin tarifas. La página de precios distingue entrada con/sin caché, salida y horarios. | Fuente adicional y representación de condiciones; no inventar una única tarifa exacta para todas las peticiones. |
| SiliconFlow | El ejemplo de `GET /v1/models` no contiene tarifas. Sus notas de precios incluyen moneda CNY, caché y horarios. | Confirmar una fuente de precios actual; conservar moneda y unidad originales. No convertir CNY a USD sin una fuente explícita de cambio. |
| Plugsky | El catálogo publica acceso y capacidades. La documentación declara planes de tarifa fija y ausencia de precio por token para el catálogo. | Mostrar «Por plan» en una integración futura; no dividir la cuota mensual para presentarla como tarifa oficial por millón. |
| GitHub Models | GitHub documenta la retirada completa del servicio el 30 de julio de 2026, incluido catálogo e inferencia. Copilot es otro producto. | Revisar y retirar/reemplazar esta integración antes de incorporar precios. No usar tarifas de Copilot para GitHub Models. |

Fuentes primarias por proveedor:

- Cerebras: [catálogo público y formatos](https://inference-docs.cerebras.ai/api-reference/models/public-models),
  [catálogo de inferencia](https://inference-docs.cerebras.ai/api-reference/models/list-models).
- OpenCode: [Model list API, campos cost y unidades](https://opencode.ai/docs/console/api/models/).
- Cloudflare: [Model Search y formato marketplace](https://developers.cloudflare.com/api/resources/ai/subresources/models/methods/list/),
  [precios de Workers AI](https://developers.cloudflare.com/workers-ai/platform/pricing/).
- Groq: [referencia de la API](https://console.groq.com/docs/api-reference),
  [tarifas en modelos soportados](https://console.groq.com/docs/models).
- Mistral: [esquema de modelos](https://docs.mistral.ai/api/endpoint/models),
  [precios](https://docs.mistral.ai/inference/pricing),
  [API administrativa de facturación](https://docs.mistral.ai/api/endpoint/beta/admin/billing).
- Gemini: [recurso Model](https://ai.google.dev/api/models),
  [tarifas oficiales](https://ai.google.dev/gemini-api/docs/pricing).
- DeepSeek: [esquema de modelos](https://api-docs.deepseek.com/api/list-models/),
  [tarifas y condiciones](https://api-docs.deepseek.com/quick_start/pricing/).
- SiliconFlow: [esquema de modelos](https://api-docs.siliconflow.cn/docs/api/models-get),
  [cambios de tarifas y servicio](https://docs.siliconflow.cn/docs/release-notes/overview).
- Plugsky: [catálogo y explicación de facturación por plan](https://plugsky.com/models).
- GitHub: [retirada oficial de GitHub Models](https://docs.github.com/en/github-models).

Dos incidencias detectadas en las integraciones previas quedan pendientes de
un cambio específico: el proveedor GitHub Models permanece registrado aunque
el servicio fue retirado; y el validador de SiliconFlow sigue consultando
`/user/info`, cuyo retiro fue anunciado para el 14 de agosto de 2026.
El reconocimiento de un token por GitHub no demuestra que exista el servicio
Models. En SiliconFlow no debe sustituirse la credencial de API por una
cookie de consola para eludir la retirada. Estos adaptadores no se cambian
como parte de la implementación de precios de OpenRouter.
Fuente: [anuncio oficial de retirada de /user/info](https://docs.siliconflow.cn/docs/release-notes/overview?release=api-service-adjustment-userinfo-endpoint-deprecation).

Seleccionar Proxy usa `{"proveedor":"proxy","modelo":null,"version_esperada":1}`.
Exige un combo activo no vacío; si falta, devuelve 409 sin cambiar la selección
global. Ejecuta las tarjetas de ese combo en su orden exacto, incluidos varios
modelos del mismo proveedor. Ya no utiliza las listas de modelos de settings
como respaldo ni lee API keys o Account ID del entorno.

La selección global, el combo y las conexiones guardadas se leen en una sola
transacción antes de generar. La copia se conserva durante toda la operación.
Los parámetros de conexión que no permiten construir un adaptador se informan
en el log sin exponer secretos y se omite ese proveedor; si no queda ninguna
conexión utilizable, devuelve 503. Un fallo al recuperar o descifrar las
conexiones también devuelve 503. Los fallos de generación pasan a la siguiente
tarjeta; no cambian automáticamente el combo activo.
Un proveedor concreto no cae automáticamente al combo.
Local usa `proveedor: "local"`, modelo instalado y ninguna API key.

Cada petición de generación toma una copia de la configuración central; el
router la conserva durante todas sus llamadas, incluidos streams e hilos.
Una publicación afecta a las peticiones posteriores; no modifica operaciones
ya iniciadas ni informes existentes. Las consultas de configuración usan
`Cache-Control: no-store`.

Errores: 401 sin sesión; 403 sin permiso; 404 al consultar si no existe
configuración; 409 si cambió la versión; 422 para una selección inválida;
503 al generar sin configuración o si falta/no sirve la clave de cifrado.
Al guardar una conexión, un resultado `rechazada` o `permisos_insuficientes`
devuelve 422; `no_comprobada` devuelve 503. Ambos incluyen `detail` y
`validacion` con proveedor, estado, alcance y mensaje, sin guardar cambios.
La validación independiente devuelve esos estados dentro de HTTP 200; sus
errores de sesión, permisos, versión o entrada conservan 401/403/409/422.
Un rechazo de API key del proveedor devuelve 502, no un falso vencimiento
de la sesión SYSCO.

Los errores externos de generación, descubrimiento y validación dejan una línea
`[LLM_DIAGNOSTICO]` en el log del backend con proveedor, operación, modelo,
HTTP status, request ID y detalle del proveedor (`code`, `message` y
`metadata` cuando existen). Se redactan claves, tokens y campos sensibles;
no se registran los headers ni el cuerpo de la petición original. El detalle
se limita a 8000 caracteres. La API y los streams conservan mensajes públicos
saneados: ese diagnóstico no se devuelve al navegador. El log se produce en
el próximo error; no permite recuperar respuestas originales de errores pasados.

Las tablas viven en `volumes/yumi_db/inferencia.db`, dentro del volumen
persistente existente; se puede cambiar con `YUMI_INFERENCIA_DB_PATH`.
El esquema 3 separa `configuracion_inferencia` (selección global) de
`configuraciones_proveedores` (conexiones independientes). El esquema 4 añade
`proxy_combos`, `proxy_combo_items` y `configuracion_proxy`.
Todos los repositorios comparten la conexión y las transacciones. Las lecturas
para inferencia obtienen la selección y sus conexiones en una sola transacción;
en modo Proxy incluyen también su combo y la lista ordenada de tarjetas.
La migración al arrancar conserva la selección, revisión, autor y fecha
anteriores, y mueve la clave cifrada y parámetros del proveedor externo a su
propia fila. No importa automáticamente cuentas ni claves del entorno.
Una configuración antigua de Cloudflare sin Account ID requiere guardar
ese parámetro para volver a utilizarla. No se ejecutan migraciones desde
los endpoints de administración.
Las API keys se cifran con Fernet; `YUMI_INFERENCIA_CLAVE_CIFRADO` es un secreto
de despliegue separado de SQLite. Debe conservarse entre reinicios y junto
al respaldo operativo; perderla impide descifrar las credenciales existentes.
No se genera automáticamente ni se modifica el .env real.

Generar una clave de cifrado una vez, después de instalar requirements:

```sh
python -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"
```

Con la clave vacía solo puede utilizarse Local; Proxy necesita descifrar conexiones. Una clave configurada
con formato inválido impide inicializar el servicio. Al primer despliegue,
no hay proveedor implícito: antes de generar se debe configurar la cuenta
administradora y publicar la primera configuración.

### 2.2 Administración de combos del Proxy

Todas las rutas requieren sesión y permiso `administrar_inferencia`.
Las respuestas y los errores administrativos utilizan `Cache-Control: no-store`
y nunca incluyen conexiones, API keys ni credenciales cifradas.

| Método | Ruta | Resultado |
|---|---|---|
| GET | `/admin/proxy` | Selección del combo activo y su contenido; revisión cero si aún no hay selección. |
| GET | `/admin/proxy/combos` | Lista de combos con sus tarjetas y el indicador `activo`. |
| POST | `/admin/proxy/combos` | Crea un combo inactivo; HTTP 201. Admite un borrador vacío. |
| GET | `/admin/proxy/combos/{id}` | Consulta un combo completo. |
| PUT | `/admin/proxy/combos/{id}` | Guarda nombre y lista completa de tarjetas de un combo inactivo. |
| DELETE | `/admin/proxy/combos/{id}?revision_esperada=1` | Elimina un combo inactivo; HTTP 204 sin cuerpo. |
| PUT | `/admin/proxy/combo-activo` | Activa un combo en una sola transacción sin cambiar el modo global. |

Ejemplo de creación con `POST /admin/proxy/combos`:

```json
{
  "nombre": "Respaldo",
  "items": [
    {
      "proveedor_id": "groq",
      "modelo_id": "codigo-del-modelo",
      "nombre_modelo": "Nombre del modelo"
    },
    {
      "proveedor_id": "openrouter",
      "modelo_id": "autor/otro-modelo"
    }
  ]
}
```

Cada proveedor debe tener su conexión guardada. `nombre_modelo` es opcional;
si se omite, se usa el código. El orden del arreglo es el orden de intento:
el backend asigna `posicion` desde cero. Un proveedor puede aparecer varias
veces con modelos distintos, pero un mismo par proveedor/modelo no se repite.
Los catálogos consultados no se guardan como tablas; solo se conservan las
tarjetas que el administrador agrega a un combo.

La respuesta de un combo contiene `id`, `nombre`, `revision`,
`creado_por`, `creado_en`, `actualizado_por`, `actualizado_en`, `items`
y `activo`. Las tarjetas incluyen también su `posicion`.

Para actualizar se envía el mismo contenido a `PUT /admin/proxy/combos/{id}`
agregando `revision_esperada`. En esa operación `nombre` e `items` son
obligatorios; `items: []` deja un borrador vacío. Agregar, quitar y arrastrar
tarjetas consiste en guardar el arreglo completo. El backend conserva el
autor y la fecha de creación y actualiza la auditoría del último guardado.
Guardar o reordenar no consulta catálogos remotos ni ejecuta inferencia.

Ejemplo de activación con `PUT /admin/proxy/combo-activo`:

```json
{
  "combo_id": "<id-del-combo>",
  "revision_esperada": 0,
  "revision_combo_esperada": 1
}
```

`revision_esperada` corresponde a la selección del Proxy devuelta por
`GET /admin/proxy`; `revision_combo_esperada` corresponde al combo
consultado. Ambas se comprueban para evitar activar tarjetas modificadas
por otra sesión. Las revisiones son contadores de concurrencia, sin historial.

La respuesta es:

```json
{
  "combo_activo_id": "<id-del-combo>",
  "revision": 1,
  "actualizado_por": "<empresa:usuario>",
  "actualizado_en": "<fecha-UTC>",
  "combo_activo": {
    "id": "<id-del-combo>",
    "nombre": "Respaldo",
    "revision": 1,
    "creado_por": "<empresa:usuario>",
    "creado_en": "<fecha-UTC>",
    "actualizado_por": "<empresa:usuario>",
    "actualizado_en": "<fecha-UTC>",
    "items": [
      {
        "proveedor_id": "groq",
        "modelo_id": "codigo-del-modelo",
        "nombre_modelo": "Nombre del modelo",
        "posicion": 0
      },
      {
        "proveedor_id": "openrouter",
        "modelo_id": "autor/otro-modelo",
        "nombre_modelo": "autor/otro-modelo",
        "posicion": 1
      }
    ],
    "activo": true
  }
}
```

Solo se editan y eliminan combos inactivos. No hay un paso de desactivación:
se activa otro combo y el anterior queda disponible para edición. La activación
comprueba que existan modelos, proveedores registrados y conexiones guardadas
que puedan descifrarse localmente; no comprueba cuota ni genera tokens.

Activar un combo no cambia `configuracion_inferencia`. Si el modo global
ya es Proxy, las nuevas peticiones usarán el nuevo combo. Si es directo o Local,
se mantendrá ese modo hasta establecer Proxy con `PUT /admin/inferencia`.
La consulta global incluye `combo_activo_id`, `combo_activo_nombre`,
`revision_proxy` y `revision_combo` cuando el modo vigente es Proxy.
Si aún no tiene combo, esa consulta sigue mostrando la selección global,
con `revision_proxy: 0`; la generación permanece bloqueada hasta activarlo.

Errores: 401 sin sesión; 403 sin permiso; 404 si no existe el combo;
409 por revisión desactualizada, edición/eliminación del activo o conexión
ausente; 422 por tarjetas inválidas, duplicadas o activación vacía;
503 por problemas de cifrado o acceso a la base. Un error revierte la operación.

En el primer arranque con esta integración, si aún no existe
`configuracion_proxy`, no hay combos guardados y el modo global anterior
era Proxy, se traslada su configuración a un combo `Inicial`. Se toma el
primer modelo por proveedor en el orden anterior, únicamente para proveedores
con conexión guardada, sin consultas externas ni importación de API keys
del entorno. El autor de ese traslado es `sistema:migracion_proxy`.
Si no hay tarjetas importables, se registra el estado inicial sin combo.
En instalaciones nuevas o con modo directo/Local no se activa ningún combo
implícitamente. La fila de selección, incluso en revisión cero, impide
repetir la importación en los siguientes reinicios.

---

## 3. Ciclo de vida del informe en memoria

El backend mantiene el estado de cada atención (`InformeAtencion`) **en
memoria del proceso**, indexado por `codreclamo`, y sincroniza los cambios
con SQLite cuando la persistencia está habilitada (por defecto).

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
   resolución). Con persistencia habilitada, guarda el último estado y marca
   el caso como `finalizado` en SQLite; conserva el informe y sus relaciones.

**Protección contra doble atención simultánea:** si dos pestañas/ventanas
intentan atender el mismo `codreclamo` a la vez, la segunda búsqueda
(`GET /reclamos/reclamo/...`) responde `409` — a menos que mande el mismo
`sesion_id` que registró la primera (en cuyo caso se interpreta como la misma
pestaña recargando, y se refresca la metadata sin perder el avance ya hecho).
El frontend genera un `sesion_id` propio por cada pestaña de su cola de
reclamos y lo manda como query param.

Al arrancar, el servidor recupera desde SQLite las atenciones con estado
`en_atencion`. Los casos `finalizado` permanecen en la BD y no se cargan en
la cola de memoria. Con `YUMI_DB_PATH=desactivado`, el estado vive únicamente
en memoria y se pierde al reiniciar.

### 3.1 Encabezados de atenciones finalizadas

`GET /reclamos/finalizados` permite alimentar la opción **Atendidos** de la
cola. Requiere el mismo header `Authorization: Bearer <token-emapa>` que
el resto de reclamos. No requiere headers ni configuración de inferencia.

| Query param | Comportamiento |
|---|---|
| `usuario` | Creador exacto, sin distinguir mayúsculas ASCII y omitiendo espacios exteriores. Omitir o enviar vacío para todos; para "Mis reclamos", enviar el usuario actual. Máximo 100 caracteres. |
| `codigo` | Coincidencia parcial literal con `codreclamo`; `%` y `_` no son comodines. Omitir o enviar vacío para todos. Máximo 100 caracteres. |
| `offset` | Cantidad de registros que se omiten; entero mayor o igual a 0. Por defecto `0`. |
| `limite` | Cantidad máxima por página; entero entre 1 y 100. Por defecto `50`. |

Ejemplo de solicitud:

```http
GET /reclamos/finalizados?usuario=ANA&codigo=252&offset=0&limite=50
Authorization: Bearer <token-emapa>
```

Ejemplo de respuesta `200`:

```json
{
  "reclamos": [
    {
      "caso_id": 42,
      "codreclamo": "252376",
      "suministro": "23828",
      "creado_por": "ANA",
      "estado": "finalizado",
      "actualizado_en": "2026-12-04T15:30:00Z"
    }
  ],
  "total": 1,
  "offset": 0,
  "limite": 50
}
```

`total` cuenta los registros que cumplen ambos filtros antes de paginar.
Sin coincidencias, o con un offset fuera del resultado, `reclamos` es `[]`.
El orden es `actualizado_en DESC, caso_id DESC`; la fecha se devuelve en UTC.
Cada fila representa una atención: un mismo `codreclamo` puede aparecer varias
veces con distintos `caso_id`. El front debe conservar ese ID como clave.

La respuesta lleva `Cache-Control: no-store`. Devuelve `401` sin sesión válida,
`422` con parámetros inválidos y `503` si la persistencia está deshabilitada.
El filtro por usuario organiza la lista; no constituye un permiso de acceso.

Esta ruta solo consulta encabezados: no reconstruye informes ni reabre casos.
Para abrir uno se utiliza su `caso_id` como se indica a continuación.
Actualmente el estado `finalizado` incluye tanto "Guardar Resolución" como
"Eliminar atención" desde la cola.

### 3.2 Recuperar el informe de un caso finalizado

Se reutiliza el endpoint de apertura actual, indicando el `caso_id` del
encabezado seleccionado y su código de reclamo:

```http
GET /reclamos/252376/atencion?caso_id=42
Authorization: Bearer <token-emapa>
```

Sin `caso_id`, la apertura conserva el flujo actual de atención en memoria
o creación desde SYSCO. Con `caso_id`, recupera exclusivamente ese caso desde
SQLite, exige que esté finalizado y que corresponda al código de la URL.
No requiere `codcliente`, `sesion_id` ni `creado_por` para recuperar un histórico.

La respuesta conserva el formato de apertura existente: `informe`, objetivos,
resúmenes con los datos de medios, fundamentación, conclusión, propuesta,
resolución, texto del informe y evidencias. El campo `conciliacion` incluye
los valores guardados de `propuesta_empresa`, `propuesta_reclamante`,
`puntos_acuerdo`, `puntos_desacuerdo` y `observaciones`, o null si no existe;
`propuesta_conciliacion` conserva el texto de la empresa por compatibilidad.
Añade estas marcas:

```json
{
  "codreclamo": "252376",
  "caso_id": 42,
  "estado": "finalizado",
  "estado_atencion": "finalizado",
  "solo_lectura": true,
  "datos": null
}
```

Este ejemplo muestra solo las marcas; el JSON real incluye el resto del
informe y las evidencias. `datos` (detalle crudo de SYSCO) es null porque no
se vuelve a consultar: los datos guardados del reclamo van en
`informe.datos_reclamo`. Sin `caso_id`, las marcas son `caso_id: null`,
`estado_atencion: "en_atencion"` y `solo_lectura: false`; `estado` sigue siendo
`existente` o `creado`.

El front debe conservar `caso_id` junto con el código del reclamo, usarlo
también en las consultas de descarga y presentar el histórico en solo lectura,
sin acciones de edición, investigación o cierre. Consultar un histórico no
lo inserta en la cola de memoria, no cambia su estado ni crea otra atención.
Puede consultarse aunque exista otra atención abierta para el mismo código.

Las rutas existentes de lectura y exportación también aceptan `caso_id`:

```http
GET /reclamos/252376/informe?caso_id=42
GET /reclamos/252376/sustentacion?caso_id=42
GET /reclamos/252376/evidencias?caso_id=42
GET /reclamos/252376/evidencias/resumen?caso_id=42
GET /reclamos/252376/evidencias/fotos?codsuc=001&caso_id=42
```

`/informe` devuelve el mismo cuerpo estructurado que antes, con `caso_id`,
`estado_atencion` y `solo_lectura`; `/atencion` añade las evidencias y `estado`.
Para el anexo completo, `/evidencias` mantiene `incluir_resumen=true` por defecto.
Las fotos siguen obteniéndose de SYSCO con la sesión vigente; su caché distingue
el histórico de otras atenciones del mismo código. La recuperación no invoca
al LLM ni vuelve a investigar los medios.

Con `caso_id`, estas lecturas devuelven `404` si el caso no existe, está abierto
o corresponde a otro reclamo; no hay fallback a la atención en memoria ni a
SYSCO. Devuelven `422` si el ID no es un entero positivo y `503` si la
persistencia está deshabilitada. Requieren la misma sesión y llevan
`Cache-Control: no-store`.

El PDF técnico operacional original, eliminado al cerrar la atención, no se
recupera desde SQLite; sí se conservan los datos de su análisis que se hayan
persistido.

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
| GET | `/reclamos/finalizados?usuario=&codigo=&offset=0&limite=50` | Encabezados de casos finalizados en SQLite, ordenados por cierre reciente. Devuelve `reclamos`, `total`, `offset` y `limite`; no carga ni reabre informes. Ver [3.1](#31-encabezados-de-atenciones-finalizadas). |
| GET | `/reclamos/{codreclamo}/atencion?codcliente=&sesion_id=&creado_por=` | **Abre un reclamo en una sola petición**. Sin `caso_id`, devuelve la atención en memoria (`estado: "existente"`) o la crea desde SYSCO (`estado: "creado"`). Con `caso_id`, recupera ese histórico finalizado desde SQLite (`estado: "finalizado"`, `solo_lectura: true`). Incluye informe y evidencias. Ver [3.2](#32-recuperar-el-informe-de-un-caso-finalizado). |
| GET | `/reclamos/{codreclamo}/informe?caso_id=` | Lectura pura del informe completo en memoria o, con `caso_id`, de ese caso finalizado en SQLite. Incluye metadatos, resúmenes, objetivos, decisiones y texto renderizado. `404` si no existe el informe solicitado. |
| GET | `/reclamos/{codreclamo}/sustentacion?caso_id=` | Ensambla el Informe de Sustentación del Régimen de Facturación como estructura tabular. Sin `caso_id` usa la atención abierta; con ID usa el histórico finalizado. Lectura pura; `404` si no existe el informe solicitado. |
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

Todas estas rutas requieren sesión y permiso `administrar_inferencia`.
`GET /modelos/proveedores` incluye Proxy como proveedor y devuelve
`proveedor_default` / `configuracion_version` desde la selección central
(null antes de publicar). Cada externo incluye `credencial_configurada` y
`configuracion_version` de su propia conexión, aunque no esté seleccionado.

- `GET /modelos`: referencia del combo activo y los modelos locales; si no hay
  combo activo, solo devuelve los locales. No rellena modelos desde settings.
- `GET /modelos/proveedor/{id}`: descubre con la conexión guardada de ese
  proveedor. Si falta, avisa para configurarla y no realiza una consulta anónima.
  Un error deja la lista vacía, sin sustituirla por el catálogo estático.
- `POST /modelos/proveedor/{id}`, body `{"api_key":"<clave-de-prueba>"}`:
  vista previa explícita con clave y parámetros de borrador, sin guardarlos.
  Los datos omitidos se completan desde la conexión del mismo proveedor.
- `GET /modelos/creditos?modelo=<id>`: usa la conexión guardada de OpenRouter,
  aunque no esté seleccionado. Sin el parámetro `modelo` reutiliza el modelo
  central únicamente si es de OpenRouter; en otro caso devuelve 422.
  Devuelve 409 si falta la conexión guardada de OpenRouter.

Ninguna de estas rutas utiliza API keys del entorno. Los errores de
descubrimiento no devuelven cuerpos de terceros.

| Método | Ruta | Descripción |
|---|---|---|
| GET | `/modelos/proveedores` | Catálogo de proveedores de inferencia (externos primero, local al final con `disponible`/`motivo` según hardware). Úsalo para poblar el selector de proveedor. |
| GET | `/modelos` | Referencia legada del combo Proxy y modelos locales, cada uno con `tipo`; no usar para el selector de modelos externos consultados. |
| GET / POST | `/modelos/proveedor/{id}` | Opciones de chat consultadas al proveedor, gratuitas o de pago, sin modelo predeterminado ni sustitución estática. |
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
| GET | `/reclamos/{codreclamo}/evidencias/fotos?codsuc=001[&codcliente=…][&refrescar=true]` | Fotos desde SYSCO (`api-externa/ftp/generico/download/read`), incluidas lecturas e inspecciones. Excluye formularios, otros documentos, firmas y copias repetidas. Reduce las imágenes a 1600 px. Consulta alrededor de las fechas de lectura y desde la recepción del reclamo hasta hoy. Los resultados quedan 30 min en memoria. **Exige token** (`Authorization`). |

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

Para `tecnico_operacional`, `datos` entrega el JSON de presentación:

```json
{
  "identificacion": {
    "numero_informe": "3456",
    "codigo_reclamo": "252596",
    "suministro": "3712",
    "fecha_informe": "28/10/2026",
    "titular": "Nombre consignado en el PDF",
    "meses_reclamados": "AGOSTO-2026, SETIEMBRE-2026"
  },
  "campos_formulario": {
    "horario": {"valor": "3:30 A 7:40 - 19:20 A 20:20", "continuo": false},
    "interrupciones": {"valor": false},
    "vpa_existe": {"valor": true},
    "vpa_operativa": {"valor": true}
  }
}
```

También conserva los metadatos del documento, URL de vista previa y evidencias
de cada campo que estén disponibles. Los valores no determinados son `null`.
La identificación corresponde al PDF, no se sustituye por la del reclamo abierto.
La misma representación se usa al recuperar la atención y consultar evidencias.
`texto_extraido` permanece en la entidad interna para el análisis y respaldo;
no se incluye en estas respuestas del informe operacional.
Esta versión solo muestra los campos: todavía no incorpora un endpoint de
corrección ni regenera la interpretación mediante una edición del usuario.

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
| `503` / `502` (LLM) | Proveedor saturado o credencial de inferencia rechazada. | Reintentar o avisar al administrador; no cerrar la sesión SYSCO. |
| `500` | Excepción no controlada. Siempre trae `detail` legible (nunca un stacktrace crudo). | Mostrar el `detail` y loguear para soporte. |

Todas las respuestas de error siguen el formato estándar de FastAPI:
`{ "detail": "mensaje legible" }`.

### 8.1 Compatibilidad al cambiar el modelo de inferencia

La selección global y la conexión guardada de cada proveedor son operaciones
separadas. El contrato de `PUT /admin/inferencia` contiene únicamente:

```json
{
  "proveedor": "openrouter",
  "modelo": "openai/gpt-6-luna-pro",
  "version_esperada": 3
}
```

El identificador del modelo se toma del catálogo consultado y la revisión
esperada de `GET /admin/inferencia`. Cambiar el modelo utiliza la conexión ya
guardada; no actualiza ni vuelve a guardar sus credenciales.

Para permitir que el formulario anterior cambie un modelo, la API también
acepta y retira `api_key: null` y `parametros_proveedor: null` o `{}` antes
de validar la selección. Esos campos vacíos nunca se pasan al método
`ConfiguracionInferenciaService.publicar` ni se presentan en el nuevo esquema.
Otros campos desconocidos siguen rechazándose.

Si se envía una API key con contenido o parámetros no vacíos a esa ruta,
se devuelve 422 con indicación de usar:

```http
PUT /admin/inferencia/proveedores/{proveedor_id}
```

No se ignoran cambios de conexión ni se guarda una credencial implícitamente
al seleccionar el modelo. La validación y guardado de conexiones utilizan la
revisión de ese proveedor; la selección global conserva su revisión propia.
La respuesta de la selección incluye `version_proveedor` como referencia
informativa de la conexión utilizada.


### Carga del panel Resumen y evidencias por paso

- `GET /reclamos/{codreclamo}/evidencias/resumen`: devuelve `codreclamo`,
  `veredicto`, `verificaciones`, `linea_tiempo` y `conclusion` guardados.
  No consulta SYSCO ni ejecuta inferencia. Se consulta al mostrar Resumen.
- `GET /reclamos/{codreclamo}/evidencias?incluir_resumen=false`: recupera los
  datos de medios sin veredicto, verificaciones ni línea de tiempo generales.
- El GET de evidencias sin ese parámetro mantiene la respuesta completa para
  exportaciones y consumidores que necesitan todo el conjunto.
- Abrir una atención ya no precarga los campos generales del Resumen.
- Los streams no incluyen claves comunes: lecturas/facturación envían serie
  e indicadores; inspecciones, su inspección; cortes, saldo y operacional,
  únicamente su entrada en `medios`; fundamentación, su fundamentación.
- Solo el paso `conclusion` actualiza por stream `veredicto`, `verificaciones`
  y `conclusion`. No incluye la línea de tiempo ni repite la fundamentación.
- El cliente fusiona `medios` por identificador y conserva el último resultado
  de conclusión frente a respuestas de consulta anteriores.
