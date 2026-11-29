"""Consulta de sesión y administración de la selección central de inferencia."""

from fastapi import APIRouter, Depends, HTTPException, Response

from app.src.application.ports.configuracion_inferencia_port import ConflictoConfiguracionInferencia
from app.src.application.services.llm.configuracion_inferencia_service import (
    AdministracionInferenciaNoPermitida,
    ConfiguracionInferenciaNoDefinida,
    ConfiguracionInferenciaService,
)
from app.src.application.services.llm.validacion_credencial_service import (
    ValidacionCredencialNoDisponible, ValidacionCredencialService,
)
from app.src.application.services.llm.proxy_combo_service import (
    ComboProxyNoEncontrado, ConfiguracionProxyNoDefinida,
)
from app.src.application.ports.configuracion_proveedor_port import ConflictoConfiguracionProveedor
from app.src.application.services.llm.configuracion_proveedor_service import ConfiguracionProveedorNoDefinida
from app.src.infrastructure.api_rest.inferencia_deps import (
    obtener_servicio_inferencia, obtener_servicio_validacion_credencial,
)
from app.src.infrastructure.api_rest.permisos import (
    SesionActual, obtener_sesion_actual, requerir_admin_inferencia,
)
from app.src.infrastructure.api_rest.schemas.inferencia import (
    ConfiguracionInferenciaResponse, PublicarInferenciaRequest, SesionActualResponse,
    ValidarCredencialRequest, ValidacionCredencialResponse,
)
from app.src.infrastructure.security.cifrado_secretos import CifradoSecretosNoDisponible


router = APIRouter(tags=["inferencia"])


def _error_http(status: int, detalle: str) -> HTTPException:
    return HTTPException(status_code=status, detail=detalle, headers={"Cache-Control": "no-store"})


def _sin_cache(response: Response) -> None:
    response.headers["Cache-Control"] = "no-store"


@router.get("/sesion/me", response_model=SesionActualResponse)
async def mi_sesion(
    response: Response,
    sesion: SesionActual = Depends(obtener_sesion_actual),
) -> SesionActualResponse:
    _sin_cache(response)
    return SesionActualResponse(
        usuario_id=sesion.usuario_id, empresa_id=sesion.empresa_id,
        permisos=sorted(sesion.permisos),
    )


@router.get("/inferencia/configuracion", response_model=ConfiguracionInferenciaResponse)
def consultar_configuracion(
    response: Response,
    _sesion: SesionActual = Depends(obtener_sesion_actual),
    servicio: ConfiguracionInferenciaService = Depends(obtener_servicio_inferencia),
):
    _sin_cache(response)
    try:
        return servicio.consultar()
    except ConfiguracionInferenciaNoDefinida as exc:
        raise _error_http(404, str(exc)) from None
    except (ConfiguracionProveedorNoDefinida, ConfiguracionProxyNoDefinida, ComboProxyNoEncontrado) as exc:
        raise _error_http(503, str(exc)) from None


@router.get("/admin/inferencia", response_model=ConfiguracionInferenciaResponse)
def consultar_administracion(
    response: Response,
    _admin: SesionActual = Depends(requerir_admin_inferencia),
    servicio: ConfiguracionInferenciaService = Depends(obtener_servicio_inferencia),
):
    return consultar_configuracion(response, _admin, servicio)


@router.post("/admin/inferencia/validar-credencial", response_model=ValidacionCredencialResponse)
def validar_credencial(
    datos: ValidarCredencialRequest,
    response: Response,
    admin: SesionActual = Depends(requerir_admin_inferencia),
    servicio: ValidacionCredencialService = Depends(obtener_servicio_validacion_credencial),
):
    """Comprueba un borrador o la credencial guardada sin publicar cambios."""
    _sin_cache(response)
    try:
        return servicio.validar(
            proveedor=datos.proveedor, permisos=admin.permisos,
            api_key=datos.api_key.get_secret_value() if datos.api_key is not None else None,
            parametros_proveedor=datos.parametros_proveedor,
            version_esperada=datos.version_esperada,
        )
    except AdministracionInferenciaNoPermitida as exc:
        raise _error_http(403, str(exc)) from None
    except ConflictoConfiguracionProveedor as exc:
        raise _error_http(409, str(exc)) from None
    except (CifradoSecretosNoDisponible, ValidacionCredencialNoDisponible) as exc:
        raise _error_http(503, str(exc)) from None
    except ValueError as exc:
        raise _error_http(422, str(exc)) from None


@router.put("/admin/inferencia", response_model=ConfiguracionInferenciaResponse)
def publicar_configuracion(
    datos: PublicarInferenciaRequest,
    response: Response,
    admin: SesionActual = Depends(requerir_admin_inferencia),
    servicio: ConfiguracionInferenciaService = Depends(obtener_servicio_inferencia),
):
    _sin_cache(response)
    try:
        return servicio.publicar(
            proveedor=datos.proveedor, modelo=datos.modelo,
            version_esperada=datos.version_esperada,
            actualizado_por=f"{admin.empresa_id}:{admin.usuario_id}", permisos=admin.permisos,
        )
    except AdministracionInferenciaNoPermitida as exc:
        raise _error_http(403, str(exc)) from None
    except ConflictoConfiguracionInferencia as exc:
        raise _error_http(409, str(exc)) from None
    except (ConfiguracionProveedorNoDefinida, ConfiguracionProxyNoDefinida, ComboProxyNoEncontrado) as exc:
        raise _error_http(409, str(exc)) from None
    except CifradoSecretosNoDisponible as exc:
        raise _error_http(503, str(exc)) from None
    except ValueError as exc:
        raise _error_http(422, str(exc)) from None
