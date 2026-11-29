"""Persistencia de conexiones de proveedores, separada de la selección global."""

from typing import Protocol

from app.src.core.model.configuracion_proveedor import (
    ConfiguracionProveedor,
    ConflictoConfiguracionProveedor,
)


class PuertoRepositorioConfiguracionProveedor(Protocol):
    def obtener(self, proveedor_id: str) -> ConfiguracionProveedor | None:
        """Conexión guardada del proveedor, aunque no esté seleccionado."""
        ...

    def listar(self) -> list[ConfiguracionProveedor]:
        """Resultados internos con credenciales cifradas, nunca respuestas de API."""
        ...

    def guardar(
        self, configuracion: ConfiguracionProveedor, *, version_esperada: int,
    ) -> None:
        """Comprueba la revisión y guarda la conexión en la misma transacción.

        0 exige que el proveedor no tenga configuración; la revisión nueva
        debe ser version_esperada + 1. Una carrera debe producir
        ConflictoConfiguracionProveedor sin sobrescribir datos ajenos.
        No modifica la selección global ni las conexiones de otros proveedores.
        """
        ...
