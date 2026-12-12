"""Dependencias comunes para los endpoints REST."""

import logging
from typing import NamedTuple

from fastapi import Depends, Request, HTTPException

from app.src.core.model.caso import LlaveCaso
from app.src.infrastructure.adapters.emapa_http_adapter import crear_adaptador_emapa, emapa_token_ctx
from app.src.infrastructure.api_rest.eps import eps_actual
from app.src.infrastructure.config.registro_eps import eps_ctx, obtener_registro
from app.src.infrastructure.config.llm_context import set_llm_ctx
from app.src.application.services.informe.informe_store import informe_store
from app.src.application.services.llm.llm_router_service import LlmRouterService
from app.src.infrastructure.adapters.llm.model_catalog_adapter import ModelCatalogAdapter
from app.src.infrastructure.adapters.llm.openai_provider_adapter import OpenAiCompatProviderAdapter
from app.src.infrastructure.adapters.llm.parametros_proveedor import base_url_proveedor
from app.src.infrastructure.adapters.llm.ollama_provider_adapter import (
    OllamaProviderAdapter,

)
from app.src.infrastructure.config.settings import settings
from app.src.application.services.llm.configuracion_inferencia_service import ConfiguracionInferenciaEfectiva
from app.src.application.services.llm.proxy_combo_service import ProxyEfectivo
from app.src.infrastructure.api_rest.inferencia_deps import obtener_inferencia_efectiva
from app.src.infrastructure.api_rest.sesion import requerir_sesion_emapa

logger = logging.getLogger("api.deps")

# Orden visual del catálogo y referencia para importar el combo anterior una
# sola vez. La ejecución del Proxy respeta las tarjetas guardadas en SQLite.
PROVEEDORES_EXTERNOS = ["openrouter", "groq", "cloudflare", "mistral", "opencode", "plugsky", "githubmodels", "gemini", "deepseek", "siliconflow", "cerebras"]

# Proveedor de inferencia LOCAL. Es un modo aparte: al elegirlo no hay proxy
# posible, solo cambian los modelos disponibles dentro del propio Ollama.
PROVEEDOR_LOCAL = "local"


class ProveedorExterno(NamedTuple):
    id: str
    label: str
    base_url: str
    modelos: list[str]


def catalogo_externo() -> dict[str, ProveedorExterno]:
    """Metadatos de proveedores y modelos de la configuración anterior.

    Los modelos de referencia solo se usan en la importación inicial. El
    catálogo de la bandeja se consulta en vivo y el Proxy ejecuta su combo
    guardado, sin usar estas listas para rellenar modelos ausentes.
    """
    return {
        p.id: p
        for p in (
            ProveedorExterno("openrouter", "OpenRouter",
                             settings.openrouter_base_url,
                             _csv(settings.openrouter_models)),
            
            ProveedorExterno("groq", "Groq",
                             settings.groq_base_url,
                             _csv(settings.groq_models)),
            
            ProveedorExterno("cloudflare", "Cloudflare Workers AI",
                             "",
                             _csv(settings.cloudflare_models)),

            ProveedorExterno("gemini", "Gemini",
                             settings.gemini_base_url,
                             _csv(settings.gemini_models)),

            ProveedorExterno("mistral", "Mistral",
                             settings.mistral_base_url,
                             _csv(settings.mistral_models)),

            ProveedorExterno("plugsky", "Plugsky",
                             settings.plugsky_base_url,
                             _csv(settings.plugsky_models)),

            ProveedorExterno("githubmodels", "GitHub Models",
                             settings.githubmodels_base_url,
                             _csv(settings.githubmodels_models)),

            ProveedorExterno("opencode", "OpenCode Zen",
                             settings.opencode_base_url,
                             _csv(settings.opencode_models)),
            

           
            ProveedorExterno("siliconflow", "SiliconFlow",
                             settings.siliconflow_base_url,
                             _csv(settings.siliconflow_models)),

             ProveedorExterno("deepseek", "DeepSeek",
                             settings.deepseek_base_url,
                             _csv(settings.deepseek_models)),

            ProveedorExterno("cerebras", "Cerebras",
                             settings.cerebras_base_url,
                             _csv(settings.cerebras_models)),
        )
    }


def _csv(valor: str) -> list[str]:
    """Lista de modelos desde el CSV de settings, sin vacíos."""
    return [m.strip() for m in valor.split(",") if m.strip()]


def _construir_proxy(proxy: ProxyEfectivo):
    """Construye adaptadores con la copia de conexiones capturada por petición."""
    externos = catalogo_externo()
    mapa: dict[str, list[str]] = {}
    for item in proxy.combo.items:
        mapa.setdefault(item.proveedor_id, []).append(item.modelo_id)
    orden = list(mapa)
    providers = {}
    for pid in orden:
        info = externos.get(pid)
        if info is None:
            logger.warning("[LLM] Proxy omite %s: el proveedor ya no está registrado.", pid)
            continue
        conexion = proxy.proveedores[pid]
        try:
            base_url = base_url_proveedor(
                pid, info.base_url, conexion.configuracion.parametros_proveedor,
            )
        except ValueError:
            logger.warning("[LLM] Proxy omite %s: revisa sus parámetros guardados.", pid)
            continue
        providers[pid] = OpenAiCompatProviderAdapter(base_url, conexion.api_key, provider_id=pid)
    if not providers:
        raise HTTPException(
            status_code=503,
            detail="El combo activo no tiene conexiones utilizables. Revisa la configuración de sus proveedores.",
            headers={"Cache-Control": "no-store"},
        )
    return orden, mapa, providers


async def get_llm_router(
    efectiva: ConfiguracionInferenciaEfectiva = Depends(obtener_inferencia_efectiva),
    _token: str = Depends(requerir_sesion_emapa),
) -> LlmRouterService:
    """Construye el router con una copia de la selección central, nunca headers."""
    configuracion = efectiva.configuracion
    set_llm_ctx(configuracion)
    externos = catalogo_externo()
    if configuracion.es_proxy:
        if efectiva.proxy is None:
            raise HTTPException(
                status_code=503, detail="Guarda y activa un combo antes de utilizar el Proxy.",
                headers={"Cache-Control": "no-store"},
            )
        orden, mapa, providers = _construir_proxy(efectiva.proxy)
    elif configuracion.es_local:
        orden = [PROVEEDOR_LOCAL]
        mapa = {PROVEEDOR_LOCAL: [configuracion.modelo]}
        providers = {
            PROVEEDOR_LOCAL: OllamaProviderAdapter(
                settings.ollama_base_url, settings.ollama_requiere_gpu, settings.ollama_min_ram_gb,
            ),
        }
    else:
        info = externos.get(configuracion.proveedor)
        if info is None:
            raise HTTPException(status_code=503, detail="El proveedor configurado no está disponible en este servidor.")
        try:
            base_url = base_url_proveedor(
                info.id, info.base_url, efectiva.parametros_proveedor,
            )
        except ValueError:
            raise HTTPException(
                status_code=503,
                detail="La configuración del proveedor requiere actualizar sus parámetros de conexión.",
            ) from None
        if not efectiva.api_key:
            raise HTTPException(status_code=503, detail="El proveedor configurado no tiene una credencial administrada.")
        orden = [info.id]
        mapa = {info.id: [configuracion.modelo]}
        providers = {
            info.id: OpenAiCompatProviderAdapter(base_url, efectiva.api_key, provider_id=info.id),
        }
    logger.info(
        "[LLM] proveedor=%s | modelo=%s | configuracion_version=%d | combo=%s | revision_combo=%s",
        configuracion.proveedor, configuracion.modelo or "(proxy)", configuracion.version,
        efectiva.proxy.combo.id if efectiva.proxy is not None else None,
        efectiva.proxy.combo.revision if efectiva.proxy is not None else None,
    )
    return LlmRouterService(
        ModelCatalogAdapter(mapa), providers, orden_proveedores=orden, configuracion=configuracion,
        combo_proxy=efectiva.proxy.combo if efectiva.proxy is not None else None,
    )


async def usar_config_llm(request: Request) -> None:
    """Limpia el contexto de auditoría sin leer preferencias ni claves del cliente.

    Se conserva como dependencia de los routers existentes. Las lecturas y
    ediciones sin inferencia no necesitan una configuración publicada.
    """
    set_llm_ctx(None)


async def usar_token_emapa(request: Request) -> None:
    """Fija, para la petición en curso, el token de EMAPA tomado del header
    ``Authorization``. Si la petición no trae token, no se fija nada y las
    consultas a EMAPA usan el token de ``.env`` (settings.emapa_access_token).

    Acepta tanto ``Authorization: Bearer <token>`` como el token "pelado".

    IMPORTANTE: esta dependencia debe ser ``async def`` para que se ejecute
    en el mismo event-loop que el endpoint y los cambios al ContextVar
    sean visibles en toda la cadena de llamadas.
    """
    auth = request.headers.get("Authorization")
    logger.debug("[AUTH] Header Authorization presente: %s", bool(auth))
    if not auth or not auth.strip():
        logger.info("[AUTH] Petición sin token; se usará el token de .env")
        return

    auth = auth.strip()
    token = auth[7:].strip() if auth[:7].lower() == "bearer " else auth
    logger.debug("[AUTH] Token de EMAPA recibido para la petición")
    crear_adaptador_emapa().set_token(token)


async def requerir_token_emapa(request: Request) -> str:
    """Como ``usar_token_emapa`` pero OBLIGATORIO: si la petición no trae token
    responde 401. Se usa en la búsqueda del reclamo, que es el punto de entrada
    del flujo y con cuyo token se harán los pasos siguientes.

    Devuelve el token para que el endpoint lo guarde asociado al reclamo.
    """
    await usar_token_emapa(request)  # idempotente: fija el ContextVar si vino
    token = emapa_token_ctx.get()
    if not token:
        raise HTTPException(
            status_code=401,
            detail="Falta el token de sesión en el header Authorization.",
        )
    return token


async def asegurar_token_emapa(llave: LlaveCaso) -> None:
    """Garantiza que haya token para las consultas a EMAPA de este caso.

    Si la petición trajo token (ContextVar ya fijado por ``usar_token_emapa``),
    se respeta. Si no, se recupera el token guardado al buscar el reclamo, pero
    solo si es de la misma EPS de la petición; se fija también esa EPS para que
    el token viaje a su propio SYSCO. Si no hay, las consultas usarán el token
    de ``.env`` (solo con una EPS).
    """
    if emapa_token_ctx.get():
        return
    guardado = informe_store.obtener_token(llave)
    if guardado is None:
        logger.debug("[AUTH] Sin token guardado para reclamo %s; se usará .env", llave.codreclamo)
        return
    if guardado.eps_codigo != eps_actual().codigo:
        logger.warning("[AUTH] El token guardado del reclamo %s es de otra EPS; no se reutiliza", llave.codreclamo)
        return
    eps_guardada = obtener_registro().buscar_por_codigo(guardado.eps_codigo)
    if eps_guardada is None:
        logger.warning("[AUTH] La EPS %s del token guardado ya no está registrada", guardado.eps_codigo)
        return
    eps_ctx.set(eps_guardada)
    crear_adaptador_emapa().set_token(guardado.token)
    logger.debug("[AUTH] Token recuperado del store para reclamo %s", llave.codreclamo)
