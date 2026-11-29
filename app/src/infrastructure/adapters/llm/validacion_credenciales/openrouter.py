"""OpenRouter: consulta autenticada de la propia clave, sin listar modelos."""

from app.src.core.model.validacion_credencial import EstadoValidacionCredencial as Estado
from app.src.infrastructure.adapters.llm.validacion_credenciales.http import (
    interrumpir, obtener_json, resultado,
)


def validar_openrouter(api_key: str):
    # https://openrouter.ai/docs/api/api-reference/api-keys/get-current-api-key
    cuerpo = obtener_json(
        "https://openrouter.ai/api/v1/key", proveedor="openrouter", api_key=api_key,
    )
    datos = cuerpo.get("data")
    if not isinstance(datos, dict):
        interrumpir("openrouter", Estado.NO_COMPROBADA, "OpenRouter devolvió una respuesta de clave inesperada.")
    if datos.get("is_management_key") is True or datos.get("is_provisioning_key") is True:
        interrumpir(
            "openrouter", Estado.PERMISOS_INSUFICIENTES,
            "La clave es de administración. Configura una credencial de inferencia.",
        )
    return resultado(
        "openrouter", Estado.VALIDA,
        "OpenRouter reconoció la credencial. No se ha comprobado el modelo ni el saldo disponible.",
    )
