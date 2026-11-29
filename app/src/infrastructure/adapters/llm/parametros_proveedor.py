"""Parámetros no secretos y dirección efectiva de los proveedores concretos."""

import re
from collections.abc import Mapping


def normalizar_parametros_cloudflare(parametros: Mapping[str, str]) -> dict[str, str]:
    if set(parametros) - {"account_id", "tipo_token"}:
        raise ValueError("Cloudflare solo admite account_id y tipo_token como parámetros.")
    account_id = parametros.get("account_id", "").strip()
    if not re.fullmatch(r"[a-fA-F0-9]{32}", account_id):
        raise ValueError("Cloudflare requiere un Account ID de 32 caracteres hexadecimales.")
    tipo = parametros.get("tipo_token", "usuario").strip().lower()
    if tipo not in {"usuario", "cuenta"}:
        raise ValueError("El tipo de token de Cloudflare debe ser usuario o cuenta.")
    return {"account_id": account_id, "tipo_token": tipo}


def base_url_proveedor(
    proveedor: str, base_url_catalogo: str, parametros: Mapping[str, str],
) -> str:
    """Solo Cloudflare incorpora parámetros en la URL; nunca lee el .env.

    La URL del catálogo es configuración de servidor para los otros proveedores.
    La cuenta de un proveedor concreto siempre procede de la versión publicada.
    """
    if proveedor == "cloudflare":
        opciones = normalizar_parametros_cloudflare(parametros)
        return f"https://api.cloudflare.com/client/v4/accounts/{opciones['account_id']}/ai/v1"
    if parametros:
        raise ValueError("Este proveedor no admite parámetros adicionales.")
    if not base_url_catalogo:
        raise ValueError("El proveedor no tiene su dirección de servicio configurada.")
    return base_url_catalogo
