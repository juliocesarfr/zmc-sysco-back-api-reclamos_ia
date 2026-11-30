"""Resultados de las consultas de atenciones ya persistidas."""

from dataclasses import dataclass
from datetime import date
from typing import Literal


AgrupacionAtenciones = Literal["dia", "semana", "mes"]


@dataclass(frozen=True)
class TotalesAtenciones:
    atenciones_finalizadas: int
    reclamos_unicos: int
    en_atencion: int


@dataclass(frozen=True)
class PuntoAtenciones:
    periodo: date
    atenciones_finalizadas: int
    reclamos_unicos: int


@dataclass(frozen=True)
class AtencionesUsuario:
    usuario: str | None
    atenciones_finalizadas: int
    reclamos_unicos: int
    en_atencion: int


@dataclass(frozen=True)
class DatosAtenciones:
    totales: TotalesAtenciones
    serie_temporal: list[PuntoAtenciones]
    por_usuario: list[AtencionesUsuario]
