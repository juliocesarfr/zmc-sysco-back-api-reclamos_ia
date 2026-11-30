import logging
import threading

import openai
from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from fastapi.exceptions import RequestValidationError
from fastapi.exception_handlers import request_validation_exception_handler
from app.src.infrastructure.api_rest.inferencia import router as inferencia_router
from app.src.infrastructure.api_rest.proveedores_inferencia import router as proveedores_inferencia_router
from app.src.infrastructure.api_rest.proxy import router as proxy_router
from app.src.infrastructure.api_rest.deps import catalogo_externo, PROVEEDORES_EXTERNOS
from app.src.infrastructure.adapters.persistencia.inicializacion_proxy import inicializar_proxy
from app.src.infrastructure.adapters.persistencia.sqlite_proxy_combo_repository import SqliteProxyComboRepository
from app.src.infrastructure.adapters.persistencia.sqlite_configuracion_proxy_repository import SqliteConfiguracionProxyRepository
from app.src.infrastructure.adapters.persistencia.sqlite_configuracion_inferencia_repository import SqliteConfiguracionInferenciaRepository
from app.src.infrastructure.adapters.persistencia.sqlite_configuracion_proveedor_repository import SqliteConfiguracionProveedorRepository
from app.src.infrastructure.adapters.persistencia.sqlite_inferencia_db import SqliteInferenciaDb
from app.src.infrastructure.adapters.llm.catalogo_seleccion_inferencia_adapter import CatalogoSeleccionInferenciaAdapter
from app.src.infrastructure.security.cifrado_secretos import CifradoSecretos
from app.src.application.services.llm.configuracion_inferencia_service import ConfiguracionInferenciaService
from app.src.application.services.llm.configuracion_proveedor_service import ConfiguracionProveedorService
from app.src.application.services.llm.validacion_credencial_service import ValidacionCredencialService
from app.src.application.services.llm.proxy_combo_service import ProxyComboService
from app.src.infrastructure.adapters.llm.validacion_credenciales.registro import RegistroValidacionCredenciales
from app.src.infrastructure.api_rest.modelos import router as modelos_router
from app.src.infrastructure.api_rest.investigacion import router as investigacion_router
from app.src.infrastructure.api_rest.investigacion_stream import router as investigacion_stream_router
from app.src.infrastructure.api_rest.conciliacion import router as conciliacion_router
from app.src.infrastructure.api_rest.resolucion import router as resolucion_router
from app.src.infrastructure.api_rest.reclamos import router as reclamos_router
from app.src.infrastructure.api_rest.evidencias import router as evidencias_router
from app.src.infrastructure.api_rest.estadisticas import router as estadisticas_router
from app.src.application.services.administracion.estadisticas_service import EstadisticasAtencionesService
from app.src.infrastructure.api_rest.normativa_documentos import router as normativa_documentos_router
from app.src.infrastructure.api_rest.normativa_articulos import router as normativa_articulos_router
from app.src.infrastructure.api_rest.normativa_busqueda import router as normativa_busqueda_router
from app.src.infrastructure.api_rest.normativa_reconstruccion import router as normativa_reconstruccion_router
from app.src.infrastructure.api_rest.persistencia_middleware import PersistenciaCasosMiddleware
from app.src.infrastructure.adapters.persistencia.sqlite_caso_repository import SqliteCasoRepository
from app.src.infrastructure.config.settings import settings
from app.src.application.services.informe.informe_store import informe_store
from app.src.application.services.contexto.constructor import constructor_contexto
from app.src.infrastructure.adapters.skills.skill_file_repository import repositorio_skills
from app.src.application.services.rag.embeddings import precalentar as precalentar_embeddings
from contextlib import asynccontextmanager
from pathlib import Path


logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s | %(levelname)-5s | %(name)s | %(message)s",
    datefmt="%H:%M:%S",
)

# httpx loguea un INFO por cada request saliente (p.ej. el chequeo de versión
# de Qdrant al arrancar). Es ruido, no error: se sube a WARNING.
logging.getLogger("httpx").setLevel(logging.WARNING)

# Por defecto la consola muestra una línea [TIEMPOS] por llamada al LLM y por
# fase (tiempo, tokens reales y cacheados): lo necesario para optimizar. El
# prompt completo y la respuesta cruda ya se guardan en llamadas_llm (yumi.db);
# para verlos también en consola: YUMI_LOG_DETALLE=true.
if settings.yumi_log_detalle:
    for _nombre in ("paso.analisis_medio", "paso.fundamentacion", "paso.objetivos",
                    "paso.conclusion", "paso.conciliacion", "paso.resolucion", "contexto",
                    "tools.llm.openai_compat", "tools.llm.ollama"):
        logging.getLogger(_nombre).setLevel(logging.DEBUG)

_RUTA_DB_POR_DEFECTO = Path(__file__).resolve().parents[2] / "volumes" / "yumi_db" / "yumi.db"


def iniciar_configuracion_inferencia(aplicacion: FastAPI) -> SqliteInferenciaDb:
    """Conecta selección, proveedores y combos sobre una misma base."""
    ruta = settings.yumi_inferencia_db_path.strip() or str(_RUTA_DB_POR_DEFECTO.with_name("inferencia.db"))
    base = SqliteInferenciaDb(ruta)
    try:
        repositorio = SqliteConfiguracionInferenciaRepository(base)
        repositorio_proveedores = SqliteConfiguracionProveedorRepository(base)
        cifrado = CifradoSecretos(settings.yumi_inferencia_clave_cifrado.get_secret_value())
        validacion = ValidacionCredencialService(
            repositorio_proveedores, cifrado,
            RegistroValidacionCredenciales(catalogo_externo().keys()),
        )
        proveedores = ConfiguracionProveedorService(
            repositorio_proveedores, cifrado, validacion,
        )
        repositorio_combos = SqliteProxyComboRepository(base)
        repositorio_proxy = SqliteConfiguracionProxyRepository(base)
        catalogo_seleccion = CatalogoSeleccionInferenciaAdapter(catalogo_externo)
        proxy = ProxyComboService(
            combos=repositorio_combos, configuracion=repositorio_proxy,
            proveedores=proveedores, catalogo=catalogo_seleccion, transacciones=base,
        )
        externos = catalogo_externo()
        inicializar_proxy(
            base, repositorio_combos, repositorio_proxy, repositorio,
            repositorio_proveedores,
            candidatos=tuple(
                (pid, externos[pid].modelos[0])
                for pid in PROVEEDORES_EXTERNOS
                if pid in externos and externos[pid].modelos
            ),
        )
        inferencia = ConfiguracionInferenciaService(
            repositorio=repositorio, proveedores=proveedores,
            catalogo=catalogo_seleccion, transacciones=base, proxy=proxy,
        )
        aplicacion.state.servicio_inferencia = inferencia
        aplicacion.state.servicio_proveedores = proveedores
        aplicacion.state.servicio_validacion_credencial = validacion
        aplicacion.state.servicio_proxy = proxy
    except Exception:
        base.cerrar_conexion()
        raise
    # Los repositorios no son dueños de la conexión compartida. El lifespan
    # recibe la base para cerrarla una sola vez, también si falla el arranque.
    return base

@asynccontextmanager
async def lifespan(_app: FastAPI):
    """Conecta los repositorios y los cierra también si el arranque falla."""
    repo = None
    base_inferencia = iniciar_configuracion_inferencia(_app)
    _app.state.servicio_estadisticas = None
    try:
        skills = repositorio_skills()
        errores_skills = skills.errores()
        logging.getLogger("main").info(
            "Skills: %d cargadas | reemplazos en %s | errores=%d",
            len(skills.todas()), skills.directorio_reemplazos or "(desactivados)", len(errores_skills),
        )
        if settings.yumi_db_path.strip().lower() != "desactivado":
            ruta = settings.yumi_db_path.strip() or str(_RUTA_DB_POR_DEFECTO)
            repo = SqliteCasoRepository(ruta)
            recuperados = informe_store.configurar_persistencia(repo)
            _app.state.servicio_estadisticas = EstadisticasAtencionesService(repo)
            logging.getLogger("main").info(
                "Memoria del caso en %s | atenciones abiertas recuperadas=%d", ruta, recuperados,
            )
        # Sin base de datos no se registran las llamadas (registro=None).
        constructor_contexto.configurar(skills=skills, registro=repo)
        # Sin bloquear el arranque, deja lista la búsqueda normativa configurada:
        # - "indice": carga la base normativa (la importa de los PDFs si está vacía);
        # - "vectorial": carga el modelo de embeddings en Ollama.
        # Así la primera fundamentación no paga esa carga.
        if settings.yumi_busqueda_normativa.strip().lower() == "vectorial":
            threading.Thread(target=precalentar_embeddings, name="precalentar-embeddings",
                             daemon=True).start()
        else:
            from app.src.application.services.normativa.catalogo import catalogo_normativo
            threading.Thread(target=catalogo_normativo, name="cargar-normativa", daemon=True).start()
        yield
    finally:
        try:
            constructor_contexto.configurar(registro=None)
            _app.state.servicio_estadisticas = None
            if repo is not None:
                try:
                    informe_store.persistir_cambios()
                finally:
                    informe_store.configurar_persistencia(None)
                    repo.cerrar_conexion()
        finally:
            del _app.state.servicio_inferencia
            del _app.state.servicio_proveedores
            del _app.state.servicio_validacion_credencial
            del _app.state.servicio_proxy
            base_inferencia.cerrar_conexion()


app = FastAPI(
    title="Asistente Reclamos EMAPA",
    description="API para análisis de reclamos de EMAPA",
    version="1.0.0",
    lifespan=lifespan,
)

app.add_middleware(PersistenciaCasosMiddleware)

app.add_middleware(
    CORSMiddleware,
    allow_origins=[
        "http://localhost:5173",
        "http://127.0.0.1:5173",
        "http://localhost:3000",
        "http://127.0.0.1:3000",
        "http://localhost:4200",
        "http://127.0.0.1:4200",
        "http://localhost:5000",
        "https://yumi.corefk.com",
        "https://asistente-reclamos-emapa.vercel.app",
        "https://asistente-reclamos-emapa-ng.vercel.app",
        "https://comercial.emapasanmartin.com:8443",
        ],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

app.include_router(inferencia_router)
app.include_router(proveedores_inferencia_router)
app.include_router(proxy_router)
app.include_router(modelos_router)
app.include_router(investigacion_router)
app.include_router(investigacion_stream_router)
app.include_router(conciliacion_router)
app.include_router(resolucion_router)
app.include_router(reclamos_router)
app.include_router(evidencias_router)
app.include_router(estadisticas_router)
app.include_router(normativa_documentos_router)
app.include_router(normativa_articulos_router)
app.include_router(normativa_busqueda_router)
app.include_router(normativa_reconstruccion_router)

logger = logging.getLogger("api.main")


def _mensaje_proveedor_externo(exc: openai.APIStatusError) -> str:
    """No reflejar cuerpos de terceros que puedan incluir la API key del servidor."""
    if isinstance(exc, openai.AuthenticationError):
        return "La credencial del proveedor de inferencia fue rechazada."
    if isinstance(exc, openai.RateLimitError):
        return "El proveedor de inferencia alcanzó su límite de uso."
    return f"El proveedor rechazó la solicitud de inferencia (HTTP {exc.status_code})."


@app.exception_handler(RequestValidationError)
async def validacion_request_handler(request: Request, exc: RequestValidationError):
    # Los errores de validación pueden incluir el body original. No devolver
    # API keys cuando falte otro campo o el JSON administrativo sea inválido.
    sensible = request.url.path.startswith(("/admin/inferencia", "/admin/proxy")) or (
        request.method == "POST" and request.url.path.startswith("/modelos/proveedor/")
    )
    if sensible:
        return JSONResponse(status_code=422, content={"detail": [
            {"loc": list(error["loc"]), "msg": error["msg"], "type": error["type"]}
            for error in exc.errors()
        ]}, headers={"Cache-Control": "no-store"})
    return await request_validation_exception_handler(request, exc)


@app.exception_handler(openai.RateLimitError)
async def rate_limit_handler(request: Request, exc: openai.RateLimitError) -> JSONResponse:
    """El proveedor externo (frecuente en modelos ':free' de OpenRouter) está
    saturado. Se distingue del 500 genérico para que el frontend pueda avisar
    "prueba otro modelo" en vez de un error interno opaco."""
    msg = _mensaje_proveedor_externo(exc)
    logger.warning("[LLM] Rate limit del proveedor externo: %s", msg)
    return JSONResponse(
        status_code=503,
        content={"detail": f"El proveedor de inferencia está saturado (límite de uso alcanzado): {msg}"},
    )


@app.exception_handler(openai.AuthenticationError)
async def auth_error_handler(request: Request, exc: openai.AuthenticationError) -> JSONResponse:
    """Un rechazo del proveedor no equivale a una sesión SYSCO vencida."""
    msg = _mensaje_proveedor_externo(exc)
    logger.warning("[LLM] Error de autenticación del proveedor externo: %s", msg)
    return JSONResponse(
        status_code=502,
        content={"detail": f"API key del proveedor de inferencia inválida o sin permisos: {msg}"},
    )


@app.exception_handler(openai.APIStatusError)
async def api_status_error_handler(request: Request, exc: openai.APIStatusError) -> JSONResponse:
    """Cualquier otro error HTTP del proveedor externo (400, 402 sin crédito,
    5xx del propio proveedor, etc.), con el mensaje real en vez de un 500 opaco."""
    msg = _mensaje_proveedor_externo(exc)
    logger.warning("[LLM] Error del proveedor externo (status=%s): %s", exc.status_code, msg)
    return JSONResponse(
        status_code=exc.status_code if 400 <= exc.status_code < 600 else 502,
        content={"detail": f"Error del proveedor de inferencia: {msg}"},
    )


@app.exception_handler(Exception)
async def excepcion_no_controlada_handler(request: Request, exc: Exception) -> JSONResponse:
    """Red de seguridad general: cualquier excepción no controlada debe
    devolver una respuesta CON headers CORS (los maneja FastAPI dentro del
    stack de middlewares) en vez de dejarla escapar y que el navegador la
    reporte como un falso bloqueo CORS."""
    logger.exception("[EXCEPCION NO CONTROLADA] %s %s", request.method, request.url.path)
    return JSONResponse(status_code=500, content={"detail": f"Error interno: {exc}"})
