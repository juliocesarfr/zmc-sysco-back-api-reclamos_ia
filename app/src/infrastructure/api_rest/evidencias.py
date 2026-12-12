"""Evidencias del veredicto: datos para graficar y fotos de SYSCO.

- GET /reclamos/{codreclamo}/evidencias        lectura pura de lo ya analizado
                                                (como /sustentacion): no llama a
                                                EMAPA ni al LLM.
- GET /reclamos/{codreclamo}/evidencias/fotos  fotos del medidor y de la
                                                inspección desde SYSCO. Exige el
                                                token de EMAPA de la petición
                                                (misma dependencia que la búsqueda
                                                del reclamo).
"""

import logging

import httpx
from fastapi import APIRouter, Depends, HTTPException, Query
from starlette.concurrency import run_in_threadpool

from app.src.application.services.informe.evidencias import construir_evidencias, construir_resumen
from app.src.application.services.informe.fotos_evidencia import FotosEvidenciaService
from app.src.core.model.informe_atencion import InformeAtencion
from app.src.infrastructure.api_rest.casos_deps import requerir_informe_para_consulta
from app.src.infrastructure.adapters.emapa_http_adapter import crear_adaptador_emapa
from app.src.infrastructure.api_rest.deps import usar_token_emapa, requerir_token_emapa
from app.src.infrastructure.api_rest.schemas.evidencias import EvidenciasResponse, FotosEvidenciaResponse, ResumenEvidenciasResponse

logger = logging.getLogger("api.evidencias")
from app.src.infrastructure.api_rest.sesion import requerir_sesion_emapa

router = APIRouter(prefix="/reclamos", tags=["evidencias"], dependencies=[Depends(requerir_sesion_emapa)])


@router.get("/{codreclamo}/evidencias", response_model=EvidenciasResponse, response_model_exclude_unset=True)
async def obtener_evidencias(
    codreclamo: str,
    incluir_resumen: bool = Query(True),
    informe: InformeAtencion = Depends(requerir_informe_para_consulta),
) -> EvidenciasResponse:
    """Serie de consumo mensual, indicadores del mes reclamado, lecturas,
    resultados de las inspecciones, línea de tiempo y verificaciones
    determinantes, desde memoria o el histórico finalizado indicado por caso_id."""
    return EvidenciasResponse(**construir_evidencias(informe, incluir_resumen=incluir_resumen))


@router.get("/{codreclamo}/evidencias/resumen", response_model=ResumenEvidenciasResponse)
async def obtener_resumen_evidencias(
    codreclamo: str,
    informe: InformeAtencion = Depends(requerir_informe_para_consulta),
) -> ResumenEvidenciasResponse:
    """Estado actual del panel Resumen, consultado cuando se muestra."""
    return ResumenEvidenciasResponse(**construir_resumen(informe))


@router.get("/{codreclamo}/evidencias/fotos", response_model=FotosEvidenciaResponse)
async def obtener_fotos_evidencia(
    codreclamo: str,
    codsuc: str = Query(..., description="Sucursal del suministro (p.ej. 001)"),
    codcliente: str | None = Query(None, description="Suministro; por defecto el del informe"),
    refrescar: bool = Query(False, description="Ignorar la copia en memoria y volver a consultar SYSCO"),
    caso_id: int | None = Query(None, ge=1, description="ID del caso finalizado a consultar."),
    token: str = Depends(requerir_token_emapa),
    informe: InformeAtencion = Depends(requerir_informe_para_consulta),
) -> FotosEvidenciaResponse:
    """Fotos de lectura e inspección desde SYSCO, reducidas a 1600 px.
    Se excluyen formularios, documentos, firmas y copias repetidas."""
    suministro = codcliente or informe.suministro

    def _consultar():
        adaptador = crear_adaptador_emapa()
        adaptador.set_token(token)  # el hilo no hereda el ContextVar de la petición
        return FotosEvidenciaService(adaptador).obtener(
            informe, codsuc, suministro, refrescar=refrescar, caso_id=caso_id,
        )

    try:
        resultado = await run_in_threadpool(_consultar)
    except httpx.HTTPStatusError as exc:
        estado = exc.response.status_code if exc.response is not None else 502
        logger.warning("[API /evidencias/fotos] SYSCO respondió %s para el reclamo %s", estado, codreclamo)
        if estado in (401, 403):
            raise HTTPException(status_code=401, detail="El sistema de tu empresa rechazó el token al pedir las fotos. Vuelve a iniciar sesión.")
        raise HTTPException(status_code=502, detail=f"SYSCO respondió con error {estado} al pedir las fotos.")
    except httpx.RequestError as exc:
        logger.warning("[API /evidencias/fotos] Sin respuesta de SYSCO: %s", exc)
        raise HTTPException(status_code=504, detail="SYSCO no respondió a tiempo al pedir las fotos.")
    return FotosEvidenciaResponse(**resultado)
