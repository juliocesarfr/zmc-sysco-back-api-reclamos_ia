import logging
from app.src.application.services.pre_proces.hechos_tecnico_operacional import datos_para_cliente
import time
from dataclasses import asdict

from fastapi import APIRouter, Depends, HTTPException, Query, Response
from starlette.concurrency import run_in_threadpool
from app.src.application.usecase.pasos.clasificador_rapido import clasificar_rapido
from app.src.infrastructure.api_rest.schemas.investigacion import (
    AbrirAtencionResponse,
    BuscarReclamoResponse, InformeMetadata, ReclamoSchema,
    InformeCompletoResponse, ObjetivoInvestigacionSchema,
    ResumenMedio, AnalisisMedioSchema, ProblemaNormadoSchema, ProblemaInforme,
    SustentacionResponse,
    ObjetivosRequest, BuscarReclamoRequest, InformeRequest,
    IniciarInvestigacionRequest, IniciarInvestigacionResponse,
)
from app.src.infrastructure.api_rest.schemas.informe import (
    InformeAutomaticoRequest, InformeAutomaticoResponse,
)
from app.src.infrastructure.api_rest.schemas.reclamo import (
    ClasificarRapidoRequest, ClasificarRapidoResponse, FinalizarAtencionResponse,
    ReclamoEnMemoria, ReclamosEnMemoriaResponse, ReclamosFinalizadosResponse,
)
from app.src.infrastructure.api_rest.casos_deps import (
    obtener_servicio_casos, obtener_informe_para_consulta, requerir_informe_para_consulta,
)
from app.src.application.services.informe.consulta_casos_service import ConsultaCasosService
from app.src.core.model.informe_atencion import InformeAtencion
from app.src.infrastructure.adapters.emapa_http_adapter import crear_adaptador_emapa
from app.src.infrastructure.adapters.http_client import EmapaSinDatosError
from app.src.application.services.informe.informe_store import informe_store, ReclamoEnAtencionError
from app.src.application.services.informe.render import construir_texto_informe
from app.src.application.services.informe.sustentacion import construir_sustentacion
from app.src.application.services.informe.evidencias import construir_evidencias
from app.src.application.services.informe.informe_service import (
    buscar_y_crear_informe_o_lanzar, crear_informe_desde_datos,
    rehidratar_informe_desde_sysco,
    InformeExistenteNoUtilizable,
)
from app.src.application.services.investigacion.investigacion_service import analizar_medios_en_paralelo
from app.src.application.services.investigacion.reclamo_service import campo_reclamo
# Orquestador (POST /informe-atencion): reusa los pasos de investigación ya
# implementados ahí (objetivos, conclusión) en vez de duplicarlos. No hay
# import circular: investigacion.py no importa de acá.
from app.src.infrastructure.api_rest.investigacion import (
    generar_objetivos,
    re_generar_conclusion,
    fundamentar_normativa,
)
from app.src.infrastructure.api_rest.eps import eps_actual
from app.src.application.services.informe.llave import llave_de_peticion
from app.src.infrastructure.api_rest.deps import usar_token_emapa, requerir_token_emapa, usar_config_llm, get_llm_router
from app.src.application.services.llm.llm_router_service import LlmRouterService

logger = logging.getLogger("api.clasificador")
from app.src.infrastructure.api_rest.sesion import requerir_sesion_emapa

router = APIRouter(prefix="/reclamos", tags=["reclamos"], dependencies=[Depends(requerir_sesion_emapa), Depends(usar_config_llm)])

#Mapa de los medios para el flujo completo de informe de atencion
_MEDIOS_ANALIZABLES: list[tuple[str, str]] = [
    ("tarjeta_lectura", "Tarjeta de Lecturas"),
    ("record_facturacion", "Record de Facturación"),
    ("corte_reapertura", "Cortes y Reaperturas"),
    ("saldo_detalle", "Saldo Detalle"),
    ("inspeccion_externa", "Inspección Externa"),
    ("inspeccion_interna", "Inspección Interna"),
]


def _estado_informe(informe) -> dict:
    """Construye el estado serializable que necesita el asistente del frontend."""
    bloques_por_medio = {bloque.medio_id: bloque for bloque in informe.bloques}
    analisis_medios = []
    for medio in informe.medios_probatorios:
        bloque = bloques_por_medio.get(medio["id"])
        analisis_medios.append(
            AnalisisMedioSchema(
                medio_id=medio["id"],
                medio_nombre=medio["nombre"],
                fase="ok" if bloque else "pendiente",
                resumen=bloque.resumen if bloque else "",
                datos=(datos_para_cliente(bloque.entidad, bloque.constataciones)
                       if bloque and bloque.medio_id == "tecnico_operacional"
                       else bloque.entidad if bloque else None),
                problemas=(
                    [asdict(problema) for problema in bloque.problemas]
                    if bloque else []
                ),
            )
        )
    problemas = [
        {
            "medio_id": bloque.medio_id,
            **{
                campo: getattr(problema, campo)
                for campo in ("tipo", "detalle", "seleccionado", "articulos", "accion", "responsable", "base_legal")
            },
        }
        for bloque in informe.bloques
        for problema in bloque.problemas
    ]
    propuesta = (
        informe.propuesta_conciliacion.propuesta_empresa
        if informe.propuesta_conciliacion else None
    )
    return {
        "analisis_medios": analisis_medios,
        "objetivos": [asdict(objetivo) for objetivo in informe.objetivos],
        "ventana_meses": informe.ventana_meses,
        "fundamentacion": informe.fundamentacion_normativa,
        "estado_evaluacion": informe.estado_evaluacion,
        "motivos_evaluacion": [asdict(m) for m in informe.motivos_evaluacion],
        "mensaje_evaluacion": informe.mensaje_evaluacion,
        "veredicto": informe.veredicto,
        "conclusion": informe.conclusion,
        "problemas": problemas,
        "propuesta_conciliacion": propuesta,
        "resolucion": informe.resolucion,
        "informe_texto": construir_texto_informe(informe),
    }


def _metadata_informe(informe) -> InformeMetadata:
    return InformeMetadata(
        numero=informe.numero,
        fecha=informe.fecha.isoformat(),
        asunto=informe.asunto,
        reclamo=informe.reclamo,
        codsuc=informe.codsuc or None,
        suministro=informe.suministro,
        destinatario=informe.destinatario,
        datos_reclamo=ReclamoSchema(**vars(informe.datos_reclamo)) if informe.datos_reclamo else None,
    )


@router.post("/clasificar-rapido", response_model=ClasificarRapidoResponse)
def clasificar_rapido_endpoint(request: ClasificarRapidoRequest) -> ClasificarRapidoResponse:
    """
    Clasificación rápida por reglas (sin LLM ni embeddings), pensada para
    reclamos web. Si el reclamo ya trae tipo asignado (des_cod_reclamo), se
    respeta y no se reclasifica.
    """
    if request.des_cod_reclamo and request.des_cod_reclamo.strip():
        return ClasificarRapidoResponse(
            tipo=request.des_cod_reclamo.strip(),
            confianza="definida",
            metodo="sistema",
        )

    resultado = clasificar_rapido(request.motivo, request.desc_tipo_reclamo)
    return ClasificarRapidoResponse(
        tipo=resultado["tipo"],
        confianza=resultado["confianza"],
        metodo=resultado["metodo"],
        score=resultado["score"],
        candidatos=resultado["candidatos"],
    )




# -------------------INICIALIZADOR YUMI REACT VERSEL----------------------------------------
@router.get("/reclamo/{codsede}/{codsuc}/{codreclamo}/{codcliente}", response_model=BuscarReclamoResponse)
async def buscar_reclamo(
    codsede: str,
    codsuc: str,
    codreclamo: str,
    codcliente: str,
    sesion_id: str | None = Query(
        None,
        description=(
            "Identificador de la pestaña/sesión del frontend (p.ej. el id de la "
            "pestaña en la cola). Si otra sesión ya está atendiendo este reclamo, "
            "la búsqueda se rechaza con 409 en vez de pisar su avance."
        ),
    ),
    creado_por: str | None = Query(
        None,
        description="Usuario que inició la atención, para organizar la cola.",
    ),
    token: str = Depends(requerir_token_emapa),
) -> BuscarReclamoResponse:
    """
    Busca los datos de un reclamo en el sistema de EMAPA.

    El token de EMAPA (header Authorization) es OBLIGATORIO aquí: es el punto de
    entrada del flujo y con este token se harán las consultas de los pasos
    siguientes (investigación). Se guarda asociado al reclamo.
    """
    t_inicio = time.perf_counter()
    logger.info("=" * 60)
    logger.info("[API /reclamo] Buscando reclamo")
    logger.info("[API /reclamo] codsede=%s | codsuc=%s | codcliente=%s | codreclamo=%s",
                codsede, codsuc, codcliente, codreclamo)
    try:
        datos = crear_adaptador_emapa().buscar_reclamo(codsede, codsuc, codreclamo, codcliente)
    except EmapaSinDatosError:
        tiempo = time.perf_counter() - t_inicio
        logger.warning(
            "[API /reclamo] Reclamo no encontrado | codsede=%s codsuc=%s codcliente=%s codreclamo=%s",
            codsede, codsuc, codcliente, codreclamo,
        )
        logger.info("=" * 60)
        return BuscarReclamoResponse(
            codreclamo=codreclamo,
            datos=None,
            error=(
                "No se encontró el reclamo. Verifica el código de sede, sucursal, "
                "cliente y reclamo."
            ),
            tiempo=tiempo,
        )
    except Exception as e:  # noqa: BLE001
        tiempo = time.perf_counter() - t_inicio
        logger.error("[API /reclamo] Error: %s", str(e))
        logger.info("=" * 60)
        return BuscarReclamoResponse(
            codreclamo=codreclamo,
            datos=None,
            error=str(e),
            tiempo=tiempo,
        )

    tiempo = time.perf_counter() - t_inicio
    logger.info("[API /reclamo] OK | tiempo=%.2fs", tiempo)

    # Extracción de campos + entidad de dominio Reclamo + creación de metadatos
    # en el store (se guarda también el token para reutilizarlo en la
    # investigación). Mismo núcleo que usa POST /iniciar-investigacion.
    try:
        informe = crear_informe_desde_datos(
            datos, codreclamo, codsuc, codcliente, token, sesion_id, creado_por,
        )
    except ReclamoEnAtencionError as e:
        logger.warning("[API /reclamo] %s", e)
        logger.info("=" * 60)
        raise HTTPException(status_code=409, detail=str(e))
    logger.info("=" * 60)
    return BuscarReclamoResponse(
        codreclamo=codreclamo,
        datos=datos,
        medios_probatorios=informe.medios_probatorios,
        informe=_metadata_informe(informe),
        tiempo=tiempo,
    )

#--------------------INICIALIZADOR YUMI SYSCO---------------------------------------
@router.post("/iniciar-investigacion", response_model=IniciarInvestigacionResponse)
async def iniciar_investigacion(
    request: IniciarInvestigacionRequest,
    token: str = Depends(requerir_token_emapa),
    llm_router: LlmRouterService = Depends(get_llm_router),
) -> IniciarInvestigacionResponse:
    
    t_inicio = time.perf_counter()
    logger.info("=" * 60)
    logger.info("[API /iniciar-investigacion] codreclamo=%s | codcliente=%s", request.codreclamo, request.codcliente,)


    codsuc = request.codsuc or campo_reclamo(request.datos, "codsuc")
    if not codsuc:
        raise HTTPException(
            status_code=422,
            detail="Falta la sucursal del reclamo (codsuc) para iniciar la atención.",
        )
    llave = llave_de_peticion(informe_store, request.codreclamo, codsuc)
    ya_existia = informe_store.obtener(llave) is not None
    try:
        informe = crear_informe_desde_datos(
            request.datos, request.codreclamo, codsuc, request.codcliente, token,
            request.sesion_id, request.creado_por,
        )
    except ReclamoEnAtencionError as e:
        logger.warning("[API /iniciar-investigacion] %s", e)
        logger.info("=" * 60)
        raise HTTPException(status_code=409, detail=str(e))

    # Si el informe ya existe en memoria se recupera directamente
    if ya_existia:
        tiempo = time.perf_counter() - t_inicio
        logger.info("[API /iniciar-investigacion] EXISTENTE | bloques=%d | tiempo=%.2fs",len(informe.bloques), tiempo,)
        logger.info("=" * 60)

        return IniciarInvestigacionResponse(
            codreclamo=request.codreclamo,
            estado="existente",
            informe=_metadata_informe(informe),
            **_estado_informe(informe),
            tiempo=tiempo,
        )

    # Si el informe no esta en memoria validamos si ya existe para recuperarlo
    try:
        try:
            resumenes_existentes = await run_in_threadpool(
                rehidratar_informe_desde_sysco,
                informe,
                request.datos,
                llm_router,
            )
        except InformeExistenteNoUtilizable as e:
            # La rehidratación valida todo antes de asignar: el informe sigue
            # como un caso nuevo y el frontend lanza los medios normalmente.
            logger.warning(
                "[API /iniciar-investigacion] reclamo=%s | informe existente sin conclusión válida: "
                "se analiza como reclamo nuevo (%s)", request.codreclamo, e,
            )
            resumenes_existentes = None

        if resumenes_existentes is not None:
            medios = [
                (medio["id"], medio["nombre"])
                for medio in informe.medios_probatorios
            ]
            await analizar_medios_en_paralelo(
                BuscarReclamoRequest(
                    codsuc=codsuc,
                    codreclamo=request.codreclamo,
                    codcliente=request.codcliente,
                    clasificacion=informe.clasificacion or "",
                ),
                medios,
                crear_adaptador_emapa(),
                llm_router,
                resumenes_existentes=resumenes_existentes,
            )
    except Exception:
        # Si la inicialización falla (inspecciones ausentes, texto imposible de
        # validar o proveedor LLM caído), no se deja un informe fantasma en la
        # cola. Un informe que ya existía sí se conserva intacto.
        if not ya_existia:
            informe_store.eliminar(llave, descartar=True)
        raise

    tiempo = time.perf_counter() - t_inicio
    logger.info("[API /iniciar-investigacion] OK | tiempo=%.2fs", tiempo)
    logger.info("=" * 60)

    return IniciarInvestigacionResponse(
        codreclamo=request.codreclamo,
        estado="creado",
        informe=_metadata_informe(informe),
        **_estado_informe(informe),
        tiempo=tiempo,
    )

#--------------------ENPOINT DE UNA SOLA RESPUESTA---------------------------------
@router.post("/informe-atencion", response_model=InformeAutomaticoResponse, tags=["automatizacion"])
async def generar_informe_atencion(
    request: InformeAutomaticoRequest,
    token: str = Depends(requerir_token_emapa),
    llm_router: LlmRouterService = Depends(get_llm_router),
) -> InformeAutomaticoResponse:
    """
    Orquesta el flujo COMPLETO del informe de atención en una sola llamada,
    para automatización (nadie mirando la pantalla). Recibe los mismos
    identificadores que GET /reclamo/{codsede}/{codsuc}/{codreclamo}/{codcliente}
    y hace todo el proceso puertas adentro:

    1. Busca el reclamo en EMAPA y crea los metadatos del informe.
    2. Genera los objetivos de investigación (a partir del motivo).
    3. Analiza los 6 medios probatorios directamente, sin verificar
       disponibilidad antes: si un medio no tiene datos o falla (p.ej. sin
       inspección vinculada), se omite y se sigue con los demás.
    4. Concluye el informe (fundamentación normativa + veredicto).

    Devuelve los resúmenes y la conclusión ya combinados en un solo texto.
    """
    t_inicio = time.perf_counter()
    logger.info("=" * 60)
    logger.info(
        "[API /reclamos/informe-atencion] codsede=%s | codsuc=%s | codcliente=%s | codreclamo=%s",
        request.codsede, request.codsuc, request.codcliente, request.codreclamo,
    )

    # --- 1. Búsqueda + creación de metadatos --------------------------------
    informe = await buscar_y_crear_informe_o_lanzar(
        request.codsede, request.codsuc, request.codreclamo, request.codcliente,
        token, request.sesion_id, request.creado_por, crear_adaptador_emapa(),
    )
    clasificacion = informe.clasificacion or ""

    # --- 2. Objetivos de investigación --------------------------------------
    await generar_objetivos(
        ObjetivosRequest(codreclamo=request.codreclamo, codsuc=request.codsuc, modelo=request.modelo), llm_router,
    )

    # --- 3. Análisis de los medios probatorios (EN PARALELO) ---------------
    req_medio = BuscarReclamoRequest(
        codsuc=request.codsuc,
        codreclamo=request.codreclamo,
        codcliente=request.codcliente,
        clasificacion=clasificacion,
        meses=request.meses,
        modelo=request.modelo,
    )
    medios_analizados, medios_omitidos = await analizar_medios_en_paralelo(
        req_medio, _MEDIOS_ANALIZABLES, crear_adaptador_emapa(), llm_router
    )

    # --- 4. Fundamentación normativa: selecciona los hallazgos determinantes y
    # redacta el párrafo que la conclusión consumirá (debe correr ANTES de la
    # conclusión; esta ya no vuelve a fundamentar por su cuenta).
    await fundamentar_normativa(
        InformeRequest(
            codreclamo=request.codreclamo,
            codsuc=request.codsuc,
            clasificacion=clasificacion,
            modelo=request.modelo,
        ),
        llm_router
    )

    # --- 5. Conclusión (veredicto + redacción sobre el párrafo) -------------
    conclusion_resp = await re_generar_conclusion(
        InformeRequest(
            codreclamo=request.codreclamo,
            codsuc=request.codsuc,
            clasificacion=clasificacion,
            modelo=request.modelo,
        ),
        llm_router
    )

    informe = informe_store.obtener(llave_de_peticion(informe_store, request.codreclamo, request.codsuc))
    tiempo = time.perf_counter() - t_inicio
    logger.info(
        "[API /reclamos/informe-atencion] COMPLETADO | analizados=%d | omitidos=%d | veredicto=%s | tiempo=%.2fs",
        len(medios_analizados), len(medios_omitidos),
        informe.veredicto if informe else None, tiempo,
    )
    logger.info("=" * 60)

    return InformeAutomaticoResponse(
        codreclamo=request.codreclamo,
        informe_texto=conclusion_resp.informe,
        veredicto=informe.veredicto if informe else None,
        estado_evaluacion=informe.estado_evaluacion if informe else "error_evaluacion",
        motivos_evaluacion=[asdict(m) for m in informe.motivos_evaluacion] if informe else [],
        mensaje_evaluacion=informe.mensaje_evaluacion if informe else None,
        medios_analizados=medios_analizados,
        medios_omitidos=medios_omitidos,
        tiempo=tiempo,
    )





@router.get("/en-memoria", response_model=ReclamosEnMemoriaResponse)
async def listar_reclamos_en_memoria() -> ReclamosEnMemoriaResponse:
    """
    Lista los reclamos de la EPS de la petición con un informe vivo en memoria del
    servidor (codreclamo + codsuc + codcliente + sesion_id). Es la fuente de verdad COMPARTIDA para reconstruir
    la cola del frontend: como la memoria del servidor es única, cualquier
    navegador que abra la app ve los reclamos en curso, sin depender de su
    localStorage (que es por-navegador). Lectura pura, sin token ni efectos.
    """
    return ReclamosEnMemoriaResponse(
        reclamos=[ReclamoEnMemoria(**metadato) for metadato in informe_store.listar_metadatos(eps_actual().codigo)]
    )


@router.get("/finalizados", response_model=ReclamosFinalizadosResponse)
def listar_reclamos_finalizados(
    response: Response,
    usuario: str | None = Query(
        None, max_length=100,
        description="Usuario creador exacto, sin distinguir mayúsculas. Omitir para todos.",
    ),
    codigo: str | None = Query(
        None, max_length=100, description="Coincidencia parcial literal del código de reclamo.",
    ),
    offset: int = Query(0, ge=0, description="Cantidad de atenciones que se omiten."),
    limite: int = Query(50, ge=1, le=100, description="Máximo de encabezados por página."),
    servicio: ConsultaCasosService = Depends(obtener_servicio_casos),
) -> ReclamosFinalizadosResponse:
    """Encabezados de atenciones finalizadas, del cierre más reciente al más antiguo.

    Cada caso conserva su ID, aunque el mismo reclamo se haya atendido varias
    veces. Consulta SQLite sin cargar informes ni reabrir atenciones. Incluye
    todos los cierres con estado finalizado, también los realizados desde la cola.
    Requiere la sesión EMAPA del router; no requiere configuración de inferencia.
    """
    response.headers["Cache-Control"] = "no-store"
    try:
        pagina = servicio.listar_finalizados(
            eps_codigo=eps_actual().codigo, usuario=usuario, codigo=codigo, offset=offset, limite=limite,
        )
    except ValueError as exc:
        raise HTTPException(
            status_code=422, detail=str(exc), headers={"Cache-Control": "no-store"},
        ) from None
    return ReclamosFinalizadosResponse.model_validate(pagina)


@router.get("/{codreclamo}/atencion", response_model=AbrirAtencionResponse)
async def abrir_atencion(
    codreclamo: str,
    caso_id: int | None = Query(
        None, ge=1, description="ID del caso finalizado a recuperar desde la BD, en solo lectura.",
    ),
    codcliente: str | None = Query(
        None, description="Código de cliente. Solo hace falta si el backend aún no tiene la atención.",
    ),
    codsede: str = Query("001"),
    codsuc: str = Query("001"),
    sesion_id: str | None = Query(
        None, description="Id de la pestaña del frontend (dueño de la atención si se crea aquí).",
    ),
    creado_por: str | None = Query(None, description="Usuario que inicia la atención."),
    token: str = Depends(requerir_token_emapa),
    informe: InformeAtencion | None = Depends(obtener_informe_para_consulta),
) -> AbrirAtencionResponse:
    """
    Abre un reclamo en UNA sola petición (cada viaje al servidor cuesta; antes
    eran tres: /informe, la búsqueda en SYSCO y /evidencias):

    - Con caso_id, recupera ese caso finalizado de SQLite ("finalizado"), sin
      consultar SYSCO, reabrirlo ni añadirlo a la memoria de atenciones abiertas.
    - Sin caso_id, si el backend ya tiene su atención, la devuelve tal cual ("existente"),
      sin consultar SYSCO ni comprobar el dueño: es lectura, como /informe.
    - Si no, busca el reclamo en SYSCO y crea su informe ("creado"), igual que
      GET /reclamo/{codsede}/{codsuc}/{codreclamo}/{codcliente}. No investiga:
      eso lo inicia el analista.

    Siempre incluye las evidencias. Con caso_id devuelve 404 si el caso no está
    finalizado o no corresponde al codreclamo, y nunca crea una atención nueva.
    Sin caso_id, 404 si no existe en SYSCO (o falta codcliente para buscarlo);
    409 si otra sesión lo creó a la vez.
    """
    t_inicio = time.perf_counter()
    datos = None
    estado = "finalizado" if caso_id is not None else "existente"
    if informe is None:
        if not codcliente:
            raise HTTPException(
                status_code=404,
                detail=(
                    f"No hay una atención en curso para el reclamo {codreclamo} y falta el "
                    "código de cliente para buscarlo en SYSCO."
                ),
            )
        try:
            datos = await run_in_threadpool(
                crear_adaptador_emapa().buscar_reclamo, codsede, codsuc, codreclamo, codcliente,
            )
        except EmapaSinDatosError:
            raise HTTPException(
                status_code=404,
                detail="No se encontró el reclamo en SYSCO. Verifica el código de reclamo y de cliente.",
            )
        try:
            informe = crear_informe_desde_datos(
                datos, codreclamo, codsuc, codcliente, token, sesion_id, creado_por,
            )
        except ReclamoEnAtencionError as e:
            raise HTTPException(status_code=409, detail=str(e))
        estado = "creado"

    completo = _informe_completo(codreclamo, informe, caso_id=caso_id)
    logger.info("[API /atencion] reclamo=%s | estado=%s | tiempo=%.2fs",
                codreclamo, estado, time.perf_counter() - t_inicio)
    return AbrirAtencionResponse(
        **completo.model_dump(),
        estado=estado,
        datos=datos,
        evidencias=construir_evidencias(informe, incluir_resumen=False),
    )


@router.get("/{codreclamo}/informe", response_model=InformeCompletoResponse)
async def obtener_informe_completo(
    codreclamo: str,
    caso_id: int | None = Query(None, ge=1, description="ID del caso finalizado a consultar."),
    informe: InformeAtencion = Depends(requerir_informe_para_consulta),
) -> InformeCompletoResponse:
    """
    Lectura pura del informe: sin caso_id usa la atención en memoria; con
    caso_id recupera ese histórico finalizado de SQLite. No crea ni reabre
    atenciones, no llama al LLM y no toca el dueño de la sesión. 404 si no existe
    el informe solicitado. Devuelve metadatos, bloques, objetivos y decisiones.
    """
    return _informe_completo(codreclamo, informe, caso_id=caso_id)


def _informe_completo(
    codreclamo: str, informe: InformeAtencion, *, caso_id: int | None = None,
) -> InformeCompletoResponse:
    """Estado completo del informe para el frontend (GET /informe y /atencion)."""
    resumenes = [
        ResumenMedio(
            medio_id=b.medio_id,
            medio_nombre=b.medio_nombre,
            resumen=b.resumen,
            datos=(datos_para_cliente(b.entidad, b.constataciones)
                   if b.medio_id == "tecnico_operacional" else b.entidad),
            problemas=[ProblemaNormadoSchema(**vars(p)) for p in b.problemas],
            constataciones=[ProblemaNormadoSchema(**vars(c)) for c in b.constataciones],
        )
        for b in informe.bloques
    ]
    problemas = [
        ProblemaInforme(
            medio_id=b.medio_id,
            tipo=p.tipo,
            detalle=p.detalle,
            id=p.id,
            clase=p.clase,
            seleccionado=p.seleccionado,
            articulos=p.articulos or [],
            accion=p.accion,
            responsable=p.responsable,
            base_legal=p.base_legal,
        )
        for b in informe.bloques
        # Todos los problemas, y de las constataciones solo las que sustentan la
        # fundamentación (seleccionadas): el resto ya va en `resumenes`.
        for p in [*b.problemas, *(c for c in b.constataciones if c.seleccionado)]
    ]

    return InformeCompletoResponse(
        codreclamo=codreclamo,
        caso_id=caso_id,
        estado_atencion="finalizado" if caso_id is not None else "en_atencion",
        solo_lectura=caso_id is not None,
        medios_probatorios=informe.medios_probatorios,
        informe=_metadata_informe(informe),
        objetivos=[ObjetivoInvestigacionSchema(**vars(o)) for o in informe.objetivos],
        resumenes=resumenes,
        ventana_meses=informe.ventana_meses,
        fundamentacion=informe.fundamentacion_normativa,
        estado_evaluacion=informe.estado_evaluacion,
        motivos_evaluacion=[asdict(m) for m in informe.motivos_evaluacion],
        mensaje_evaluacion=informe.mensaje_evaluacion,
        origen_decision=informe.origen_decision,
        historial_decisiones=informe.historial_decisiones,
        veredicto=informe.veredicto,
        dictamen=informe.dictamen,
        conclusion=informe.conclusion,
        problemas=problemas,
        conciliacion=(asdict(informe.propuesta_conciliacion) if informe.propuesta_conciliacion else None),
        propuesta_conciliacion=(
            informe.propuesta_conciliacion.propuesta_empresa
            if informe.propuesta_conciliacion else None
        ),
        resolucion=informe.resolucion,
        informe_texto=construir_texto_informe(informe),
    )


@router.get("/{codreclamo}/sustentacion", response_model=SustentacionResponse)
async def obtener_sustentacion(
    codreclamo: str,
    informe: InformeAtencion = Depends(requerir_informe_para_consulta),
) -> SustentacionResponse:
    """
    Ensambla el Informe de Sustentación del Régimen de Facturación a partir de
    lo ya analizado en memoria (tarjeta de lecturas + record de facturación +
    datos del reclamo). Lectura pura: no llama a EMAPA ni al LLM. Devuelve la
    estructura tabular que el frontend convierte en .docx. 404 si no hay informe
    en curso para el reclamo. Con caso_id, usa el caso finalizado de SQLite.
    """
    data = construir_sustentacion(informe)
    return SustentacionResponse(codreclamo=codreclamo, **asdict(data))




@router.delete("/{codreclamo}", response_model=FinalizarAtencionResponse)
async def finalizar_atencion(
    codreclamo: str,
    codsuc: str | None = Query(None, description="Sucursal. Solo hace falta si el reclamo está en más de una."),
) -> FinalizarAtencionResponse:
    """
    Cierra la atención de un reclamo: elimina su informe y el token EMAPA
    asociado de la memoria del servidor. Se llama al terminar el flujo
    completo (tras guardar la resolución), para no acumular en memoria
    informes de reclamos ya resueltos indefinidamente.
    """
    eliminado = informe_store.eliminar(llave_de_peticion(informe_store, codreclamo, codsuc))
    logger.info("[API DELETE /reclamos/%s] eliminado=%s", codreclamo, eliminado)
    return FinalizarAtencionResponse(codreclamo=codreclamo, eliminado=eliminado)

