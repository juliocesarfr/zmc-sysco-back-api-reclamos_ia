"""Persistencia de combos y sus tarjetas ordenadas."""

from typing import Protocol

from app.src.core.model.proxy_combo import ComboProxy


class PuertoRepositorioComboProxy(Protocol):
    """Participa en la transacción que abre el servicio de aplicación.

    Las lecturas reconstruyen nombre, auditoría y tarjetas de una misma
    copia. Las escrituras no abren otro BEGIN ni hacen commit independiente:
    la transacción exterior cubre también la selección del combo activo.
    """

    def obtener(self, combo_id: str) -> ComboProxy | None:
        """Obtiene el combo completo, con posiciones consecutivas desde cero."""
        ...

    def listar(self) -> list[ComboProxy]:
        """Devuelve los combos completos en un orden estable."""
        ...

    def guardar(self, combo: ComboProxy, *, revision_esperada: int) -> None:
        """Guarda nombre, auditoría y lista completa de modelos.

        0 exige creación; una revisión positiva exige que exista el combo
        con esa revisión. La nueva revisión debe incrementar en uno.
        Un conflicto produce ConflictoComboProxy y un combo activo produce
        ComboProxyActivoNoEditable. No deja tarjetas parcialmente guardadas.
        Las conexiones referenciadas deben existir, sin copiar sus claves.
        """
        ...

    def eliminar(self, combo_id: str, *, revision_esperada: int) -> None:
        """Elimina un combo inactivo y sus tarjetas comprobando su revisión.

        La comparación y la comprobación de inactividad se hacen dentro de
        la misma transacción. No cambia el combo activo ni la selección global.
        """
        ...
