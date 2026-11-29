"""Cloudflare: verifica el tipo de token y el acceso a la cuenta configurada."""

from collections.abc import Mapping

from app.src.core.model.validacion_credencial import (
    AlcanceValidacionCredencial as Alcance,
    EstadoValidacionCredencial as Estado,
)
from app.src.infrastructure.adapters.llm.validacion_credenciales.http import (
    interrumpir, obtener_json, resultado,
)


def validar_cloudflare(api_key: str, parametros: Mapping[str, str]):
    # Los tokens de usuario y de cuenta tienen endpoints distintos.
    # https://developers.cloudflare.com/api/resources/user/subresources/tokens/methods/verify/
    account = parametros["account_id"]
    raiz = "https://api.cloudflare.com/client/v4"
    ruta = "/user/tokens/verify" if parametros["tipo_token"] == "usuario" else f"/accounts/{account}/tokens/verify"
    cuerpo = obtener_json(raiz + ruta, proveedor="cloudflare", api_key=api_key)
    token = cuerpo.get("result")
    if cuerpo.get("success") is not True or not isinstance(token, dict):
        interrumpir("cloudflare", Estado.NO_COMPROBADA, "Cloudflare no confirmó el estado del token.")
    estado = token.get("status")
    if estado in {"expired", "disabled"}:
        interrumpir("cloudflare", Estado.RECHAZADA, "El token de Cloudflare está vencido o desactivado.")
    if estado != "active":
        interrumpir("cloudflare", Estado.NO_COMPROBADA, "Cloudflare no confirmó que el token esté activo.")
    # Solo lectura de metadatos de Workers AI; no lista modelos ni genera texto.
    # https://developers.cloudflare.com/api/resources/ai/subresources/finetunes/methods/list/
    acceso = obtener_json(
        f"{raiz}/accounts/{account}/ai/finetunes",
        proveedor="cloudflare", api_key=api_key, alcance=Alcance.ACCESO_SERVICIO,
    )
    if acceso.get("success") is not True or "result" not in acceso:
        interrumpir(
            "cloudflare", Estado.NO_COMPROBADA,
            "El token está activo, pero no se pudo confirmar el acceso a Workers AI en esta cuenta.",
            Alcance.ACCESO_SERVICIO,
        )
    return resultado(
        "cloudflare", Estado.VALIDA,
        "Token activo con acceso de lectura a Workers AI en la cuenta configurada. "
        "No se ha ejecutado inferencia ni comprobado el modelo o la cuota.",
        Alcance.ACCESO_SERVICIO,
    )
