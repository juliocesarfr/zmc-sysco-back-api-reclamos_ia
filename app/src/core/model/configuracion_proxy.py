"""Selección del combo activo, independiente del modo global de inferencia."""

from dataclasses import dataclass
from datetime import datetime


class ConflictoConfiguracionProxy(RuntimeError):
    """Otro administrador cambió la selección del combo activo."""


@dataclass(frozen=True)
class ConfiguracionProxy:
    """Un único combo seleccionado para cuando inferencia utilice Proxy.

    El estado inicial no tiene combo ni auditoría y utiliza revision=0.
    Una activación requiere combo, autor, fecha y revisión positiva. Esta
    revisión controla concurrencia; no guarda historial ni activa el modo
    global Proxy por sí misma.
    """

    combo_activo_id: str | None = None
    revision: int = 0
    actualizado_por: str | None = None
    actualizado_en: datetime | None = None

    def __post_init__(self) -> None:
        if type(self.revision) is not int or self.revision < 0:
            raise ValueError("La revisión del Proxy debe ser un entero no negativo.")

        if self.revision == 0:
            if (
                self.combo_activo_id is not None
                or self.actualizado_por is not None
                or self.actualizado_en is not None
            ):
                raise ValueError("La configuración inicial del Proxy no tiene combo activo ni auditoría.")
            return

        if not isinstance(self.combo_activo_id, str) or not self.combo_activo_id.strip():
            raise ValueError("Una configuración del Proxy publicada requiere un combo activo.")
        combo_id = self.combo_activo_id.strip()
        if len(combo_id) > 100 or any(ord(c) < 32 or ord(c) == 127 for c in combo_id):
            raise ValueError("El identificador del combo activo no es válido.")
        object.__setattr__(self, "combo_activo_id", combo_id)

        if not isinstance(self.actualizado_por, str) or not self.actualizado_por.strip():
            raise ValueError("El identificador de quien activó el combo es obligatorio.")
        autor = self.actualizado_por.strip()
        if len(autor) > 200 or any(ord(c) < 32 or ord(c) == 127 for c in autor):
            raise ValueError("El identificador de quien activó el combo no es válido.")
        object.__setattr__(self, "actualizado_por", autor)
        if (
            not isinstance(self.actualizado_en, datetime)
            or self.actualizado_en.tzinfo is None
            or self.actualizado_en.utcoffset() is None
        ):
            raise ValueError("La fecha de activación debe incluir zona horaria.")

    @property
    def tiene_combo_activo(self) -> bool:
        return self.combo_activo_id is not None
