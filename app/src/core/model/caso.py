"""Encabezados de casos persistidos, sin cargar el cuerpo del informe."""

from dataclasses import dataclass
from datetime import datetime
from typing import Literal


@dataclass(frozen=True)
class EncabezadoCasoFinalizado:
    caso_id: int
    codreclamo: str
    suministro: str
    creado_por: str | None
    estado: Literal["finalizado"]
    actualizado_en: datetime


@dataclass(frozen=True)
class PaginaCasosFinalizados:
    reclamos: list[EncabezadoCasoFinalizado]
    total: int
    offset: int
    limite: int
