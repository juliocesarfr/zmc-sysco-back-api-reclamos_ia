"""Permiso común a los casos de uso de administración de inferencia."""

from collections.abc import Set


PERMISO_ADMINISTRAR_INFERENCIA = "administrar_inferencia"


class AdministracionInferenciaNoPermitida(PermissionError):
    """La identidad autenticada no tiene permiso para administrar inferencia."""


def exigir_administracion_inferencia(permisos: Set[str]) -> None:
    """Los permisos deben proceder de la identidad verificada por el backend."""
    if PERMISO_ADMINISTRAR_INFERENCIA not in permisos:
        raise AdministracionInferenciaNoPermitida(
            "No tienes permiso para administrar la inferencia.",
        )
