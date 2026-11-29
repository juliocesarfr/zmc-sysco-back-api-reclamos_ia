"""Detalle de errores externos exclusivamente en el log, con secretos redactados."""

import json
import logging
import re
from collections.abc import Mapping


logger = logging.getLogger("tools.llm.diagnostico")

_MAX_LOG = 8000
_SENSIBLES = {
    "apikey", "key", "authorization", "proxyauthorization", "token", "accesstoken",
    "refreshtoken", "password", "secret", "clientsecret", "cookie", "setcookie",
    "headers", "request", "messages", "prompt", "input", "inputs", "content",
}
_BEARER = re.compile(r"(?i)\bBearer\s+[^\s\"'<>;,]+")
_CLAVE = re.compile(r"\bsk-[A-Za-z0-9_-]+")
_JWT = re.compile(r"\beyJ[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+\b")
_ASIGNACION = re.compile(
    r"(?i)\b(api[_-]?key|authorization|access[_-]?token|password|secret)"
    r"""(["']?\s*[:=]\s*["']?)[^\s"'<>;,}\]]+"""
)


def _redactar_texto(texto: str, api_key: str | None) -> str:
    if api_key:
        texto = texto.replace(api_key, "[REDACTADO]")
    texto = _BEARER.sub("Bearer [REDACTADO]", texto)
    texto = _CLAVE.sub("[REDACTADO]", texto)
    texto = _JWT.sub("[REDACTADO]", texto)
    return _ASIGNACION.sub(lambda m: m.group(1) + m.group(2) + "[REDACTADO]", texto)


def _sanear(valor, api_key: str | None, profundidad: int = 0):
    if profundidad > 6:
        return "[OMITIDO: profundidad]"
    if isinstance(valor, Mapping):
        salida = {}
        for clave, contenido in list(valor.items())[:32]:
            nombre = str(clave)
            sensible = re.sub(r"[^a-z0-9]", "", nombre.lower()) in _SENSIBLES
            salida[_redactar_texto(nombre, api_key)] = (
                "[REDACTADO]" if sensible else _sanear(contenido, api_key, profundidad + 1)
            )
        return salida
    if isinstance(valor, (list, tuple)):
        return [_sanear(item, api_key, profundidad + 1) for item in valor[:32]]
    if isinstance(valor, str):
        # metadata.raw suele ser otro JSON serializado por el proveedor upstream.
        if valor.lstrip().startswith(("{", "[")):
            try:
                return _sanear(json.loads(valor), api_key, profundidad + 1)
            except ValueError:
                pass
        return _redactar_texto(valor, api_key)
    if valor is None or isinstance(valor, (bool, int, float)):
        return valor
    return f"[{type(valor).__name__}]"


def registrar_error_proveedor(
    error: Exception, *, proveedor: str, operacion: str,
    api_key: str | None, modelo: str | None = None,
) -> None:
    """Registra el diagnóstico original antes de reemplazar el error público.

    No registra headers de petición ni traceback. El cuerpo del error se sanea
    antes de truncarlo para no cortar una clave a mitad de la redacción.
    Una falla del diagnóstico nunca debe sustituir la excepción original.
    """
    try:
        respuesta = getattr(error, "response", None)
        estado = getattr(error, "status_code", None)
        cuerpo = getattr(error, "body", None)
        request_id = None
        if respuesta is not None:
            estado = respuesta.status_code
            request_id = next((
                respuesta.headers.get(nombre) for nombre in (
                    "x-request-id", "x-openrouter-request-id", "request-id", "cf-ray",
                ) if respuesta.headers.get(nombre)
            ), None)
            try:
                cuerpo = respuesta.json()
            except (ValueError, UnicodeError):
                cuerpo = respuesta.text or cuerpo
        if cuerpo is None:
            cuerpo = str(error)
        detalle = cuerpo.get("error", cuerpo) if isinstance(cuerpo, Mapping) else cuerpo
        if isinstance(detalle, Mapping):
            detalle = {k: v for k, v in detalle.items() if k in {
                "code", "message", "type", "param", "metadata", "detail", "details",
                "errors", "success", "status",
            }}
        registro = _sanear({
            "proveedor": proveedor, "operacion": operacion, "modelo": modelo,
            "tipo_error": type(error).__name__, "http_status": estado,
            "request_id": request_id, "detalle": detalle,
        }, api_key)
        texto = json.dumps(registro, ensure_ascii=False)
        if len(texto) > _MAX_LOG:
            texto = texto[:_MAX_LOG] + "... [TRUNCADO]"
        logger.warning("[LLM_DIAGNOSTICO] %s", texto)
    except Exception:
        logger.warning("[LLM_DIAGNOSTICO] No se pudo extraer el detalle del error externo.")
