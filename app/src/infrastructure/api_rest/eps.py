"""Detecta la EPS de cada petición por el origen del frontend."""

import logging

from fastapi import HTTPException, Request

from app.src.infrastructure.config.registro_eps import Eps, eps_ctx, obtener_registro

logger = logging.getLogger("api.eps")

EPS_NO_IDENTIFICADA = "No se pudo identificar la empresa de esta solicitud. Ingresa desde el sitio de tu empresa."
EPS_NO_REGISTRADA = "Este sitio no está autorizado para usar el asistente."


async def resolver_eps(request: Request) -> Eps:
    """Busca la EPS por el hostname de Origin o, si falta, el de Referer.

    Es async para que el ContextVar llegue al endpoint. Con una sola EPS
    configurada se usa siempre esa (despliegue de una empresa). Con varias, un origen ausente o no registrado se rechaza con 403.
    """
    registro = obtener_registro()
    origen = request.headers.get("origin")
    referer = request.headers.get("referer")
    eps = registro.buscar_por_origen(origen) or registro.buscar_por_origen(referer)
    if eps is None:
        unica = registro.unica
        if unica is None:
            hay_origen = bool((origen or referer or "").strip())
            logger.warning("[EPS] Origen no resuelto (origin=%r, referer=%r)", origen, referer)
            raise HTTPException(
                status_code=403,
                detail=EPS_NO_REGISTRADA if hay_origen else EPS_NO_IDENTIFICADA,
            )
        eps = unica
    eps_ctx.set(eps)
    return eps


def eps_actual() -> Eps:
    """EPS de la petición en curso; sin petición, la única configurada."""
    eps = eps_ctx.get()
    if eps is not None:
        return eps
    registro = obtener_registro()
    if registro.unica is not None:
        return registro.unica
    raise HTTPException(status_code=403, detail=EPS_NO_IDENTIFICADA)
