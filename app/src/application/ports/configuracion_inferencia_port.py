"""Contratos para seleccionar inferencia y leer sus conexiones consistentemente."""

from typing import ContextManager, Protocol

from app.src.core.model.configuracion_inferencia import ConfiguracionInferencia


class ConflictoConfiguracionInferencia(RuntimeError):
    """La selección global cambió mientras el administrador la editaba."""


class PuertoRepositorioConfiguracionInferencia(Protocol):
    def obtener(self) -> ConfiguracionInferencia | None:
        """Selección global vigente, o None antes de establecerla."""
        ...

    def guardar(
        self, configuracion: ConfiguracionInferencia, *, version_esperada: int,
    ) -> None:
        """Comprueba la revisión y escribe la selección de forma ATÓMICA.

        0 exige que no exista selección. La revisión nueva debe ser
        version_esperada + 1. Un proveedor externo debe tener su conexión
        guardada; guardar la selección no copia claves ni parámetros.
        Al establecer Proxy, comprueba que exista un combo activo no vacío
        dentro de la misma transacción de escritura de la selección global.
        """
        ...


class PuertoCatalogoSeleccionInferencia(Protocol):
    def validar_seleccion(self, proveedor: str, modelo: str | None) -> None:
        """Valida proveedor/modelo concretos sin modificar sus credenciales.

        La implementación conoce los proveedores admitidos y los modelos
        locales instalados. Proxy administra su propia selección de modelos.
        """
        ...


class PuertoTransaccionesInferencia(Protocol):
    def transaccion(self, *, escritura: bool = True) -> ContextManager[object]:
        """Agrupa operaciones sobre la misma base sin exponer su tecnología.

        Para lectura, mantiene una copia consistente mientras se obtiene la
        selección y su conexión. Los repositorios inyectados deben participar
        en esa misma transacción. El servicio no usa el objeto entregado por
        el contexto ni conoce conexiones SQL.
        """
        ...
