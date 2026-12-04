"""Puerto de persistencia de la memoria del caso (InformeAtencion)."""

from typing import Protocol

from app.src.core.model.caso import PaginaCasosFinalizados
from app.src.core.model.informe_atencion import InformeAtencion


class PuertoRepositorioCasos(Protocol):

    def guardar(self, informe: InformeAtencion) -> None:
        """Sincroniza el estado completo del informe en curso. Debe ser
        idempotente: guardar dos veces el mismo estado no crea versiones."""
        ...

    def cargar_abiertos(self) -> list[InformeAtencion]:
        """Informes cuya atención sigue abierta (para reconstruir la memoria
        del servidor al arrancar)."""
        ...

    def listar_finalizados(
        self, *, usuario: str | None, codigo: str | None,
        offset: int, limite: int,
    ) -> PaginaCasosFinalizados:
        """Encabezados de atenciones finalizadas, ordenados por cierre reciente.

        El total corresponde a los filtros, antes de aplicar la paginación.
        No reconstruye informes ni modifica la memoria de atenciones abiertas.
        """
        ...

    def recuperar_finalizado(self, caso_id: int, codreclamo: str) -> InformeAtencion | None:
        """Reconstruye el caso finalizado con ese ID y código, o devuelve None.

        No lo reabre ni lo incorpora al almacén de atenciones en curso.
        """
        ...

    def cerrar(self, codreclamo: str, descartar: bool = False) -> None:
        """Cierra la atención abierta del reclamo. ``descartar=True`` la borra
        por completo (inicio fallido); si no, se conserva como finalizada."""
        ...
