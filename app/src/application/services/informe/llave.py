"""Llave del caso de la petición en curso."""

from app.src.core.model.caso import LlaveCaso
from app.src.infrastructure.api_rest.eps import eps_actual


def llave_de_peticion(almacen, codreclamo: str, codsuc: str | None = None) -> LlaveCaso:
    """La EPS sale de la petición; ``codsuc`` es opcional y, si falta, el
    almacén busca el caso por (EPS, reclamo) o pide indicar la sucursal."""
    return almacen.resolver_llave(eps_actual().codigo, codreclamo, codsuc)
