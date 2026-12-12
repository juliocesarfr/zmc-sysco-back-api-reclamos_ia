"""Consulta administrativa de estadísticas sobre los registros existentes."""

from datetime import date

from fastapi import APIRouter, Depends, HTTPException, Query, Response

from app.src.application.services.administracion.estadisticas_service import EstadisticasAtencionesService
from app.src.core.model.estadisticas import AgrupacionAtenciones
from app.src.infrastructure.api_rest.eps import eps_actual
from app.src.infrastructure.api_rest.estadisticas_deps import obtener_servicio_estadisticas
from app.src.infrastructure.api_rest.permisos import SesionActual, requerir_admin_inferencia
from app.src.infrastructure.api_rest.schemas.estadisticas import ResumenAtencionesResponse


router = APIRouter(prefix="/admin/estadisticas", tags=["estadisticas"])


@router.get("/resumen", response_model=ResumenAtencionesResponse)
def consultar_resumen(
    response: Response,
    desde: date | None = Query(None, description="Primer día incluido, en Lima. Por defecto, inicio del mes de hasta."),
    hasta: date | None = Query(None, description="Último día incluido, en Lima. Por defecto, hoy."),
    agrupacion: AgrupacionAtenciones = Query("dia", description="Semanas desde el lunes; meses calendario."),
    _admin: SesionActual = Depends(requerir_admin_inferencia),
    servicio: EstadisticasAtencionesService = Depends(obtener_servicio_estadisticas),
) -> ResumenAtencionesResponse:
    """Finalizadas por período y creador, más carga abierta actual por creador.

    Usa el mismo permiso administrativo que la página de Estadísticas actual.
    Solo cuenta los casos de la EPS de la petición. Consulta la base persistida; no invoca inferencia ni modifica atenciones.
    """
    response.headers["Cache-Control"] = "no-store"
    try:
        return ResumenAtencionesResponse(**servicio.consultar(desde, hasta, agrupacion, eps_actual().codigo))
    except ValueError as exc:
        raise HTTPException(
            status_code=422, detail=str(exc), headers={"Cache-Control": "no-store"},
        ) from None
