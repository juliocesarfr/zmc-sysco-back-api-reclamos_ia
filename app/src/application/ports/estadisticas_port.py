"""Consultas agregadas sobre el historial, sin cargar informes en memoria."""

from typing import Protocol

from app.src.core.model.estadisticas import AgrupacionAtenciones, DatosAtenciones


class PuertoEstadisticasAtenciones(Protocol):
    def consultar_atenciones(
        self, desde_utc: str, hasta_utc_exclusivo: str,
        agrupacion: AgrupacionAtenciones, eps_codigo: str,
    ) -> DatosAtenciones:
        """Finalizadas de la EPS en el intervalo UTC y su carga abierta actual por creador."""
        ...
