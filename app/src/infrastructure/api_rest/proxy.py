"""Administración del Proxy y combos con permiso de administrar inferencia."""

import sqlite3
from contextlib import contextmanager

from fastapi import APIRouter, Depends, HTTPException, Query, Response

from app.src.application.services.llm.configuracion_proveedor_service import ConfiguracionProveedorNoDefinida
from app.src.application.services.llm.permisos_inferencia import AdministracionInferenciaNoPermitida
from app.src.application.services.llm.proxy_combo_service import (
    ComboProxyNoEncontrado, ConfiguracionProxyNoDefinida, ProxyComboService,
)
from app.src.core.model.configuracion_proxy import ConflictoConfiguracionProxy
from app.src.core.model.proxy_combo import ComboProxyActivoNoEditable, ConflictoComboProxy
from app.src.infrastructure.api_rest.inferencia_deps import obtener_servicio_proxy
from app.src.infrastructure.api_rest.permisos import SesionActual, requerir_admin_inferencia
from app.src.infrastructure.api_rest.schemas.proxy import (
    ActivarComboRequest, ComboProxyResponse, ConfiguracionProxyResponse,
    CrearComboRequest, GuardarComboRequest,
)
from app.src.infrastructure.security.cifrado_secretos import CifradoSecretosNoDisponible


def _sin_cache(response: Response) -> None:
    response.headers["Cache-Control"] = "no-store"


router = APIRouter(
    prefix="/admin/proxy", tags=["proxy"],
    dependencies=[Depends(requerir_admin_inferencia), Depends(_sin_cache)],
)


def _error_http(status: int, detalle: str) -> HTTPException:
    return HTTPException(status_code=status, detail=detalle, headers={"Cache-Control": "no-store"})


@contextmanager
def _traducir_errores():
    try:
        yield
    except AdministracionInferenciaNoPermitida as exc:
        raise _error_http(403, str(exc)) from None
    except ComboProxyNoEncontrado as exc:
        raise _error_http(404, str(exc)) from None
    except (ConflictoComboProxy, ConflictoConfiguracionProxy, ComboProxyActivoNoEditable) as exc:
        raise _error_http(409, str(exc)) from None
    except (ConfiguracionProveedorNoDefinida, ConfiguracionProxyNoDefinida) as exc:
        raise _error_http(409, str(exc)) from None
    except CifradoSecretosNoDisponible as exc:
        raise _error_http(503, str(exc)) from None
    except ValueError as exc:
        raise _error_http(422, str(exc)) from None
    except sqlite3.DatabaseError:
        raise _error_http(503, "No se pudo acceder a la configuración del Proxy. Intenta nuevamente.") from None


@router.get("", response_model=ConfiguracionProxyResponse)
def consultar_proxy(
    admin: SesionActual = Depends(requerir_admin_inferencia),
    servicio: ProxyComboService = Depends(obtener_servicio_proxy),
):
    with _traducir_errores():
        return servicio.consultar_configuracion(permisos=admin.permisos)


@router.get("/combos", response_model=list[ComboProxyResponse])
def listar_combos(
    admin: SesionActual = Depends(requerir_admin_inferencia),
    servicio: ProxyComboService = Depends(obtener_servicio_proxy),
):
    with _traducir_errores():
        return servicio.listar(permisos=admin.permisos)


@router.post("/combos", response_model=ComboProxyResponse, status_code=201)
def crear_combo(
    datos: CrearComboRequest,
    admin: SesionActual = Depends(requerir_admin_inferencia),
    servicio: ProxyComboService = Depends(obtener_servicio_proxy),
):
    with _traducir_errores():
        return servicio.crear(
            nombre=datos.nombre, items=tuple(
                item.a_dominio(posicion) for posicion, item in enumerate(datos.items)
            ),
            actualizado_por=f"{admin.empresa_id}:{admin.usuario_id}", permisos=admin.permisos,
        )


@router.get("/combos/{combo_id}", response_model=ComboProxyResponse)
def consultar_combo(
    combo_id: str,
    admin: SesionActual = Depends(requerir_admin_inferencia),
    servicio: ProxyComboService = Depends(obtener_servicio_proxy),
):
    with _traducir_errores():
        return servicio.consultar(combo_id, permisos=admin.permisos)


@router.put("/combos/{combo_id}", response_model=ComboProxyResponse)
def guardar_combo(
    combo_id: str,
    datos: GuardarComboRequest,
    admin: SesionActual = Depends(requerir_admin_inferencia),
    servicio: ProxyComboService = Depends(obtener_servicio_proxy),
):
    with _traducir_errores():
        return servicio.guardar(
            combo_id=combo_id, nombre=datos.nombre, items=tuple(
                item.a_dominio(posicion) for posicion, item in enumerate(datos.items)
            ),
            revision_esperada=datos.revision_esperada,
            actualizado_por=f"{admin.empresa_id}:{admin.usuario_id}", permisos=admin.permisos,
        )


@router.delete("/combos/{combo_id}", status_code=204)
def eliminar_combo(
    combo_id: str,
    revision_esperada: int = Query(..., ge=1),
    admin: SesionActual = Depends(requerir_admin_inferencia),
    servicio: ProxyComboService = Depends(obtener_servicio_proxy),
) -> Response:
    with _traducir_errores():
        servicio.eliminar(
            combo_id=combo_id, revision_esperada=revision_esperada, permisos=admin.permisos,
        )
    return Response(status_code=204, headers={"Cache-Control": "no-store"})


@router.put("/combo-activo", response_model=ConfiguracionProxyResponse)
def activar_combo(
    datos: ActivarComboRequest,
    admin: SesionActual = Depends(requerir_admin_inferencia),
    servicio: ProxyComboService = Depends(obtener_servicio_proxy),
):
    with _traducir_errores():
        return servicio.activar(
            combo_id=datos.combo_id, revision_esperada=datos.revision_esperada,
            revision_combo_esperada=datos.revision_combo_esperada,
            actualizado_por=f"{admin.empresa_id}:{admin.usuario_id}", permisos=admin.permisos,
        )
