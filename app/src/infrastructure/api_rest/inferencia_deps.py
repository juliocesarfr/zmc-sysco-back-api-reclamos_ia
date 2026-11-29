"""Acceso al servicio central y copia efectiva por petición."""

from fastapi import Depends, HTTPException, Request
from starlette.concurrency import run_in_threadpool

from app.src.application.services.llm.configuracion_inferencia_service import (
    ConfiguracionInferenciaEfectiva,
    ConfiguracionInferenciaNoDefinida,
    ConfiguracionInferenciaService,
)
from app.src.application.services.llm.configuracion_proveedor_service import (
    ConfiguracionProveedorNoDefinida, ConfiguracionProveedorService,
)
from app.src.application.services.llm.proxy_combo_service import (
    ComboProxyNoEncontrado, ConfiguracionProxyNoDefinida, ProxyComboService,
)
from app.src.infrastructure.security.cifrado_secretos import CifradoSecretosNoDisponible
from app.src.application.services.llm.validacion_credencial_service import ValidacionCredencialService


async def obtener_servicio_inferencia(request: Request) -> ConfiguracionInferenciaService:
    servicio = getattr(request.app.state, "servicio_inferencia", None)
    if servicio is None:
        raise HTTPException(status_code=503, detail="El servicio de configuración de inferencia no está iniciado.")
    return servicio


async def obtener_servicio_proveedores(request: Request) -> ConfiguracionProveedorService:
    servicio = getattr(request.app.state, "servicio_proveedores", None)
    if servicio is None:
        raise HTTPException(
            status_code=503, detail="El servicio de configuración de proveedores no está iniciado.",
            headers={"Cache-Control": "no-store"},
        )
    return servicio


async def obtener_servicio_proxy(request: Request) -> ProxyComboService:
    servicio = getattr(request.app.state, "servicio_proxy", None)
    if servicio is None:
        raise HTTPException(
            status_code=503, detail="El servicio de configuración del Proxy no está iniciado.",
            headers={"Cache-Control": "no-store"},
        )
    return servicio


async def obtener_servicio_validacion_credencial(request: Request) -> ValidacionCredencialService:
    servicio = getattr(request.app.state, "servicio_validacion_credencial", None)
    if servicio is None:
        raise HTTPException(
            status_code=503, detail="El servicio de validación de credenciales no está iniciado.",
            headers={"Cache-Control": "no-store"},
        )
    return servicio


async def obtener_inferencia_efectiva(
    servicio: ConfiguracionInferenciaService = Depends(obtener_servicio_inferencia),
) -> ConfiguracionInferenciaEfectiva:
    # FastAPI reutiliza esta dependencia dentro de una petición. El router
    # conserva la copia aunque otro administrador publique después.
    try:
        return await run_in_threadpool(servicio.obtener_para_inferencia)
    except (
        ConfiguracionInferenciaNoDefinida, ConfiguracionProveedorNoDefinida,
        ConfiguracionProxyNoDefinida, ComboProxyNoEncontrado, CifradoSecretosNoDisponible,
    ) as exc:
        raise HTTPException(
            status_code=503, detail=str(exc), headers={"Cache-Control": "no-store"},
        ) from None
    except ValueError:
        raise HTTPException(
            status_code=503, detail="La conexión guardada del proveedor requiere configuración.",
            headers={"Cache-Control": "no-store"},
        ) from None
