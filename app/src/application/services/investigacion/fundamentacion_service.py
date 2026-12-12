"""Servicio de aplicación para la FUNDAMENTACIÓN NORMATIVA.

Dos modos, sobre el mismo endpoint:

  - AUTOMÁTICO (request.seleccion is None): el LLM selecciona los 1-3 problemas
    determinantes de los medios determinantes; por cada uno se recuperan sus
    artículos (RAG) y otro paso (`marcar_aplica`) marca cuáles regulan el
    problema; se redacta el párrafo con los artículos que aplican.

  - MANUAL (request.seleccion presente): NO se usa el selector por LLM. Se usan
    exactamente los problemas que el usuario marcó como determinantes en el
    front. Para cada uno: si trae artículos curados, se usan tal cual; si no
    (problema recién marcado), se recuperan por RAG + `marcar_aplica`. El párrafo
    usa solo los artículos con `aplica=true`.

Al front se le envía la lista COMPLETA de problemas de los medios determinantes
(con `seleccionado`) para las tarjetas; los artículos van solo en los
seleccionados. El párrafo se guarda en `informe.fundamentacion_normativa`.
"""

import asyncio
import time
import json
import logging

from fastapi import HTTPException
from fastapi.responses import StreamingResponse
from starlette.concurrency import run_in_threadpool

from app.src.application.services.llm.llm_router_service import LlmRouterService
from app.src.application.services.informe.evidencias import evento_evidencias
from app.src.application.services.informe.informe_store import informe_store
from app.src.application.services.informe.llave import llave_de_peticion
from app.src.application.usecase.pasos.fundamentacion import PasoFundamentacion, situacion_del_caso, premisa_no_cumplida
from app.src.infrastructure.adapters.qdrant_adapter import QdrantAdapter
from app.src.infrastructure.api_rest.schemas.investigacion import InformeRequest

logger = logging.getLogger("services.fundamentacion_service")


def _crear_paso(llm_router: LlmRouterService, modelo: str | None) -> PasoFundamentacion:
    return PasoFundamentacion(qdrant=QdrantAdapter(), llm_router=llm_router, model=modelo)


def _candidatos_payload(informe) -> list[dict]:
    """Lista COMPLETA de hechos candidatos (tarjetas del front): los de los
    medios determinantes y los del mes reclamado, con `seleccionado` ya
    resuelto por la selección."""
    nombres = {b.medio_id: b.medio_nombre for b in informe.bloques}
    out: list[dict] = []
    for medio_id, p in PasoFundamentacion.candidatos(informe):
        out.append({
            "medio_id": medio_id,
            "medio_nombre": nombres.get(medio_id, medio_id),
            "id": p.id,
            "clase": p.clase,
            "tipo": p.tipo,
            "detalle": p.detalle,
            "seleccionado": p.seleccionado,
            "articulos": p.articulos or [],
        })
    return out


def _medio_por_problema(informe) -> dict[int, str]:
    """id(problema) -> medio_id, para etiquetar los eventos de artículos."""
    m: dict[int, str] = {}
    for bloque in informe.bloques:
        for p in bloque.hechos:
            m[id(p)] = bloque.medio_id
    return m


def _limpiar_seleccion(informe) -> None:
    """Resetea `seleccionado`/`articulos` de todos los hechos antes de
    re-seleccionar (permite re-fundamentar sin arrastrar una corrida anterior,
    incluso si cambiaron los objetivos determinantes)."""
    for bloque in informe.bloques:
        for p in bloque.hechos:
            p.seleccionado = False
            p.articulos = []


def _aplicar_seleccion_manual(informe, seleccion) -> list[tuple]:
    """Aplica la selección manual del front (por `medio_id`+`detalle`): marca
    `seleccionado` y fija los artículos curados provistos. Devuelve una lista de
    tuplas (problema, needs_rag), donde needs_rag=True si el item no trajo
    artículos (problema recién marcado, hay que recuperarlos)."""
    situacion = situacion_del_caso(informe)
    _limpiar_seleccion(informe)
    idx: dict[tuple[str, str], object] = {}
    for bloque in informe.bloques:
        for p in bloque.hechos:
            idx[(bloque.medio_id, p.detalle)] = p

    pares: list[tuple] = []
    for item in seleccion:
        problema = idx.get((item.medio_id, item.detalle))
        if problema is None:
            logger.warning(
                "[FUNDAMENTACION] selección manual sin match: medio=%s detalle=%s",
                item.medio_id, item.detalle,
            )
            continue
        problema.seleccionado = True
        if item.articulos is None:
            pares.append((problema, True))
        else:
            problema.articulos = [a.model_dump() for a in item.articulos]
            for articulo in problema.articulos:
                if premisa_no_cumplida(articulo, situacion):
                    articulo["aplica"] = False
            pares.append((problema, False))
    return pares


def _rag_y_marcar(fundamentador: PasoFundamentacion, problema, clasificacion: str, motivo: str,
                  situacion: dict | None = None, codreclamo: str | None = None) -> list[dict]:
    """RAG de los artículos + relevancia (`marcar_aplica`) en un solo paso
    bloqueante (para un único run_in_threadpool). `situacion` (ver
    situacion_del_caso) ajusta la query y descarta los artículos cuya premisa
    no se cumple en el caso. No modifica `problema`: quien llama asigna el
    resultado, así varias llamadas pueden correr a la vez."""
    t0 = time.perf_counter()
    raw = fundamentador.buscar_articulos(problema, motivo, situacion)
    t_rag = time.perf_counter() - t0
    payload = fundamentador.marcar_aplica(problema, raw, clasificacion, motivo, situacion,
                                          codreclamo=codreclamo)
    logger.info(
        "[TIEMPOS] fundamentacion.articulos | reclamo=%s | hecho=%s | rag=%.2fs | llm=%.2fs | "
        "recuperados=%d | aplican=%d",
        codreclamo, problema.id or problema.tipo, t_rag, time.perf_counter() - t0 - t_rag,
        len(raw), sum(1 for a in payload if a.get("aplica")),
    )
    return payload


def _lanzador(fundamentador, informe, clasificacion: str, motivo: str):
    """Devuelve una función que lanza, en segundo plano, la búsqueda +
    relevancia de UN hecho. Cada hecho es independiente: usa solo su propio
    texto y la situación del caso, que se calcula una vez y no cambia durante
    el paso; por eso el resultado es el mismo que en serie, solo antes."""
    situacion = situacion_del_caso(informe)

    def lanzar(problema) -> asyncio.Future:
        return asyncio.ensure_future(run_in_threadpool(
            _rag_y_marcar, fundamentador, problema, clasificacion, motivo, situacion,
            informe.reclamo,
        ))
    return lanzar


async def _cancelar(tareas: list) -> None:
    """Si el paso falla a medias, no deja búsquedas huérfanas corriendo."""
    pendientes = [t for t in tareas if t is not None and not t.done()]
    for t in pendientes:
        t.cancel()
    if pendientes:
        await asyncio.gather(*pendientes, return_exceptions=True)


def _log_tiempos(codreclamo, modo: str, n: int, t_inicio: float,
                 t_articulos: float, t_parrafo: float) -> None:
    """Una línea por fundamentación con el reparto del tiempo: es la que
    permite ver qué parte conviene optimizar."""
    total = time.perf_counter() - t_inicio
    logger.info(
        "[TIEMPOS] fundamentacion | reclamo=%s | modo=%s | hechos=%d | seleccion=%.2fs | "
        "articulos=%.2fs | parrafo=%.2fs | total=%.2fs",
        codreclamo, modo, n, total - t_articulos - t_parrafo, t_articulos, t_parrafo, total,
    )


async def _seleccionar_y_lanzar(informe, request, fundamentador, clasificacion: str,
                                motivo: str, tareas: list) -> list:
    """Resuelve los hechos a fundamentar y lanza la búsqueda de sus artículos.
    Devuelve los hechos seleccionados y deja en ``tareas`` (que recibe vacía)
    una tarea por hecho, en el mismo orden (None si ya trae artículos curados).
    - manual (request.seleccion presente): la selección del usuario.
    - automático: los hechos que entran por regla se empiezan a buscar YA,
      mientras el LLM elige los adicionales; estos se lanzan al terminar."""
    lanzar = _lanzador(fundamentador, informe, clasificacion, motivo)
    if request.seleccion is not None:
        pares = _aplicar_seleccion_manual(informe, request.seleccion)
        tareas.extend(lanzar(p) if needs_rag else None for p, needs_rag in pares)
        return [p for p, _ in pares]

    _limpiar_seleccion(informe)
    adelantadas = {id(p): lanzar(p) for p in PasoFundamentacion.hechos_fijos(informe)}
    tareas.extend(adelantadas.values())   # para cancelarlas si la selección falla
    seleccionados = await run_in_threadpool(fundamentador.seleccionar_determinantes, informe)
    tareas.clear()
    tareas.extend(adelantadas.pop(id(p), None) or lanzar(p) for p in seleccionados)
    # No debería quedar ninguna (los fijos siempre se seleccionan); por si acaso.
    for sobrante in adelantadas.values():
        sobrante.cancel()
    return seleccionados


def fundamentar_normativa_stream(
    request: InformeRequest, llm_router: LlmRouterService,
) -> StreamingResponse:
    """Fundamentación normativa en streaming (NDJSON). Emite `candidatos`
    (tarjetas con flag), `articulos` (por seleccionado, con `aplica`) y
    `fundamentacion` (el párrafo final, que se guarda en el informe)."""

    llave = llave_de_peticion(informe_store, request.codreclamo, request.codsuc)

    async def generador():
        t_inicio = time.perf_counter()
        modo = "manual" if request.seleccion is not None else "auto"
        logger.info("=" * 60)
        logger.info(
            "[API /investigacion/fundamentar-normativa/stream] codreclamo=%s | modo=%s",
            request.codreclamo, modo,
        )

        informe = informe_store.obtener(llave)
        if informe is None:
            yield json.dumps({
                "evento": "error",
                "error": (
                    f"No hay un informe en curso para el reclamo {request.codreclamo}. "
                    "Busque el reclamo y analice los medios antes de fundamentar."
                ),
            }, ensure_ascii=False) + "\n"
            return
        if not informe.objetivos:
            yield json.dumps({
                "evento": "error",
                "error": "El informe no tiene objetivos. Ejecute /investigacion/objetivos primero.",
            }, ensure_ascii=False) + "\n"
            return

        informe_store.invalidar_decision(
            llave, "regeneración de fundamentación normativa",
        )

        clasificacion = request.clasificacion or informe.clasificacion or ""
        motivo = informe.motivo or ""
        fundamentador = _crear_paso(llm_router, request.modelo)

        tareas: list = []
        try:
            # --- Paso 1: selección (auto por LLM o manual del front) ----------
            # La búsqueda de artículos de cada hecho arranca en cuanto se sabe
            # que entra (los fijos, durante la selección del LLM).
            seleccionados = await _seleccionar_y_lanzar(
                informe, request, fundamentador, clasificacion, motivo, tareas,
            )
            t_seleccion = time.perf_counter()

            # Lista completa de tarjetas (con seleccionado ya resuelto).
            yield json.dumps({
                "evento": "candidatos",
                "problemas": _candidatos_payload(informe),
            }, ensure_ascii=False) + "\n"

            if not seleccionados:
                informe.fundamentacion_normativa = None
                tiempo = time.perf_counter() - t_inicio
                yield json.dumps({
                    "evento": "fundamentacion",
                    "codreclamo": request.codreclamo,
                    "fundamentacion": None,
                    "tiempo": tiempo,
                }, ensure_ascii=False) + "\n"
                ev = evento_evidencias(informe, "fundamentacion")
                if ev:
                    yield json.dumps(ev, ensure_ascii=False) + "\n"
                logger.info(
                    "[API /investigacion/fundamentar-normativa/stream] Sin problemas determinantes | tiempo=%.2fs",
                    tiempo,
                )
                logger.info("=" * 60)
                return

            # --- Paso 2: artículos por seleccionado ---------------------------
            # Tarea None → ya vienen curados del front. Las búsquedas ya están
            # en marcha; los eventos salen en el orden de siempre.
            medio_por_prob = _medio_por_problema(informe)
            for problema, tarea in zip(seleccionados, tareas):
                if tarea is not None:
                    problema.articulos = await tarea
                yield json.dumps({
                    "evento": "articulos",
                    "medio_id": medio_por_prob.get(id(problema)),
                    "detalle": problema.detalle,
                    "articulos": problema.articulos,
                }, ensure_ascii=False) + "\n"
            # Lo que se esperó DESPUÉS de la selección (lo adelantado no cuenta).
            t_articulos = time.perf_counter() - t_seleccion

            # --- Paso 3: redacción del párrafo (solo artículos que aplican) ---
            t_parrafo = time.perf_counter()
            parrafo = await run_in_threadpool(
                fundamentador.redactar_parrafo, seleccionados, motivo, clasificacion,
                informe.reclamo,
            )
            informe.fundamentacion_normativa = parrafo or None
            _log_tiempos(request.codreclamo, modo, len(seleccionados), t_inicio,
                         t_articulos, time.perf_counter() - t_parrafo)

            tiempo = time.perf_counter() - t_inicio
            yield json.dumps({
                "evento": "fundamentacion",
                "codreclamo": request.codreclamo,
                "fundamentacion": parrafo,
                "tiempo": tiempo,
            }, ensure_ascii=False) + "\n"
            ev = evento_evidencias(informe, "fundamentacion")
            if ev:
                yield json.dumps(ev, ensure_ascii=False) + "\n"

            logger.info(
                "[API /investigacion/fundamentar-normativa/stream] COMPLETADO | modo=%s | seleccionados=%d | tiempo=%.2fs",
                modo, len(seleccionados), tiempo,
            )
            logger.info("=" * 60)
        except Exception as e:  # noqa: BLE001
            logger.exception("[API /investigacion/fundamentar-normativa/stream] ERROR")
            yield json.dumps({"evento": "error", "error": str(e)}, ensure_ascii=False) + "\n"
        finally:
            # Error o cliente desconectado: no deja búsquedas huérfanas.
            await _cancelar(tareas)

    return StreamingResponse(generador(), media_type="application/x-ndjson")


async def fundamentar_normativa_sync(
    request: InformeRequest, llm_router: LlmRouterService,
) -> dict:
    """Versión sin streaming (automatización). Genera y guarda el párrafo y
    devuelve un dict con el resultado para que el endpoint arme el response."""
    t_inicio = time.perf_counter()
    logger.info("=" * 60)
    logger.info("[API /investigacion/fundamentar-normativa] codreclamo=%s", request.codreclamo)

    llave = llave_de_peticion(informe_store, request.codreclamo, request.codsuc)
    informe = informe_store.obtener(llave)
    if not informe:
        raise HTTPException(status_code=404, detail=f"No hay informe en curso para {request.codreclamo}")
    if not informe.objetivos:
        raise HTTPException(
            status_code=400,
            detail="El informe no tiene objetivos. Ejecute /investigacion/objetivos primero.",
        )

    informe_store.invalidar_decision(
        llave, "regeneración de fundamentación normativa",
    )

    clasificacion = request.clasificacion or informe.clasificacion or ""
    motivo = informe.motivo or ""
    fundamentador = _crear_paso(llm_router, request.modelo)

    tareas: list = []
    try:
        seleccionados = await _seleccionar_y_lanzar(
            informe, request, fundamentador, clasificacion, motivo, tareas,
        )
        if not seleccionados:
            informe.fundamentacion_normativa = None
            tiempo = time.perf_counter() - t_inicio
            logger.info("[API /investigacion/fundamentar-normativa] Sin problemas determinantes | tiempo=%.2fs", tiempo)
            logger.info("=" * 60)
            return {"codreclamo": request.codreclamo, "fundamentacion": None, "tiempo": tiempo}

        t_seleccion = time.perf_counter()
        for problema, tarea in zip(seleccionados, tareas):
            if tarea is not None:
                problema.articulos = await tarea
    finally:
        await _cancelar(tareas)
    t_articulos = time.perf_counter() - t_seleccion
    t_parrafo = time.perf_counter()
    parrafo = await run_in_threadpool(
        fundamentador.redactar_parrafo, seleccionados, motivo, clasificacion, informe.reclamo,
    )
    informe.fundamentacion_normativa = parrafo or None
    _log_tiempos(request.codreclamo, "auto" if request.seleccion is None else "manual",
                 len(seleccionados), t_inicio, t_articulos, time.perf_counter() - t_parrafo)

    tiempo = time.perf_counter() - t_inicio
    logger.info(
        "[API /investigacion/fundamentar-normativa] COMPLETADO | seleccionados=%d | tiempo=%.2fs",
        len(seleccionados), tiempo,
    )
    logger.info("=" * 60)
    return {
        "codreclamo": request.codreclamo,
        "fundamentacion": parrafo,
        "tiempo": tiempo,
    }
