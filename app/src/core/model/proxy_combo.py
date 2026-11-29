"""Combos del Proxy y modelos seleccionados, sin catálogos ni conexiones.

Cada elemento conserva el par proveedor/modelo y su posición global. Un
proveedor puede aparecer varias veces con modelos distintos. Las credenciales
pertenecen a ConfiguracionProveedor y nunca se copian en estas entidades.
"""

from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import datetime


class ConflictoComboProxy(RuntimeError):
    """El combo cambió mientras el administrador lo editaba."""


class ComboProxyActivoNoEditable(RuntimeError):
    """Es necesario activar otro combo antes de modificar o eliminar este."""


def _texto(valor: str, campo: str, longitud_maxima: int) -> str:
    if not isinstance(valor, str) or not valor.strip():
        raise ValueError(f"{campo} debe ser un texto no vacío.")
    valor = valor.strip()
    if len(valor) > longitud_maxima:
        raise ValueError(f"{campo} supera la longitud máxima de {longitud_maxima} caracteres.")
    if any(ord(caracter) < 32 or ord(caracter) == 127 for caracter in valor):
        raise ValueError(f"{campo} no admite caracteres de control.")
    return valor


def _fecha_con_zona(valor: datetime, campo: str) -> None:
    if (
        not isinstance(valor, datetime)
        or valor.tzinfo is None
        or valor.utcoffset() is None
    ):
        raise ValueError(f"{campo} debe incluir zona horaria.")


@dataclass(frozen=True)
class ModeloComboProxy:
    """Tarjeta seleccionada; nombre_modelo es una etiqueta, no un catálogo.

    La posición comienza en cero y expresa la prioridad entre TODOS los
    modelos del combo, sin agruparlos por proveedor. El código del modelo
    conserva sus mayúsculas originales.
    """

    proveedor_id: str
    modelo_id: str
    nombre_modelo: str
    posicion: int

    def __post_init__(self) -> None:
        proveedor_id = _texto(self.proveedor_id, "El proveedor", 100).lower()
        if proveedor_id in {"proxy", "local", "ollama"}:
            raise ValueError("Los combos del Proxy solo admiten proveedores externos.")
        object.__setattr__(self, "proveedor_id", proveedor_id)

        modelo_id = _texto(self.modelo_id, "El código del modelo", 512)
        if modelo_id.lower() == "auto":
            raise ValueError("Cada tarjeta del combo requiere un modelo explícito.")
        object.__setattr__(self, "modelo_id", modelo_id)
        object.__setattr__(
            self, "nombre_modelo", _texto(self.nombre_modelo, "El nombre del modelo", 512),
        )
        if type(self.posicion) is not int or self.posicion < 0:
            raise ValueError("La posición del modelo debe ser un entero no negativo.")


@dataclass(frozen=True)
class ComboProxy:
    """Estado actual de un combo guardado, sin historial de versiones.

    revision es un contador de concurrencia. Los borradores pueden estar
    vacíos; exigir_activable impide utilizarlos como combo activo. La
    existencia de las conexiones se comprueba en aplicación/persistencia.
    """

    id: str
    nombre: str
    revision: int
    creado_por: str
    creado_en: datetime
    actualizado_por: str
    actualizado_en: datetime
    items: tuple[ModeloComboProxy, ...] = field(default_factory=tuple)

    def __post_init__(self) -> None:
        object.__setattr__(self, "id", _texto(self.id, "El identificador del combo", 100))
        object.__setattr__(self, "nombre", _texto(self.nombre, "El nombre del combo", 100))
        if type(self.revision) is not int or self.revision < 1:
            raise ValueError("La revisión del combo debe ser un entero positivo.")
        object.__setattr__(self, "creado_por", _texto(self.creado_por, "El autor de creación", 200))
        object.__setattr__(
            self, "actualizado_por", _texto(self.actualizado_por, "El autor de actualización", 200),
        )
        _fecha_con_zona(self.creado_en, "La fecha de creación")
        _fecha_con_zona(self.actualizado_en, "La fecha de actualización")
        if self.actualizado_en < self.creado_en:
            raise ValueError("La actualización del combo no puede ser anterior a su creación.")

        if not isinstance(self.items, Sequence) or isinstance(self.items, (str, bytes, bytearray)):
            raise ValueError("Los modelos del combo deben ser una secuencia ordenada.")
        items = tuple(self.items)
        claves: set[tuple[str, str]] = set()
        for posicion, item in enumerate(items):
            if not isinstance(item, ModeloComboProxy):
                raise ValueError("Cada tarjeta debe ser un ModeloComboProxy.")
            if item.posicion != posicion:
                raise ValueError("Las posiciones del combo deben ser consecutivas desde cero y respetar la lista.")
            clave = (item.proveedor_id, item.modelo_id)
            if clave in claves:
                raise ValueError("El mismo modelo de un proveedor no puede repetirse en el combo.")
            claves.add(clave)
        # Copia defensiva: una lista de entrada no puede alterar un combo leído
        # por una petición que ya está utilizando sus modelos.
        object.__setattr__(self, "items", items)

    def exigir_activable(self) -> None:
        """Valida la regla local; no comprueba disponibilidad remota."""
        if not self.items:
            raise ValueError("No se puede activar un combo sin modelos.")

    def exigir_editable(self, combo_activo_id: str | None) -> None:
        """También se aplica al renombrado y a la eliminación del combo."""
        if self.id == combo_activo_id:
            raise ComboProxyActivoNoEditable(
                "Activa otro combo antes de modificar o eliminar el combo activo.",
            )
