"""Sesión de la EPS obligatoria para los endpoints con datos de reclamos.

El login lo hace el navegador directo contra SYSCO; el backend solo recibe el
JWT resultante en ``Authorization``. Para que nadie pueda leer la memoria de
reclamos (informes, evidencias, fotos…) sin haber iniciado sesión, toda
petición a esos routers debe traer un token que:

1. sea un JWT con ``exp`` vigente (chequeo local, sin red), y
2. el SYSCO de la EPS de la petición lo acepte (``seleccionar-sistema``
   responde ``EXITO`` con ese token).

El resultado de (2) se guarda en memoria por un rato (por EPS y hash del token) para
no consultar a SYSCO en cada petición. Si SYSCO no responde, se rechaza (falla
cerrada), salvo que el token ya estuviera verificado en caché.
"""

import base64
import hashlib
import json
import logging
import math
import time

import httpx
from fastapi import HTTPException, Request

from app.src.infrastructure.adapters.emapa_http_adapter import crear_adaptador_emapa
from app.src.infrastructure.api_rest.eps import resolver_eps
from app.src.infrastructure.config.registro_eps import Eps, empresa_token_ctx, sin_tildes_ni_espacios
from app.src.infrastructure.config.settings import settings

logger = logging.getLogger("api.sesion")

# Sistema "Comercial", el mismo que selecciona el front al iniciar sesión.
_RUTA_VERIFICACION = "/api-seguridad/sistemas/seleccionar-sistema/002"
_TTL_VALIDO = 15 * 60      # s que se confía en un token ya verificado
_TTL_INVALIDO = 60         # s que se recuerda un rechazo (evita martillar SYSCO)

_cache: dict[str, tuple[bool, float]] = {}

SESION_REQUERIDA = "Inicia sesión para continuar."
SESION_VENCIDA = "Tu sesión venció. Vuelve a iniciar sesión para continuar."
TOKEN_DE_OTRA_EMPRESA = "El token no corresponde a esta empresa."


def _token_del_header(request: Request) -> str | None:
    auth = (request.headers.get("Authorization") or "").strip()
    if not auth:
        return None
    token = auth[7:].strip() if auth[:7].lower() == "bearer " else auth
    return token or None


def _payload_del_jwt(token: str) -> dict | None:
    """Decodifica datos; la autenticidad se valida con SYSCO antes de usarlos."""
    partes = token.split(".")
    if len(partes) != 3:
        return None
    try:
        relleno = partes[1] + "=" * (-len(partes[1]) % 4)
        payload = json.loads(base64.urlsafe_b64decode(relleno))
        return payload if isinstance(payload, dict) else None
    except (ValueError, TypeError):
        return None


def _exp_del_jwt(token: str) -> float | None:
    payload = _payload_del_jwt(token)
    exp = payload.get("exp") if payload else None
    try:
        valor = float(exp) if exp is not None and not isinstance(exp, bool) else None
        return valor if valor is not None and math.isfinite(valor) else None
    except (ValueError, TypeError, OverflowError):
        return None


def identidad_del_token_verificado(token: str) -> tuple[str | None, str | None]:
    """Devuelve (empresa, codusu) DESPUÉS de requerir_sesion_emapa.

    SYSCO usa un sub común entre cuentas, por lo que no sirve como identidad.
    No hay fallback a sub, jti, nombre visible ni datos enviados por headers.
    Los códigos conservan mayúsculas y ceros iniciales para comparar exactamente.
    """
    payload = _payload_del_jwt(token) or {}
    def codigo(campo: str) -> str | None:
        valor = payload.get(campo)
        if not isinstance(valor, str) or not valor.strip() or ":" in valor:
            return None
        return valor.strip()
    return codigo("codemp"), codigo("codusu")


def empresa_del_token_verificado(token: str) -> str | None:
    """Nombre de la empresa (claim ``empresa``) DESPUÉS de requerir_sesion_emapa."""
    valor = (_payload_del_jwt(token) or {}).get("empresa")
    return valor.strip() if isinstance(valor, str) and valor.strip() else None


def clave_de_verificacion(eps: Eps, token: str) -> str:
    return f"{eps.codigo}:{hashlib.sha256(token.encode()).hexdigest()}"


async def _sysco_acepta(token: str, eps: Eps) -> bool:
    url = f"{eps.sysco_api_base_url}{_RUTA_VERIFICACION}"
    try:
        async with httpx.AsyncClient(timeout=15.0) as cliente:
            r = await cliente.get(url, headers={"Authorization": token, "Accept": "application/json"})
    except httpx.HTTPError as exc:
        logger.warning("[SESION] SYSCO no respondió al verificar el token: %s", exc)
        raise HTTPException(status_code=503, detail="No se pudo verificar la sesión con el sistema de tu empresa. Intenta de nuevo.")
    if r.status_code in (401, 403):
        return False
    if r.status_code >= 500:
        logger.warning("[SESION] SYSCO respondió %s al verificar el token", r.status_code)
        raise HTTPException(status_code=503, detail="No se pudo verificar la sesión con el sistema de tu empresa. Intenta de nuevo.")
    try:
        data = r.json()
    except ValueError:
        return False
    return r.status_code == 200 and isinstance(data, dict) and data.get("response") == "EXITO"


async def requerir_sesion_emapa(request: Request) -> str:
    """Dependencia de router: resuelve la EPS de la petición, exige una sesión
    válida en su SYSCO (401 si no) y fija el token para las consultas de esta petición."""
    eps = await resolver_eps(request)
    token = _token_del_header(request)
    if not token:
        raise HTTPException(status_code=401, detail=SESION_REQUERIDA)

    exp = _exp_del_jwt(token)
    ahora = time.time()
    if exp is None or exp <= ahora:
        raise HTTPException(status_code=401, detail=SESION_VENCIDA)

    if settings.emapa_verificar_sesion:
        clave = clave_de_verificacion(eps, token)
        cacheado = _cache.get(clave)
        if cacheado and cacheado[1] > ahora:
            valido = cacheado[0]
        else:
            valido = await _sysco_acepta(token, eps)
            vence = min(exp, ahora + _TTL_VALIDO) if valido else ahora + _TTL_INVALIDO
            _cache[clave] = (valido, vence)
            if len(_cache) > 2000:  # limpieza simple de entradas vencidas
                for clave_guardada, (_, vencimiento) in list(_cache.items()):
                    if vencimiento <= ahora:
                        _cache.pop(clave_guardada, None)
        if not valido:
            logger.info("[SESION] Token rechazado por SYSCO (EPS %s)", eps.codigo)
            raise HTTPException(status_code=401, detail=SESION_VENCIDA)

    empresa = empresa_del_token_verificado(token)
    if eps.nombres_en_token:
        aceptados = {sin_tildes_ni_espacios(nombre) for nombre in eps.nombres_en_token}
        if sin_tildes_ni_espacios(empresa) not in aceptados:
            logger.warning("[SESION] El claim empresa del token no corresponde a la EPS %s", eps.codigo)
            raise HTTPException(status_code=403, detail=TOKEN_DE_OTRA_EMPRESA)
    empresa_token_ctx.set(empresa)

    crear_adaptador_emapa().set_token(token)
    return token
