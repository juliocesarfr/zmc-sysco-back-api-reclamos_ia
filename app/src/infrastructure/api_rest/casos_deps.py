"""Servicio de consultas conectado al repositorio de casos del proceso."""

from fastapi import Depends, HTTPException, Query, Request, Response

from app.src.application.services.informe.consulta_casos_service import ConsultaCasosService
from app.src.application.services.informe.informe_store import informe_store
from app.src.core.model.informe_atencion import InformeAtencion


def obtener_servicio_casos(request: Request) -> ConsultaCasosService:
    servicio = getattr(request.app.state, "servicio_casos", None)
    if servicio is None:
        raise HTTPException(
            status_code=503,
            detail="La consulta de finalizados requiere la persistencia de casos habilitada.",
            headers={"Cache-Control": "no-store"},
        )
    return servicio


def obtener_informe_para_consulta(
    codreclamo: str,
    request: Request,
    response: Response,
    caso_id: int | None = Query(
        None, ge=1,
        description="ID de un caso finalizado. Omitir para consultar la atención en curso.",
    ),
) -> InformeAtencion | None:
    """Sin ID usa la memoria actual; con ID exige ese histórico de la BD.

    Al ser una dependencia síncrona, la lectura SQLite se ejecuta en el
    threadpool. Un histórico nunca se añade a informe_store ni se persiste.
    """
    response.headers["Cache-Control"] = "no-store"
    if caso_id is None:
        return informe_store.obtener(codreclamo)
    servicio = obtener_servicio_casos(request)
    informe = servicio.recuperar_finalizado(caso_id, codreclamo)
    if informe is None:
        raise HTTPException(
            status_code=404,
            detail=f"No existe el caso finalizado {caso_id} para el reclamo {codreclamo}.",
            headers={"Cache-Control": "no-store"},
        )
    return informe


def requerir_informe_para_consulta(
    codreclamo: str,
    informe: InformeAtencion | None = Depends(obtener_informe_para_consulta),
) -> InformeAtencion:
    if informe is None:
        raise HTTPException(
            status_code=404,
            detail=f"No hay un informe en curso para el reclamo {codreclamo}.",
            headers={"Cache-Control": "no-store"},
        )
    return informe
