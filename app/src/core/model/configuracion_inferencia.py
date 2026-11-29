"""Selección global de inferencia, separada de las conexiones de proveedores.

Este modelo indica qué proveedor y modelo utilizan las sesiones. Las claves
y parámetros pertenecen a ConfiguracionProveedor y no se duplican aquí.
"""

from dataclasses import dataclass
from datetime import datetime


PROVEEDOR_PROXY = "proxy"
PROVEEDOR_LOCAL = "local"


@dataclass(frozen=True)
class ConfiguracionInferencia:
    """Selección publicada para todas las sesiones.

    Proxy no fija un modelo. Local y los proveedores directos requieren un
    modelo explícito. La existencia de la configuración de un proveedor
    directo se comprueba en aplicación/persistencia, no mediante red aquí.

    version sigue siendo el contador de concurrencia de la selección global;
    es independiente de la revisión de cada ConfiguracionProveedor.
    """

    proveedor: str
    modelo: str | None
    version: int
    actualizado_por: str
    actualizado_en: datetime

    def __post_init__(self) -> None:
        if not isinstance(self.proveedor, str) or not self.proveedor.strip():
            raise ValueError("El proveedor de inferencia es obligatorio.")
        object.__setattr__(self, "proveedor", self.proveedor.strip().lower())

        if self.modelo is not None:
            if not isinstance(self.modelo, str) or not self.modelo.strip():
                raise ValueError("El modelo debe ser un identificador no vacío o None.")
            # Los identificadores de modelo conservan sus mayúsculas originales.
            object.__setattr__(self, "modelo", self.modelo.strip())

        if type(self.version) is not int or self.version < 1:
            raise ValueError("La revisión de la selección debe ser un entero positivo.")
        if not isinstance(self.actualizado_por, str) or not self.actualizado_por.strip():
            raise ValueError("El identificador de quien estableció la selección es obligatorio.")
        object.__setattr__(self, "actualizado_por", self.actualizado_por.strip())
        if (
            not isinstance(self.actualizado_en, datetime)
            or self.actualizado_en.tzinfo is None
            or self.actualizado_en.utcoffset() is None
        ):
            raise ValueError("La fecha de actualización debe incluir zona horaria.")

        if self.es_proxy:
            if self.modelo is not None:
                raise ValueError("Proxy administra sus propios modelos.")
        elif self.modelo is None or self.modelo.lower() == "auto":
            raise ValueError("Un proveedor concreto requiere un modelo explícito.")

    @property
    def es_proxy(self) -> bool:
        return self.proveedor == PROVEEDOR_PROXY

    @property
    def es_local(self) -> bool:
        return self.proveedor == PROVEEDOR_LOCAL

    @property
    def requiere_api_key(self) -> bool:
        """La conexión externa requiere una credencial guardada por separado."""
        return not self.es_proxy and not self.es_local
