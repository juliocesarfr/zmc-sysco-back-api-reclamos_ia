"""Encabezados de casos persistidos, sin cargar el cuerpo del informe."""

from dataclasses import dataclass
from datetime import datetime
from typing import Literal, NamedTuple


class LlaveCaso(NamedTuple):
    """Identifica una atención: el mismo codreclamo puede repetirse entre EPS o
    entre sucursales de una EPS."""
    eps_codigo: str
    codsuc: str
    codreclamo: str


@dataclass(frozen=True)
class EncabezadoCasoFinalizado:
    caso_id: int
    codreclamo: str
    suministro: str
    creado_por: str | None
    estado: Literal["finalizado"]
    actualizado_en: datetime
    codsuc: str = ""


@dataclass(frozen=True)
class PaginaCasosFinalizados:
    reclamos: list[EncabezadoCasoFinalizado]
    total: int
    offset: int
    limite: int
