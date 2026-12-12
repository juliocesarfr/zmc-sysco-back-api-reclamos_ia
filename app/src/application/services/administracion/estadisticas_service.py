"""Períodos y agrupaciones para las estadísticas operativas de Yumi."""

from datetime import date, datetime, time, timedelta, timezone

from app.src.application.ports.estadisticas_port import PuertoEstadisticasAtenciones
from app.src.core.model.estadisticas import (
    AgrupacionAtenciones, PuntoAtenciones,
)


# Los límites y agrupaciones usan el horario de Lima (UTC-05:00), nunca la
# zona horaria del host. No se requieren paquetes nuevos de zonas horarias.
ZONA_LIMA = timezone(timedelta(hours=-5), name="America/Lima")


def inicio_periodo(fecha: date, agrupacion: AgrupacionAtenciones) -> date:
    if agrupacion == "semana":
        return fecha - timedelta(days=fecha.weekday())
    if agrupacion == "mes":
        return fecha.replace(day=1)
    return fecha


def siguiente_periodo(fecha: date, agrupacion: AgrupacionAtenciones) -> date:
    if agrupacion == "mes":
        return (fecha.replace(day=28) + timedelta(days=4)).replace(day=1)
    return fecha + timedelta(days=7 if agrupacion == "semana" else 1)


class EstadisticasAtencionesService:
    def __init__(self, repositorio: PuertoEstadisticasAtenciones):
        self.repositorio = repositorio

    def consultar(
        self, desde: date | None, hasta: date | None,
        agrupacion: AgrupacionAtenciones, eps_codigo: str,
    ) -> dict:
        hoy = datetime.now(ZONA_LIMA).date()
        hasta = hasta or hoy
        desde = desde or hasta.replace(day=1)
        if desde > hasta:
            raise ValueError("La fecha desde no puede ser posterior a hasta.")
        if (hasta - desde).days >= 3660:
            raise ValueError("El intervalo no puede superar 3660 días.")
        # Evita desbordamientos al obtener el límite exclusivo y el siguiente
        # período. Las fechas de almacenamiento son UTC, con formato SQLite.
        if hasta.year >= 9999:
            raise ValueError("La fecha hasta debe ser anterior al año 9999.")
        desde_utc = datetime.combine(desde, time.min, ZONA_LIMA).astimezone(timezone.utc)
        hasta_utc = datetime.combine(
            hasta + timedelta(days=1), time.min, ZONA_LIMA,
        ).astimezone(timezone.utc)
        datos = self.repositorio.consultar_atenciones(
            desde_utc.replace(tzinfo=None).isoformat(sep=" ", timespec="seconds"),
            hasta_utc.replace(tzinfo=None).isoformat(sep=" ", timespec="seconds"), agrupacion,
            eps_codigo,
        )

        por_periodo = {p.periodo: p for p in datos.serie_temporal}
        serie = []
        periodo = inicio_periodo(desde, agrupacion)
        while periodo <= hasta:
            serie.append(por_periodo.get(periodo, PuntoAtenciones(periodo, 0, 0)))
            periodo = siguiente_periodo(periodo, agrupacion)
        return {
            "desde": desde,
            "hasta": hasta,
            "agrupacion": agrupacion,
            "totales": datos.totales,
            "serie_temporal": serie,
            "por_usuario": datos.por_usuario,
            "generado_en": datetime.now(timezone.utc),
        }
