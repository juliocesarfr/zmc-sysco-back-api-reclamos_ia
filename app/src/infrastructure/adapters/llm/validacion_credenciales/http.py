"""Transporte de validación: solo GET, sin redirecciones ni claves en la URL."""

from collections.abc import Mapping

import httpx
from typing import NoReturn

from app.src.core.model.validacion_credencial import (
    AlcanceValidacionCredencial as Alcance,
    EstadoValidacionCredencial as Estado,
    ResultadoValidacionCredencial,
)
from app.src.infrastructure.adapters.llm.diagnostico_errores import registrar_error_proveedor


class ValidacionInterrumpida(Exception):
    """Transporta únicamente un resultado público seguro."""

    def __init__(self, resultado: ResultadoValidacionCredencial):
        self.resultado = resultado
        super().__init__(resultado.mensaje)


def resultado(
    proveedor: str, estado: Estado, mensaje: str,
    alcance: Alcance = Alcance.AUTENTICACION,
) -> ResultadoValidacionCredencial:
    return ResultadoValidacionCredencial(
        proveedor=proveedor, estado=estado, alcance=alcance, mensaje=mensaje,
    )


def interrumpir(
    proveedor: str, estado: Estado, mensaje: str,
    alcance: Alcance = Alcance.AUTENTICACION,
) -> NoReturn:
    raise ValidacionInterrumpida(resultado(proveedor, estado, mensaje, alcance))


def _estado_error(status: int, cuerpo: object, proveedor: str) -> Estado:
    error = cuerpo.get("error") if isinstance(cuerpo, dict) else None
    if proveedor == "gemini" and isinstance(error, dict):
        detalles = error.get("details")
        motivos = {
            d.get("reason") for d in detalles
            if isinstance(d, dict) and isinstance(d.get("reason"), str)
        } if isinstance(detalles, list) else set()
        if motivos & {"API_KEY_INVALID", "API_KEY_EXPIRED"}:
            return Estado.RECHAZADA
        if any(isinstance(m, str) and m.startswith("API_KEY_") and m.endswith("_BLOCKED") for m in motivos):
            return Estado.PERMISOS_INSUFICIENTES
        if error.get("status") == "UNAUTHENTICATED":
            return Estado.RECHAZADA
    if status == 401:
        return Estado.RECHAZADA
    if status == 403:
        return Estado.PERMISOS_INSUFICIENTES
    return Estado.NO_COMPROBADA


def obtener_json(
    url: str, *, proveedor: str, api_key: str,
    alcance: Alcance = Alcance.AUTENTICACION,
    params: Mapping[str, str | int] | None = None,
    cabecera_clave: str = "Authorization",
    headers_extra: Mapping[str, str] | None = None,
) -> dict:
    if not api_key or any(ord(c) < 32 or ord(c) > 126 for c in api_key):
        raise ValueError("La credencial contiene caracteres no admitidos.")
    headers = {"Accept": "application/json", **(headers_extra or {})}
    headers[cabecera_clave] = f"Bearer {api_key}" if cabecera_clave == "Authorization" else api_key
    try:
        respuesta = httpx.get(
            url, headers=headers, params=params, timeout=httpx.Timeout(12.0, connect=5.0),
            follow_redirects=False,
        )
    except httpx.RequestError as exc:
        registrar_error_proveedor(
            exc, proveedor=proveedor, operacion="validar_credencial", api_key=api_key,
        )
        interrumpir(
            proveedor, Estado.NO_COMPROBADA,
            "No se pudo contactar al proveedor para comprobar la credencial.", alcance,
        )
    try:
        cuerpo = respuesta.json()
    except (ValueError, UnicodeError):
        cuerpo = None
    error_en_cuerpo = isinstance(cuerpo, dict) and (
        cuerpo.get("success") is False or bool(cuerpo.get("error"))
        or (proveedor == "siliconflow" and cuerpo.get("code") not in (None, 20000))
    )
    if respuesta.status_code != 200 or error_en_cuerpo:
        exc = httpx.HTTPStatusError(
            "El proveedor no aceptó la comprobación de credenciales.",
            request=respuesta.request, response=respuesta,
        )
        registrar_error_proveedor(
            exc, proveedor=proveedor, operacion="validar_credencial", api_key=api_key,
        )
        estado = _estado_error(respuesta.status_code, cuerpo, proveedor)
        mensaje = {
            Estado.RECHAZADA: "El proveedor rechazó la credencial.",
            Estado.PERMISOS_INSUFICIENTES: (
                "La comprobación no fue autorizada. Revisa la credencial, "
                "su tipo y los permisos necesarios para esta operación."
            ),
            Estado.NO_COMPROBADA: (
                "El proveedor no permitió completar la comprobación. "
                "No se ha determinado que la credencial sea inválida."
            ),
        }[estado]
        interrumpir(proveedor, estado, mensaje, alcance)
    if not isinstance(cuerpo, dict):
        interrumpir(
            proveedor, Estado.NO_COMPROBADA,
            "La respuesta del proveedor no permitió comprobar la credencial.", alcance,
        )
    return cuerpo
