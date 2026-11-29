import asyncio
import logging
import time
from collections.abc import Mapping

import httpx

from fastapi import APIRouter, Depends, HTTPException, Query, Response
from starlette.concurrency import run_in_threadpool
from app.src.infrastructure.api_rest.deps import (
    catalogo_externo,
    PROVEEDORES_EXTERNOS,
)
from app.src.infrastructure.config.settings import settings
from app.src.application.services.llm.configuracion_inferencia_service import (
    ConfiguracionInferenciaNoDefinida, ConfiguracionInferenciaService,
)
from app.src.application.services.llm.configuracion_proveedor_service import (
    ConfiguracionProveedorNoDefinida, ConfiguracionProveedorService,
)
from app.src.application.services.llm.proxy_combo_service import ProxyComboService
from app.src.infrastructure.api_rest.inferencia_deps import (
    obtener_servicio_inferencia, obtener_servicio_proveedores, obtener_servicio_proxy,
)
from app.src.infrastructure.api_rest.permisos import SesionActual, requerir_admin_inferencia
from app.src.infrastructure.api_rest.schemas.inferencia import DescubrirModelosRequest
from app.src.infrastructure.security.cifrado_secretos import CifradoSecretosNoDisponible
from app.src.infrastructure.adapters.llm.diagnostico_errores import registrar_error_proveedor
from app.src.infrastructure.adapters.llm.parametros_proveedor import base_url_proveedor
from app.src.infrastructure.adapters.llm.validacion_credenciales.registro import metadatos_validacion
from app.src.infrastructure.adapters.llm.ollama_provider_adapter import (
    modelos_chat_instalados,
    es_modelo_de_embeddings,
)
from app.src.infrastructure.adapters.llm.descubrimiento_modelos import (
    descubrir_modelos,
)
from app.src.infrastructure.api_rest.schemas.modelo import (
    ModeloResponse,
    ModelosListResponse,
    ModelosCargadosResponse,
    ModeloAccionRequest,
    ModeloAccionResponse,
    ModeloDisponibleResponse,
    PreciosModeloResponse,
    ModelosProveedorResponse,
    ProveedorResponse,
    ProveedoresListResponse,
)

logger = logging.getLogger("api.modelos")

def _sin_cache(response: Response) -> None:
    response.headers["Cache-Control"] = "no-store"


# Todas estas operaciones pertenecen a la administración de inferencia.
router = APIRouter(
    prefix="/modelos", tags=["modelos"],
    dependencies=[Depends(requerir_admin_inferencia), Depends(_sin_cache)],
)

TOKENS_POR_RECLAMO_DEFAULT = 10_000


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _ollama_online() -> bool:
    """Comprueba si el servidor Ollama local responde."""
    try:
        r = httpx.get(f"{settings.ollama_base_url}/api/tags", timeout=2)
        return r.status_code == 200
    except Exception:
        return False


def _listar_modelos_ollama() -> list[str]:
    """Modelos de CHAT descargados en Ollama (vacío si no responde).

    Excluye los de solo-embeddings: ofrecerlos en el selector del frontend
    garantiza un 400 de Ollama en cuanto el usuario elija uno."""
    return modelos_chat_instalados(settings.ollama_base_url)


def _modelos_cargados_ollama() -> list[str]:
    """Modelos de CHAT actualmente cargados en memoria de Ollama.

    Filtra los de embeddings por el mismo motivo que _listar_modelos_ollama:
    el de embeddings vive cargado para el RAG y no es un modelo elegible."""
    try:
        r = httpx.get(f"{settings.ollama_base_url}/api/ps", timeout=3)
        if r.status_code == 200:
            nombres = [m["name"] for m in r.json().get("models", [])]
            return [n for n in nombres if not es_modelo_de_embeddings(n)]
    except Exception:
        pass
    return []


# ---------------------------------------------------------------------------
# Endpoints
# ---------------------------------------------------------------------------

@router.get("/local/estado")
def estado_local() -> dict:
    """Estado del servidor Ollama local: si responde, qué modelos tiene
    descargados, cuáles están cargados en memoria."""
    online = _ollama_online()
    return {
        "online": online,
        "modelos": _listar_modelos_ollama() if online else [],
        "en_memoria": _modelos_cargados_ollama() if online else [],
        "disponible": online,
        "motivo_no_disponible": None if online else "Ollama no responde",
    }


@router.get("/proveedores", response_model=ProveedoresListResponse)
def proveedores(
    servicio: ConfiguracionInferenciaService = Depends(obtener_servicio_inferencia),
    conexiones: ConfiguracionProveedorService = Depends(obtener_servicio_proveedores),
    admin: SesionActual = Depends(requerir_admin_inferencia),
) -> ProveedoresListResponse:
    """Catálogo de proveedores de inferencia para el frontend.

    Es ESTÁTICO a propósito: no consulta ninguna API externa, así que responde
    al instante. Los modelos de cada proveedor se piden aparte, y solo del que
    el usuario seleccione, con GET /modelos/proveedor/{id}."""
    # Orden visual del catálogo. La prioridad de ejecución pertenece a las
    # tarjetas del combo activo y puede repetir un proveedor varias veces.
    externos_por_id = catalogo_externo()
    try:
        actual = servicio.consultar()
    except ConfiguracionInferenciaNoDefinida:
        actual = None
    guardadas = {c.proveedor_id: c for c in conexiones.listar(permisos=admin.permisos)}
    orden = {pid: i for i, pid in enumerate(PROVEEDORES_EXTERNOS)}
    externos = [
        ProveedorResponse(
            id=p.id, label=p.label, tipo="openai_compat",
            requiere_key=True,
            disponible=p.id == "cloudflare" or bool(p.base_url),
            credencial_configurada=p.id in guardadas,
            configuracion_version=guardadas[p.id].version if p.id in guardadas else None,
            **metadatos_validacion(p.id),
        )
        for p in sorted(externos_por_id.values(), key=lambda p: orden.get(p.id, len(orden)))
    ]

    ollama_ok = _ollama_online()
    local = ProveedorResponse(
        id="local", label="Local (Ollama)", tipo="ollama",
        requiere_key=False,
        modelos=_listar_modelos_ollama() if ollama_ok else [],
        disponible=ollama_ok,
        motivo_no_disponible=None if ollama_ok else "Ollama no responde",
    )

    return ProveedoresListResponse(
        proveedores=[
            ProveedorResponse(id="proxy", label="Proxy", tipo="proxy", requiere_key=False),
            *externos, local,
        ],
        proveedor_default=actual.proveedor if actual else None,
        configuracion_version=actual.version if actual else None,
    )


def _descubrir_modelos(
    proveedor_id: str, api_key: str | None,
    parametros_proveedor: Mapping[str, str] | None = None,
    *, version_proveedor: int | None = None,
) -> ModelosProveedorResponse:
    pid = proveedor_id.strip().lower()
    if pid in ("local", "ollama"):
        return ModelosProveedorResponse(
            proveedor="local",
            modelos=[ModeloDisponibleResponse(id=m, nombre=m, gratuito=True) for m in _listar_modelos_ollama()],
            descubierto=True,
        )
    if pid == "proxy":
        return ModelosProveedorResponse(proveedor="proxy", descubierto=False)
    info = catalogo_externo().get(pid)
    if info is None:
        raise HTTPException(status_code=404, detail="Proveedor desconocido.")
    if not api_key or not api_key.strip():
        return _error_catalogo(
            pid, "configuracion_requerida",
            "Configura y guarda este proveedor antes de consultar sus modelos.",
        )
    modelos: list[ModeloDisponibleResponse] = []
    descubierto = False
    error = None
    codigo_error = None
    try:
        base_url = base_url_proveedor(
            pid, info.base_url, parametros_proveedor if parametros_proveedor is not None else {},
        )
    except ValueError:
        base_url = None
        error = "Revisa y guarda los parámetros de conexión de este proveedor."
        codigo_error = "configuracion_invalida"
    if base_url:
        try:
            # El proveedor decide si su catálogo requiere autenticación.
            # Una respuesta correcta aquí nunca marca la clave como validada.
            modelos = [
                ModeloDisponibleResponse(
                    id=m.id, nombre=m.nombre, gratuito=m.gratuito,
                    precios=PreciosModeloResponse.model_validate(m.precios) if m.precios is not None else None,
                )
                for m in descubrir_modelos(pid, base_url, api_key or "")
            ]
            descubierto, error = True, None
        except Exception as exc:
            registrar_error_proveedor(
                exc, proveedor=pid, operacion="descubrir_modelos", api_key=api_key,
            )
            logger.warning("[MODELOS] Descubrimiento falló para %s", pid)
            codigo_error = "proveedor_no_disponible"
            error = "No se pudo consultar el catálogo de modelos del proveedor. Intenta nuevamente."
            if isinstance(exc, httpx.HTTPStatusError):
                if exc.response.status_code == 401:
                    codigo_error = "credencial_rechazada"
                    error = "El proveedor rechazó la credencial. Revisa y guarda su configuración."
                elif exc.response.status_code == 403:
                    codigo_error = "permisos_insuficientes"
                    error = "La credencial no permite consultar este catálogo. Revisa sus permisos."
                elif exc.response.status_code == 429:
                    codigo_error = "limite_uso"
                    error = "El proveedor alcanzó su límite de consultas. Intenta más tarde."
    return ModelosProveedorResponse(
        proveedor=pid, modelos=modelos, descubierto=descubierto, error=error,
        codigo_error=codigo_error, version_proveedor=version_proveedor,
    )


def _error_catalogo(proveedor: str, codigo: str, mensaje: str) -> ModelosProveedorResponse:
    return ModelosProveedorResponse(
        proveedor=proveedor, descubierto=False, error=mensaje, codigo_error=codigo,
    )


def _normalizar_proveedor_catalogo(proveedor_id: str) -> str:
    pid = proveedor_id.strip().lower()
    if pid not in {"local", "ollama", "proxy"} and pid not in catalogo_externo():
        raise HTTPException(status_code=404, detail="Proveedor desconocido.")
    return pid


@router.get("/proveedor/{proveedor_id}", response_model=ModelosProveedorResponse)
def modelos_de_proveedor(
    proveedor_id: str,
    servicio: ConfiguracionProveedorService = Depends(obtener_servicio_proveedores),
) -> ModelosProveedorResponse:
    """Bandeja del proveedor: siempre usa su conexión guardada, sin selección global."""
    pid = _normalizar_proveedor_catalogo(proveedor_id)
    if pid in {"local", "ollama", "proxy"}:
        return _descubrir_modelos(pid, None)
    try:
        efectiva = servicio.obtener_para_uso(pid)
    except ConfiguracionProveedorNoDefinida:
        return _error_catalogo(
            pid, "configuracion_requerida",
            "Configura y guarda este proveedor antes de consultar sus modelos.",
        )
    except CifradoSecretosNoDisponible as exc:
        raise HTTPException(
            status_code=503, detail=str(exc), headers={"Cache-Control": "no-store"},
        ) from None
    except ValueError:
        return _error_catalogo(
            pid, "configuracion_invalida", "Revisa y guarda la configuración de este proveedor.",
        )
    return _descubrir_modelos(
        pid, efectiva.api_key, efectiva.configuracion.parametros_proveedor,
        version_proveedor=efectiva.configuracion.version,
    )


@router.post("/proveedor/{proveedor_id}", response_model=ModelosProveedorResponse)
def probar_modelos_de_proveedor(
    proveedor_id: str,
    datos: DescubrirModelosRequest,
    servicio: ConfiguracionProveedorService = Depends(obtener_servicio_proveedores),
    admin: SesionActual = Depends(requerir_admin_inferencia),
) -> ModelosProveedorResponse:
    """Vista previa explícita de un borrador; no alimenta la bandeja guardada."""
    pid = _normalizar_proveedor_catalogo(proveedor_id)
    if pid in {"local", "ollama", "proxy"}:
        return _descubrir_modelos(pid, None)
    parametros = datos.parametros_proveedor
    api_key = datos.api_key.get_secret_value().strip() if datos.api_key is not None else None
    if datos.api_key is not None and not api_key:
        raise HTTPException(
            status_code=422, detail="La API key de prueba no puede estar vacía.",
            headers={"Cache-Control": "no-store"},
        )
    if api_key is None:
        try:
            guardada = servicio.obtener_para_uso(pid)
        except ConfiguracionProveedorNoDefinida:
            return _error_catalogo(
                pid, "configuracion_requerida",
                "Ingresa una API key o guarda la configuración de este proveedor.",
            )
        except CifradoSecretosNoDisponible as exc:
            raise HTTPException(
                status_code=503, detail=str(exc), headers={"Cache-Control": "no-store"},
            ) from None
        except ValueError:
            return _error_catalogo(
                pid, "configuracion_invalida", "Revisa y guarda la configuración de este proveedor.",
            )
        api_key = guardada.api_key
        if parametros is None:
            parametros = guardada.configuracion.parametros_proveedor
    elif parametros is None:
        # Una nueva clave puede probarse incluso si el cifrado anterior no sirve.
        guardada_publica = servicio.consultar(pid, permisos=admin.permisos)
        parametros = guardada_publica.parametros_proveedor if guardada_publica else {}
    return _descubrir_modelos(pid, api_key, parametros)


@router.get("", response_model=ModelosListResponse)
def listar(
    servicio: ProxyComboService = Depends(obtener_servicio_proxy),
    admin: SesionActual = Depends(requerir_admin_inferencia),
) -> ModelosListResponse:
    """Referencia del combo activo y modelos locales; no alimenta la bandeja."""
    configuracion = servicio.consultar_configuracion(permisos=admin.permisos)
    externos = list(dict.fromkeys(
        item.modelo_id
        for item in configuracion.combo_activo.items
    )) if configuracion.combo_activo is not None else []
    locales = _listar_modelos_ollama()

    modelos = (
        [ModeloResponse(id=m, tipo="externo") for m in externos]
        + [ModeloResponse(id=m, tipo="local") for m in locales]
    )
    return ModelosListResponse(modelos=modelos)


@router.get("/cargados", response_model=ModelosCargadosResponse)
def cargados() -> ModelosCargadosResponse:
    """Modelos actualmente residentes en memoria de Ollama."""
    return ModelosCargadosResponse(modelos=_modelos_cargados_ollama())


@router.post("/cargar", response_model=ModeloAccionResponse)
def cargar(request: ModeloAccionRequest) -> ModeloAccionResponse:
    """Precarga el modelo en memoria de Ollama sin generar tokens."""
    t_inicio = time.perf_counter()
    try:
        r = httpx.post(
            f"{settings.ollama_base_url}/api/generate",
            json={"model": request.modelo, "keep_alive": "10m"},
            timeout=120,
        )
        ok = r.status_code == 200
        return ModeloAccionResponse(
            modelo=request.modelo,
            ok=ok,
            en_memoria=ok,
            tiempo=time.perf_counter() - t_inicio,
            error=None if ok else r.text,
        )
    except Exception as e:
        return ModeloAccionResponse(
            modelo=request.modelo, ok=False, en_memoria=False,
            tiempo=time.perf_counter() - t_inicio, error=str(e),
        )


@router.post("/descargar", response_model=ModeloAccionResponse)
def descargar(request: ModeloAccionRequest) -> ModeloAccionResponse:
    """Libera el modelo de memoria de Ollama."""
    t_inicio = time.perf_counter()
    try:
        r = httpx.post(
            f"{settings.ollama_base_url}/api/generate",
            json={"model": request.modelo, "keep_alive": "0"},
            timeout=30,
        )
        ok = r.status_code == 200
        return ModeloAccionResponse(
            modelo=request.modelo,
            ok=ok,
            # Descarga exitosa => el modelo ya NO está residente en memoria.
            en_memoria=not ok,
            tiempo=time.perf_counter() - t_inicio,
            error=None if ok else r.text,
        )
    except Exception as e:
        return ModeloAccionResponse(
            modelo=request.modelo, ok=False, en_memoria=True,
            tiempo=time.perf_counter() - t_inicio, error=str(e),
        )


@router.get("/creditos")
async def creditos_disponibles(
    modelo: str | None = None,
    tokens_por_reclamo: int = Query(TOKENS_POR_RECLAMO_DEFAULT, ge=1),
    conexiones: ConfiguracionProveedorService = Depends(obtener_servicio_proveedores),
    servicio: ConfiguracionInferenciaService = Depends(obtener_servicio_inferencia),
) -> dict:
    """Créditos de la conexión guardada de OpenRouter, esté o no seleccionada."""
    try:
        conexion = await run_in_threadpool(conexiones.obtener_para_uso, "openrouter")
    except ConfiguracionProveedorNoDefinida as exc:
        raise HTTPException(
            status_code=409, detail=str(exc), headers={"Cache-Control": "no-store"},
        ) from None
    except CifradoSecretosNoDisponible as exc:
        raise HTTPException(
            status_code=503, detail=str(exc), headers={"Cache-Control": "no-store"},
        ) from None
    except ValueError:
        raise HTTPException(
            status_code=409, detail="Revisa la configuración guardada de OpenRouter.",
            headers={"Cache-Control": "no-store"},
        ) from None
    api_key = conexion.api_key
    if modelo is None:
        try:
            actual = await run_in_threadpool(servicio.consultar)
        except ConfiguracionInferenciaNoDefinida:
            actual = None
        modelo = actual.modelo if actual and actual.proveedor == "openrouter" else None
    if not modelo or not modelo.strip():
        raise HTTPException(
            status_code=422, detail="Indica un modelo de OpenRouter para estimar el consumo.",
            headers={"Cache-Control": "no-store"},
        ) from None
    modelo = modelo.strip()

    def _consultar_creditos():
        try:
            r = httpx.get(
                "https://openrouter.ai/api/v1/credits",
                headers={"Authorization": f"Bearer {api_key}"},
                timeout=10,
            )
            if r.status_code == 200:
                data = r.json().get("data", {})
                total = data.get("total_credits", 0)
                usage = data.get("total_usage", 0)
                return {"total_credits": total, "total_usage": usage, "restante_usd": total - usage}
        except Exception:
            pass
        return None

    def _precio_modelo(model_id: str):
        try:
            r = httpx.get("https://openrouter.ai/api/v1/models", timeout=10)
            if r.status_code == 200:
                for m in r.json().get("data", []):
                    if m.get("id") == model_id:
                        pricing = m.get("pricing", {})
                        return {
                            "precio_input_por_millon_usd": float(pricing.get("prompt", 0)) * 1_000_000,
                            "precio_output_por_millon_usd": float(pricing.get("completion", 0)) * 1_000_000,
                        }
        except Exception:
            pass
        return None

    creditos, precio = await asyncio.gather(
        run_in_threadpool(_consultar_creditos),
        run_in_threadpool(_precio_modelo, modelo),
    )

    if creditos is None:
        raise HTTPException(
            status_code=502,
            detail="No se pudo consultar el crédito de OpenRouter (falta API key o falló la conexión).",
        )
    if precio is None:
        raise HTTPException(
            status_code=404,
            detail=f"No se encontró el modelo '{modelo}' en el catálogo de OpenRouter.",
        )

    dinero_restante = creditos["restante_usd"]
    precio_prompt = precio["precio_input_por_millon_usd"]
    precio_completion = precio["precio_output_por_millon_usd"]
    precio_promedio_por_millon = (precio_prompt + precio_completion) / 2
    precio_promedio_por_token = precio_promedio_por_millon / 1_000_000

    tokens_disponibles = (
        dinero_restante / precio_promedio_por_token
        if precio_promedio_por_token > 0
        else None
    )
    reclamos_estimados = (
        int(tokens_disponibles / tokens_por_reclamo)
        if tokens_disponibles is not None and tokens_por_reclamo > 0
        else None
    )

    return {
        "modelo": modelo,
        "dinero_restante_usd": dinero_restante,
        "total_credits_usd": creditos["total_credits"],
        "total_usage_usd": creditos["total_usage"],
        "precio_input_por_millon_usd": precio_prompt,
        "precio_output_por_millon_usd": precio_completion,
        "precio_promedio_por_millon_usd": precio_promedio_por_millon,
        "tokens_disponibles": int(tokens_disponibles) if tokens_disponibles is not None else None,
        "tokens_por_reclamo": tokens_por_reclamo,
        "reclamos_estimados": reclamos_estimados,
    }
