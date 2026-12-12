import time
import logging
from fastapi import APIRouter, HTTPException, Depends
from app.src.infrastructure.api_rest.deps import usar_token_emapa, usar_config_llm, get_llm_router
from app.src.application.services.llm.llm_router_service import LlmRouterService
from starlette.concurrency import run_in_threadpool
from app.src.application.services.pre_proces.pre_inspeccion_externa_service import PreInspeccionExternaService
from app.src.infrastructure.api_rest.schemas.investigacion import (
    InvestigacionRequest,
    InvestigacionResponse,
    ResumenMedio,
    ProblemaNormadoSchema,
    InformeRequest,
    InformeResponse,
    ProblemaInforme,
    BuscarReclamoRequest,
    BuscarReclamoResponse,
    ObjetivosRequest,
    ObjetivosResponse,
    ObjetivoInvestigacionSchema,
    MedioDisponible,
    ActualizarResumenRequest,
    ActualizarResumenResponse,
    ActualizarConclusionRequest,
    ActualizarConclusionResponse,
    ActualizarFundamentacionRequest,
    ActualizarFundamentacionResponse,
)
from app.src.infrastructure.adapters.emapa_http_adapter import crear_adaptador_emapa
from app.src.application.usecase.pasos.objetivos import PasoObjetivos
from app.src.application.services.contexto.traza_objetivos import registrar_objetivos
from app.src.application.usecase.pasos.conclusion import PasoConclusion

from app.src.application.services.informe.informe_store import informe_store
from app.src.application.services.informe.llave import llave_de_peticion
from app.src.application.services.informe.render import construir_texto_informe
from app.src.application.services.investigacion.investigacion_service import (
    analizar_medio_y_registrar,
)
from app.src.application.services.investigacion.fundamentacion_service import (
    fundamentar_normativa_sync,
)

logger = logging.getLogger("api.investigacion")
from app.src.infrastructure.api_rest.sesion import requerir_sesion_emapa


router = APIRouter(
    prefix="/investigacion",
    tags=["investigacion"],
    dependencies=[Depends(requerir_sesion_emapa), Depends(usar_config_llm)],
)


@router.post("/objetivos", response_model=ObjetivosResponse)
async def generar_objetivos(
    request: ObjetivosRequest,
    llm_router: LlmRouterService = Depends(get_llm_router)
) -> ObjetivosResponse:
    """Genera los objetivos de investigación a partir del motivo del reclamo
    (guardado al buscar el reclamo) y los deja en el informe. Se llama aparte de
    la búsqueda para poder correrlo en paralelo con la verificación de medios."""
    t_inicio = time.perf_counter()
    registrar_objetivos(
        "SOLICITUD", request.codreclamo,
        metodo="POST", ruta="/investigacion/objetivos", body=request.model_dump(),
        version_inferencia=getattr(llm_router, "version_configuracion", None),
    )

    llave = llave_de_peticion(informe_store, request.codreclamo, request.codsuc)
    informe = informe_store.obtener(llave)
    if informe is None:
        registrar_objetivos(
            "SIN_INFORME", request.codreclamo, status=404,
            fuente="informe_store.obtener(codreclamo)",
        )
        raise HTTPException(
            status_code=404,
            detail=f"No hay un informe en curso para el reclamo {request.codreclamo}. Busque el reclamo primero.",
        )

    motivo = (informe.motivo or "").strip()
    registrar_objetivos(
        "DATOS_DEL_CASO", request.codreclamo,
        fuente="informe_store.obtener(codreclamo).datos_reclamo",
        motivo={"campo": "motivo_reclamo", "valor": motivo},
        clasificacion={"campo": "clasificacion_reclamo", "valor": informe.clasificacion},
    )
    if motivo:
        paso = PasoObjetivos(llm_router=llm_router, model=request.modelo)
        objetivos = await run_in_threadpool(
            paso.generar, motivo, informe.clasificacion or "", informe.reclamo,
        )
        informe_store.invalidar_decision(llave, "regeneración de objetivos")
        informe.objetivos = objetivos
    else:
        informe_store.invalidar_decision(llave, "objetivos eliminados por falta de motivo")
        informe.objetivos = []
        registrar_objetivos(
            "SIN_LLAMADA_AL_MODELO", request.codreclamo,
            motivo="El informe no tiene motivo del reclamo; se devuelven objetivos vacíos.",
        )
        logger.warning(
            "[API /investigacion/objetivos] Reclamo %s SIN motivo guardado; no se infieren objetivos. "
            "¿Se buscó el reclamo (que guarda el motivo) después de reiniciar el server?",
            request.codreclamo,
        )

    tiempo = time.perf_counter() - t_inicio
    respuesta = ObjetivosResponse(
        codreclamo=request.codreclamo,
        objetivos=[ObjetivoInvestigacionSchema(**vars(o)) for o in informe.objetivos],
        tiempo=tiempo,
    )
    registrar_objetivos("RESPUESTA_HTTP", request.codreclamo, body=respuesta.model_dump())
    return respuesta


@router.post("/inspeccion-externa", response_model=ResumenMedio, tags=["automatizacion"])
async def inspeccion_externa(request: BuscarReclamoRequest, llm_router: LlmRouterService = Depends(get_llm_router)) -> ResumenMedio:
    """Analiza la inspección externa y registra su bloque en el informe.
    Sin streaming: espera el resultado completo. Pensada para flujos
    automatizados sin usuario mirando la pantalla."""
    return await analizar_medio_y_registrar(request, "inspeccion_externa", "Inspección Externa", crear_adaptador_emapa(), llm_router)


@router.post("/inspeccion-interna", response_model=ResumenMedio, tags=["automatizacion"])
async def inspeccion_interna(request: BuscarReclamoRequest, llm_router: LlmRouterService = Depends(get_llm_router)) -> ResumenMedio:
    """Analiza la inspección interna y registra su bloque en el informe.
    Sin streaming: espera el resultado completo. Pensada para flujos
    automatizados sin usuario mirando la pantalla."""
    return await analizar_medio_y_registrar(request, "inspeccion_interna", "Inspección Interna", crear_adaptador_emapa(), llm_router)


@router.post("/tarjeta-lectura", response_model=ResumenMedio, tags=["automatizacion"])
async def tarjeta_lectura(request: BuscarReclamoRequest, llm_router: LlmRouterService = Depends(get_llm_router)) -> ResumenMedio:
    """Analiza la tarjeta de lecturas (micromedición) y registra su bloque.
    Sin streaming: espera el resultado completo. Pensada para flujos
    automatizados sin usuario mirando la pantalla."""
    return await analizar_medio_y_registrar(request, "tarjeta_lectura", "Tarjeta de Lecturas", crear_adaptador_emapa(), llm_router)


@router.post("/corte-reapertura", response_model=ResumenMedio, tags=["automatizacion"])
async def corte_reapertura(request: BuscarReclamoRequest, llm_router: LlmRouterService = Depends(get_llm_router)) -> ResumenMedio:
    """Analiza los cortes/reaperturas y registra su bloque en el informe.
    Requiere que se haya analizado antes la tarjeta de lecturas (fija la
    ventana). Sin streaming: pensada para flujos automatizados."""
    return await analizar_medio_y_registrar(request, "corte_reapertura", "Cortes y Reaperturas", crear_adaptador_emapa(), llm_router)


@router.post("/record-facturacion", response_model=ResumenMedio, tags=["automatizacion"])
async def record_facturacion(request: BuscarReclamoRequest, llm_router: LlmRouterService = Depends(get_llm_router)) -> ResumenMedio:
    """Analiza el record de facturación (cómo se facturó cada mes: por lectura o
    por promedio) y registra su bloque. Requiere que se haya analizado antes la
    tarjeta de lecturas (fija la ventana de meses). Sin streaming: pensada para
    flujos automatizados."""
    return await analizar_medio_y_registrar(request, "record_facturacion", "Record de Facturación", crear_adaptador_emapa(), llm_router)


@router.post("/saldo-detalle", response_model=ResumenMedio, tags=["automatizacion"])
async def saldo_detalle(request: BuscarReclamoRequest, llm_router: LlmRouterService = Depends(get_llm_router)) -> ResumenMedio:
    """Analiza el saldo-detalle (pagos por mes: cobro indebido, mora y meses
    pendientes) y registra su bloque. Requiere que se haya analizado antes la
    tarjeta de lecturas (fija la ventana). Sin streaming: flujos automatizados."""
    return await analizar_medio_y_registrar(request, "saldo_detalle", "Saldo Detalle", crear_adaptador_emapa(), llm_router)


@router.post("/fundamentar-normativa", response_model=InformeResponse, tags=["automatizacion"])
async def fundamentar_normativa(request: InformeRequest, llm_router: LlmRouterService = Depends(get_llm_router)) -> InformeResponse:
    """Selecciona 1-3 hallazgos determinantes (de los medios determinantes) con
    relación directa con el motivo y redacta UN párrafo de fundamentación
    normativa, que se guarda en el informe (se renderiza antes de la conclusión).
    Sin streaming: pensada para flujos automatizados."""
    resultado = await fundamentar_normativa_sync(request, llm_router)

    informe = informe_store.obtener(llave_de_peticion(informe_store, request.codreclamo, request.codsuc))
    problemas = [
        ProblemaInforme(medio_id=b.medio_id, **{k: getattr(p, k) for k in ("tipo", "detalle", "seleccionado", "articulos", "accion", "responsable", "base_legal")})
        for b in informe.bloques for p in b.problemas
    ]
    return InformeResponse(
        codreclamo=informe.reclamo,
        suministro=informe.suministro,
        clasificacion=informe.clasificacion,
        objetivos=[ObjetivoInvestigacionSchema(**vars(o)) for o in informe.objetivos] if informe.objetivos else [],
        problemas=problemas,
        fundamentacion=resultado.get("fundamentacion"),
        estado_evaluacion=informe.estado_evaluacion,
        motivos_evaluacion=[vars(m) for m in informe.motivos_evaluacion],
        mensaje_evaluacion=informe.mensaje_evaluacion,
        veredicto=informe.veredicto,
        conclusion=informe.conclusion,
        tiempo=resultado.get("tiempo", 0.0),
    )


@router.post("/conclusion", response_model=InformeResponse, tags=["automatizacion"])
async def re_generar_conclusion(request: InformeRequest, llm_router: LlmRouterService = Depends(get_llm_router)) -> InformeResponse:
    """Evalúa los objetivos de investigación contra los hallazgos (problemas +
    datos) para decidir el veredicto (FUNDADO/INFUNDADO). Opcionalmente regenera
    el texto de la conclusión del informe. Sin streaming."""
    t_inicio = time.perf_counter()
    logger.info("=" * 60)
    logger.info("[API /investigacion/conclusion] codreclamo=%s", request.codreclamo)

    informe = informe_store.obtener(llave_de_peticion(informe_store, request.codreclamo, request.codsuc))
    if not informe:
        raise HTTPException(
            status_code=404, detail=f"No hay informe en curso para {request.codreclamo}",
        )
    # La fundamentación normativa YA se realizó en su propio paso
    # (/investigacion/fundamentar-normativa) y quedó guardada en el informe; la
    # conclusión la consume, sin volver a fundamentar por problema.
    problemas_resp: list[ProblemaInforme] = [
        ProblemaInforme(
            medio_id=bloque.medio_id,
            tipo=problema.tipo,
            detalle=problema.detalle,
            accion=problema.accion,
            responsable=problema.responsable,
            base_legal=problema.base_legal,
        )
        for bloque in informe.bloques
        for problema in bloque.problemas
    ]

    # Conclusión: veredicto FUNDADO/INFUNDADO por regla sobre los objetivos.
    veredicto = PasoConclusion(llm_router=llm_router, model=request.modelo).concluir_y_asignar(informe)

    texto = construir_texto_informe(informe)

    tiempo = time.perf_counter() - t_inicio
    logger.info(
        "[API /investigacion/conclusion] COMPLETADO | veredicto=%s | bloques=%d | problemas=%d | tiempo=%.2fs",
        veredicto, len(informe.bloques), len(problemas_resp), tiempo,
    )
    logger.info("=" * 60)

    return InformeResponse(
        codreclamo=request.codreclamo,
        informe=texto,
        problemas=problemas_resp,
        estado_evaluacion=informe.estado_evaluacion,
        motivos_evaluacion=[vars(m) for m in informe.motivos_evaluacion],
        mensaje_evaluacion=informe.mensaje_evaluacion,
        veredicto=informe.veredicto,
        conclusion=informe.conclusion,
        tiempo=tiempo,
    )





@router.patch("/{medio}/resumen", response_model=ActualizarResumenResponse)
async def actualizar_resumen(medio: str, request: ActualizarResumenRequest) -> ActualizarResumenResponse:
    """
    Edita a mano el resumen (texto narrativo) de un medio ya analizado, sin
    tocar los problemas detectados ni invocar al LLM. No borra la conclusión,
    propuesta o resolución ya generadas: el usuario decide si las edita él
    mismo o las vuelve a generar con este resumen actualizado. Devuelve el
    informe re-renderizado para refrescar la sección de informe de atención.
    """
    medio_id = medio.replace("-", "_")
    llave = llave_de_peticion(informe_store, request.codreclamo, request.codsuc)
    actualizado = informe_store.actualizar_resumen(llave, medio_id, request.resumen)
    if not actualizado:
        raise HTTPException(
            status_code=404,
            detail=f"No hay un bloque analizado para el medio '{medio}' en el reclamo {request.codreclamo}.",
        )
    informe = informe_store.obtener(llave)
    return ActualizarResumenResponse(
        codreclamo=request.codreclamo,
        medio_id=medio_id,
        resumen=request.resumen,
        informe_texto=construir_texto_informe(informe),
    )


@router.patch("/conclusion", response_model=ActualizarConclusionResponse)
async def actualizar_conclusion(request: ActualizarConclusionRequest) -> ActualizarConclusionResponse:
    """
    Edita a mano el párrafo de conclusión, sin tocar el veredicto ni invocar
    al LLM. Devuelve el informe re-renderizado para refrescar la sección de
    informe de atención con el nuevo texto.
    """
    llave = llave_de_peticion(informe_store, request.codreclamo, request.codsuc)
    actualizado = informe_store.actualizar_conclusion(llave, request.conclusion)
    if not actualizado:
        raise HTTPException(
            status_code=404,
            detail=f"No hay un informe en curso para el reclamo {request.codreclamo}.",
        )
    informe = informe_store.obtener(llave)
    return ActualizarConclusionResponse(
        codreclamo=request.codreclamo,
        conclusion=request.conclusion,
        informe_texto=construir_texto_informe(informe),
    )


@router.patch("/fundamentar-normativa", response_model=ActualizarFundamentacionResponse)
async def actualizar_fundamentacion(request: ActualizarFundamentacionRequest) -> ActualizarFundamentacionResponse:
    """
    Edita a mano el párrafo de fundamentación normativa, sin re-seleccionar
    problemas ni invocar al LLM. Devuelve el informe re-renderizado.
    """
    llave = llave_de_peticion(informe_store, request.codreclamo, request.codsuc)
    actualizado = informe_store.actualizar_fundamentacion(llave, request.fundamentacion)
    if not actualizado:
        raise HTTPException(
            status_code=404,
            detail=f"No hay un informe en curso para el reclamo {request.codreclamo}.",
        )
    informe = informe_store.obtener(llave)
    return ActualizarFundamentacionResponse(
        codreclamo=request.codreclamo,
        fundamentacion=request.fundamentacion,
        informe_texto=construir_texto_informe(informe),
    )


