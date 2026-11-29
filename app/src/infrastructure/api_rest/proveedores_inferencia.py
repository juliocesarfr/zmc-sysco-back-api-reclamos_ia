"""Administración de conexiones independientes de la selección global."""

from fastapi import APIRouter, Depends, HTTPException, Response
from fastapi.responses import JSONResponse

from app.src.application.ports.configuracion_proveedor_port import ConflictoConfiguracionProveedor
from app.src.application.services.llm.configuracion_proveedor_service import ConfiguracionProveedorService
from app.src.application.services.llm.permisos_inferencia import AdministracionInferenciaNoPermitida
from app.src.application.services.llm.validacion_credencial_service import (
    CredencialInferenciaNoValidada, ValidacionCredencialNoDisponible,
)
from app.src.core.model.validacion_credencial import EstadoValidacionCredencial
from app.src.infrastructure.api_rest.deps import catalogo_externo
from app.src.infrastructure.api_rest.inferencia_deps import obtener_servicio_proveedores
from app.src.infrastructure.api_rest.permisos import SesionActual, requerir_admin_inferencia
from app.src.infrastructure.api_rest.schemas.inferencia import (
    ConfiguracionProveedorResponse, GuardarProveedorRequest, ValidacionCredencialResponse,
)
from app.src.infrastructure.security.cifrado_secretos import CifradoSecretosNoDisponible


def _sin_cache(response: Response) -> None:
    response.headers["Cache-Control"] = "no-store"


router = APIRouter(
    prefix="/admin/inferencia/proveedores", tags=["inferencia"],
    dependencies=[Depends(requerir_admin_inferencia), Depends(_sin_cache)],
)


def _error_http(status: int, detalle: str) -> HTTPException:
    return HTTPException(status_code=status, detail=detalle, headers={"Cache-Control": "no-store"})


def _proveedor_externo(proveedor_id: str) -> str:
    pid = proveedor_id.strip().lower()
    if pid not in catalogo_externo():
        raise _error_http(404, "Proveedor externo desconocido.")
    return pid


@router.get("", response_model=list[ConfiguracionProveedorResponse])
def listar_configuraciones(
    admin: SesionActual = Depends(requerir_admin_inferencia),
    servicio: ConfiguracionProveedorService = Depends(obtener_servicio_proveedores),
):
    """Devuelve únicamente conexiones guardadas, sin claves ni cifrados."""
    return servicio.listar(permisos=admin.permisos)


@router.get("/{proveedor_id}", response_model=ConfiguracionProveedorResponse)
def consultar_configuracion(
    proveedor_id: str,
    admin: SesionActual = Depends(requerir_admin_inferencia),
    servicio: ConfiguracionProveedorService = Depends(obtener_servicio_proveedores),
):
    pid = _proveedor_externo(proveedor_id)
    configuracion = servicio.consultar(pid, permisos=admin.permisos)
    if configuracion is None:
        raise _error_http(404, "Este proveedor aún no tiene configuración guardada.")
    return configuracion


@router.put("/{proveedor_id}", response_model=ConfiguracionProveedorResponse)
def guardar_configuracion(
    proveedor_id: str,
    datos: GuardarProveedorRequest,
    admin: SesionActual = Depends(requerir_admin_inferencia),
    servicio: ConfiguracionProveedorService = Depends(obtener_servicio_proveedores),
):
    """Valida y guarda la conexión; no cambia el proveedor/modelo global."""
    pid = _proveedor_externo(proveedor_id)
    try:
        return servicio.guardar(
            proveedor_id=pid,
            api_key=datos.api_key.get_secret_value() if datos.api_key is not None else None,
            parametros_proveedor=datos.parametros_proveedor,
            version_esperada=datos.version_esperada,
            actualizado_por=f"{admin.empresa_id}:{admin.usuario_id}", permisos=admin.permisos,
        )
    except AdministracionInferenciaNoPermitida as exc:
        raise _error_http(403, str(exc)) from None
    except ConflictoConfiguracionProveedor as exc:
        raise _error_http(409, str(exc)) from None
    except CredencialInferenciaNoValidada as exc:
        status = 503 if exc.resultado.estado is EstadoValidacionCredencial.NO_COMPROBADA else 422
        return JSONResponse(
            status_code=status, headers={"Cache-Control": "no-store"},
            content={
                "detail": str(exc),
                "validacion": ValidacionCredencialResponse.model_validate(exc.resultado).model_dump(mode="json"),
            },
        )
    except (CifradoSecretosNoDisponible, ValidacionCredencialNoDisponible) as exc:
        raise _error_http(503, str(exc)) from None
    except ValueError as exc:
        raise _error_http(422, str(exc)) from None
