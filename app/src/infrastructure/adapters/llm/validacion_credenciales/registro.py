"""Implementación del puerto y registro explícito de estrategias por proveedor."""

from collections.abc import Collection, Mapping

from app.src.core.model.validacion_credencial import (
    EstadoValidacionCredencial as Estado, ResultadoValidacionCredencial,
)
from app.src.infrastructure.adapters.llm.parametros_proveedor import normalizar_parametros_cloudflare
from app.src.infrastructure.adapters.llm.validacion_credenciales.cloudflare import validar_cloudflare
from app.src.infrastructure.adapters.llm.validacion_credenciales.http import ValidacionInterrumpida, resultado
from app.src.infrastructure.adapters.llm.validacion_credenciales.openrouter import validar_openrouter
from app.src.infrastructure.adapters.llm.validacion_credenciales.otros import ENDPOINTS, validar_otro


# No se utiliza un catálogo público para dar por buena una API key ni se inventa
# un endpoint privado. Estas integraciones requieren otra estrategia documentada.
SIN_COMPROBACION = {
    "opencode": "No se implementó una comprobación independiente para las claves de OpenCode Zen.",
    "plugsky": "No se implementó una comprobación independiente para las claves de Plugsky.",
}


def metadatos_validacion(proveedor: str) -> dict:
    disponible = proveedor in {"openrouter", "cloudflare"} or proveedor in ENDPOINTS
    return {
        "validacion_credencial_disponible": disponible,
        "motivo_validacion_no_disponible": None if disponible else SIN_COMPROBACION.get(
            proveedor, "Este modo no utiliza la validación de credenciales externas.",
        ),
        "parametros_requeridos": ["account_id"] if proveedor == "cloudflare" else [],
        "parametros_predeterminados": {"tipo_token": "usuario"} if proveedor == "cloudflare" else {},
        "opciones_parametros": {"tipo_token": ["usuario", "cuenta"]} if proveedor == "cloudflare" else {},
    }


class RegistroValidacionCredenciales:
    def __init__(self, proveedores: Collection[str]):
        self._proveedores = frozenset(proveedores)

    def normalizar_parametros(
        self, *, proveedor: str, parametros_proveedor: Mapping[str, str],
    ) -> Mapping[str, str]:
        if proveedor not in self._proveedores:
            raise ValueError("Proveedor de inferencia desconocido.")
        if proveedor == "cloudflare":
            return normalizar_parametros_cloudflare(parametros_proveedor)
        if parametros_proveedor:
            raise ValueError("Este proveedor no admite parámetros adicionales.")
        return {}

    def validar(
        self, *, proveedor: str, api_key: str,
        parametros_proveedor: Mapping[str, str],
    ) -> ResultadoValidacionCredencial:
        parametros = self.normalizar_parametros(
            proveedor=proveedor, parametros_proveedor=parametros_proveedor,
        )
        try:
            if proveedor == "openrouter":
                return validar_openrouter(api_key)
            if proveedor == "cloudflare":
                return validar_cloudflare(api_key, parametros)
            if proveedor in ENDPOINTS:
                return validar_otro(proveedor, api_key)
            return resultado(
                proveedor, Estado.NO_COMPROBADA,
                SIN_COMPROBACION.get(proveedor, "Este proveedor no tiene una estrategia de validación independiente."),
            )
        except ValidacionInterrumpida as exc:
            return exc.resultado
