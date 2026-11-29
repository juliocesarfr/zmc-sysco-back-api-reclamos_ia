"""Comprobaciones autenticadas de solo lectura, sin usar el catálogo de modelos.

Se descartan los datos de cuenta/archivos recibidos; no se devuelven ni guardan.
Un 403 identifica una restricción de esta comprobación, no prueba que la clave
carezca de permisos de inferencia. No se ejecutan generaciones para validarla.
"""

from app.src.core.model.validacion_credencial import EstadoValidacionCredencial as Estado
from app.src.infrastructure.adapters.llm.validacion_credenciales.http import (
    interrumpir, obtener_json, resultado,
)


# Documentación de cada operación en API.md. Las direcciones son del servidor,
# nunca un endpoint de validación suministrado desde el navegador.
ENDPOINTS = {
    "groq": ("https://api.groq.com/openai/v1/files", {}),
    "mistral": ("https://api.mistral.ai/v1/files", {"page_size": 1}),
    "cerebras": ("https://api.cerebras.ai/v1/files", {"limit": 1}),
    "gemini": ("https://generativelanguage.googleapis.com/v1beta/files", {"pageSize": 1}),
    "deepseek": ("https://api.deepseek.com/user/balance", {}),
    "siliconflow": ("https://api.siliconflow.cn/v1/user/info", {}),
    "githubmodels": ("https://api.github.com/user", {}),
}


def validar_otro(proveedor: str, api_key: str):
    url, params = ENDPOINTS[proveedor]
    cuerpo = obtener_json(
        url, proveedor=proveedor, api_key=api_key, params=params,
        cabecera_clave="x-goog-api-key" if proveedor == "gemini" else "Authorization",
    )
    if proveedor in {"groq", "mistral", "cerebras"}:
        reconocida = isinstance(cuerpo.get("data"), list)
    elif proveedor == "gemini":
        # Una página sin archivos puede representarse con un objeto vacío.
        reconocida = not cuerpo or isinstance(cuerpo.get("files"), list)
    elif proveedor == "deepseek":
        reconocida = isinstance(cuerpo.get("is_available"), bool) and isinstance(cuerpo.get("balance_infos"), list)
    elif proveedor == "siliconflow":
        datos = cuerpo.get("data")
        reconocida = isinstance(datos, dict) and bool(datos.get("id"))
    else:
        reconocida = isinstance(cuerpo.get("id"), int) and isinstance(cuerpo.get("login"), str)
    if not reconocida:
        interrumpir(
            proveedor, Estado.NO_COMPROBADA,
            "La respuesta autenticada no tuvo el formato esperado para comprobar la credencial.",
        )
    mensaje = (
        "El proveedor reconoció la credencial mediante una operación autenticada de solo lectura. "
        "No se ha comprobado el permiso de inferencia, el modelo ni la cuota."
    )
    if proveedor == "deepseek" and cuerpo["is_available"] is False:
        mensaje = "DeepSeek reconoció la credencial, pero indica que el saldo no es suficiente para utilizar su API."
    return resultado(proveedor, Estado.VALIDA, mensaje)
