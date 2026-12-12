"""Parámetros de CORS generados desde el registro de EPS y las variables de entorno."""

from app.src.infrastructure.config.registro_eps import RegistroEps
from app.src.infrastructure.config.settings import settings

_PATRON_LOCALHOST = r"https?://(localhost|127\.0\.0\.1)(:\d+)?"


def parametros_cors(registro: RegistroEps) -> dict:
    """Devuelve allow_origins y allow_origin_regex para CORSMiddleware."""
    extras = [origen.strip().rstrip("/") for origen in settings.cors_origins.split(",") if origen.strip()]
    explicitos = list(dict.fromkeys([*registro.origenes_cors(), *extras]))
    patrones = []
    patron_dominios = registro.patron_cors_dominios()
    if patron_dominios:
        patrones.append(patron_dominios.removeprefix("^").removesuffix("$"))
    if settings.cors_permitir_localhost:
        patrones.append(_PATRON_LOCALHOST)
    return {
        "allow_origins": explicitos,
        "allow_origin_regex": f"^({'|'.join(patrones)})$" if patrones else None,
    }
