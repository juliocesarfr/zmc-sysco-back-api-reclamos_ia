"""Configuración guardada de un proveedor, independiente de la selección global.

El dominio conserva la credencial cifrada como un valor opaco. No descifra,
no consulta proveedores y no concede permisos administrativos.
"""

from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import datetime
from types import MappingProxyType


class ConflictoConfiguracionProveedor(RuntimeError):
    """La revisión guardada cambió mientras se editaba el proveedor."""


@dataclass(frozen=True)
class ConfiguracionProveedor:
    """Conexión guardada para un proveedor externo.

    No contiene un modelo ni un indicador de selección activa. La misma
    configuración podrá alimentar inferencia directa, descubrimiento y Proxy.
    version es un contador de concurrencia; no representa un historial.
    Guardar una credencial tampoco acredita que siga siendo válida.
    """

    proveedor_id: str
    api_key_cifrada: str = field(repr=False)
    version: int
    actualizado_por: str
    actualizado_en: datetime
    parametros_proveedor: Mapping[str, str] = field(default_factory=dict, hash=False)

    def __post_init__(self) -> None:
        if not isinstance(self.proveedor_id, str) or not self.proveedor_id.strip():
            raise ValueError("El identificador del proveedor es obligatorio.")
        proveedor_id = self.proveedor_id.strip().lower()
        if proveedor_id in {"proxy", "local", "ollama"}:
            raise ValueError("Proxy y Local no son proveedores externos configurables.")
        object.__setattr__(self, "proveedor_id", proveedor_id)

        if not isinstance(self.api_key_cifrada, str) or not self.api_key_cifrada.strip():
            raise ValueError("La credencial cifrada del proveedor es obligatoria.")

        if type(self.version) is not int or self.version < 1:
            raise ValueError("La revisión del proveedor debe ser un entero positivo.")
        if not isinstance(self.actualizado_por, str) or not self.actualizado_por.strip():
            raise ValueError("El identificador de quien guardó el proveedor es obligatorio.")
        object.__setattr__(self, "actualizado_por", self.actualizado_por.strip())
        if (
            not isinstance(self.actualizado_en, datetime)
            or self.actualizado_en.tzinfo is None
            or self.actualizado_en.utcoffset() is None
        ):
            raise ValueError("La fecha de actualización debe incluir zona horaria.")

        if not isinstance(self.parametros_proveedor, Mapping):
            raise ValueError("Los parámetros del proveedor deben ser un mapeo de textos.")
        parametros: dict[str, str] = {}
        for nombre, valor in self.parametros_proveedor.items():
            if not isinstance(nombre, str) or not nombre.strip():
                raise ValueError("El nombre de cada parámetro debe ser un texto no vacío.")
            if not isinstance(valor, str) or not valor.strip():
                raise ValueError("El valor de cada parámetro debe ser un texto no vacío.")
            nombre = nombre.strip()
            if nombre in parametros:
                raise ValueError("Los nombres de los parámetros no pueden repetirse.")
            parametros[nombre] = valor.strip()
        # Copia defensiva: ningún formulario u otra petición modifica esta
        # configuración a través del diccionario original o de sus elementos.
        object.__setattr__(self, "parametros_proveedor", MappingProxyType(parametros))
