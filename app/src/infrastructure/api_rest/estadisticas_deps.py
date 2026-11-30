"""Servicio de estadísticas conectado a la base de casos del proceso."""

from fastapi import HTTPException, Request

from app.src.application.services.administracion.estadisticas_service import EstadisticasAtencionesService


def obtener_servicio_estadisticas(request: Request) -> EstadisticasAtencionesService:
    servicio = getattr(request.app.state, "servicio_estadisticas", None)
    if servicio is None:
        raise HTTPException(
            status_code=503,
            detail="Las estadísticas requieren la persistencia de casos habilitada.",
            headers={"Cache-Control": "no-store"},
        )
    return servicio
