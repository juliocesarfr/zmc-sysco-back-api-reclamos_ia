"""Persistencia de la selección del combo activo, separada del modo global."""

from typing import Protocol

from app.src.core.model.configuracion_proxy import ConfiguracionProxy


class PuertoRepositorioConfiguracionProxy(Protocol):
    """Comparte base y transacción con los repositorios de combos y conexiones.

    El servicio abre la transacción; estas operaciones participan sin otro
    BEGIN ni commit propio. La ausencia de fila equivale a revisión cero.
    """

    def obtener(self) -> ConfiguracionProxy | None:
        """Obtiene la selección vigente, o None antes de inicializarla."""
        ...

    def guardar(
        self, configuracion: ConfiguracionProxy, *, revision_esperada: int,
    ) -> None:
        """Reemplaza la referencia al combo activo de forma atómica.

        La revisión nueva debe ser revision_esperada + 1. La comparación
        abarca también el estado inicial sin fila o con revisión cero.
        Un conflicto produce ConflictoConfiguracionProxy; el combo debe
        existir y tener modelos ordenados. No modifica el modo global de
        inferencia, no borra la selección anterior como paso intermedio y
        no permite volver a un estado sin combo activo.
        """
        ...
