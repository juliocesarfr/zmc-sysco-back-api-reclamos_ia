"""Registro de EPS atendidas por este asistente.

Se carga de un archivo YAML o JSON (YUMI_EPS_CONFIG). Sin archivo se arma una
sola EPS con las variables de entorno de siempre, de modo que un despliegue
de una sola empresa funciona sin tocar nada.
"""

import json
import logging
import re
from contextvars import ContextVar
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlparse

import yaml

from app.src.infrastructure.config.settings import settings

logger = logging.getLogger("config.registro_eps")

# Orígenes que el despliegue de EMAPA ya usaba antes de existir el registro.
# Solo se aplican cuando no hay archivo de registro; con archivo se declaran en
# `origenes_cors` o en CORS_ORIGINS.
ORIGENES_HEREDADOS = (
    "https://yumi.corefk.com",
    "https://asistente-reclamos-emapa.vercel.app",
    "https://asistente-reclamos-emapa-ng.vercel.app",
)

CODIGO_EPS_HEREDADA = "016"
NOMBRE_EPS_HEREDADA = "EMAPA San Martín"


class ErrorRegistroEps(ValueError):
    """El archivo de registro de EPS es inválido."""


class EpsNoResueltaError(RuntimeError):
    """Hay varias EPS y la operación no sabe a cuál pertenece."""


@dataclass(frozen=True)
class Eps:
    codigo: str
    nombre: str
    dominios: tuple[str, ...]
    sysco_api_base_url: str
    origenes_cors: tuple[str, ...] = ()
    razon_social: str = ""
    sigla_informe: str = ""
    ciudad: str = ""
    destinatario: str = ""
    cargo_destinatario: str = ""


def hostname_de(valor: str | None) -> str | None:
    """Extrae el hostname en minúsculas de una URL, un origen o un host con puerto."""
    texto = (valor or "").strip()
    if not texto or texto.lower() == "null":
        return None
    if "://" not in texto:
        texto = f"//{texto}"
    try:
        hostname = urlparse(texto).hostname
    except ValueError:
        return None
    return hostname.lower().rstrip(".") if hostname else None


class RegistroEps:
    def __init__(self, entidades: list[Eps]):
        if not entidades:
            raise ErrorRegistroEps("El registro de EPS no tiene ninguna entrada.")
        codigos = [eps.codigo for eps in entidades]
        if len(set(codigos)) != len(codigos):
            raise ErrorRegistroEps("Hay códigos de EPS repetidos en el registro.")
        self._entidades = tuple(entidades)
        self._por_hostname: dict[str, Eps] = {}
        for eps in entidades:
            for dominio in eps.dominios:
                hostname = hostname_de(dominio)
                if hostname is None:
                    raise ErrorRegistroEps(f"Dominio inválido en la EPS {eps.codigo}: {dominio!r}")
                if hostname in self._por_hostname and self._por_hostname[hostname] is not eps:
                    raise ErrorRegistroEps(f"El dominio {hostname} está en más de una EPS.")
                self._por_hostname[hostname] = eps

    @property
    def entidades(self) -> tuple[Eps, ...]:
        return self._entidades

    @property
    def es_multiple(self) -> bool:
        return len(self._entidades) > 1

    @property
    def unica(self) -> Eps | None:
        return self._entidades[0] if len(self._entidades) == 1 else None

    def buscar_por_codigo(self, codigo: str) -> Eps | None:
        return next((eps for eps in self._entidades if eps.codigo == codigo), None)

    def buscar_por_origen(self, origen: str | None) -> Eps | None:
        hostname = hostname_de(origen)
        return self._por_hostname.get(hostname) if hostname else None

    def origenes_cors(self) -> list[str]:
        """Orígenes explícitos de las EPS (fuera de lo que cubre el patrón de dominios)."""
        return [origen for eps in self._entidades for origen in eps.origenes_cors]

    def patron_cors_dominios(self) -> str | None:
        """Patrón que admite los dominios registrados con http o https y cualquier puerto."""
        if not self._por_hostname:
            return None
        alternativas = "|".join(re.escape(hostname) for hostname in sorted(self._por_hostname))
        return rf"^https?://({alternativas})(:\d+)?$"


def _texto(valor, campo: str, codigo: str, obligatorio: bool = False) -> str:
    if valor is None or valor == "":
        if obligatorio:
            raise ErrorRegistroEps(f"La EPS {codigo} no tiene {campo}.")
        return ""
    if not isinstance(valor, str):
        raise ErrorRegistroEps(f"El campo {campo} de la EPS {codigo} debe ser texto.")
    return valor.strip()


def _lista_de_textos(valor, campo: str, codigo: str) -> tuple[str, ...]:
    if valor is None:
        return ()
    if not isinstance(valor, list) or not all(isinstance(item, str) for item in valor):
        raise ErrorRegistroEps(f"El campo {campo} de la EPS {codigo} debe ser una lista de textos.")
    return tuple(item.strip() for item in valor if item.strip())


def _eps_desde_dato(dato) -> Eps:
    if not isinstance(dato, dict):
        raise ErrorRegistroEps("Cada EPS del registro debe ser un objeto.")
    codigo = _texto(dato.get("codigo"), "código", "?", obligatorio=True)
    dominios = _lista_de_textos(dato.get("dominios"), "dominios", codigo)
    if not dominios:
        raise ErrorRegistroEps(f"La EPS {codigo} no tiene dominios.")
    return Eps(
        codigo=codigo,
        nombre=_texto(dato.get("nombre"), "nombre", codigo, obligatorio=True),
        dominios=dominios,
        sysco_api_base_url=_texto(dato.get("sysco_api_base_url"), "sysco_api_base_url", codigo, obligatorio=True).rstrip("/"),
        origenes_cors=_lista_de_textos(dato.get("origenes_cors"), "origenes_cors", codigo),
        razon_social=_texto(dato.get("razon_social"), "razon_social", codigo),
        sigla_informe=_texto(dato.get("sigla_informe"), "sigla_informe", codigo),
        ciudad=_texto(dato.get("ciudad"), "ciudad", codigo),
        destinatario=_texto(dato.get("destinatario"), "destinatario", codigo),
        cargo_destinatario=_texto(dato.get("cargo_destinatario"), "cargo_destinatario", codigo),
    )


def cargar_registro_desde_archivo(ruta: str | Path) -> RegistroEps:
    archivo = Path(ruta)
    if not archivo.is_file():
        raise ErrorRegistroEps(f"No existe el archivo de registro de EPS: {archivo}")
    try:
        contenido = archivo.read_text(encoding="utf-8")
        datos = json.loads(contenido) if archivo.suffix.lower() == ".json" else yaml.safe_load(contenido)
    except (OSError, ValueError, yaml.YAMLError) as error:
        raise ErrorRegistroEps(f"No se pudo leer el registro de EPS {archivo}: {error}") from error
    lista = datos.get("eps") if isinstance(datos, dict) else datos
    if not isinstance(lista, list):
        raise ErrorRegistroEps("El registro de EPS debe tener una lista bajo la clave 'eps'.")
    return RegistroEps([_eps_desde_dato(dato) for dato in lista])


def construir_registro_heredado() -> RegistroEps:
    """Una sola EPS armada con EMAPA_API_BASE_URL, para despliegues sin archivo."""
    url_base = settings.emapa_api_base_url.rstrip("/")
    hostname = hostname_de(url_base) or "localhost"
    return RegistroEps([Eps(
        codigo=CODIGO_EPS_HEREDADA,
        nombre=NOMBRE_EPS_HEREDADA,
        dominios=(hostname,),
        sysco_api_base_url=url_base,
        origenes_cors=ORIGENES_HEREDADOS,
    )])


_registro: RegistroEps | None = None


def obtener_registro() -> RegistroEps:
    global _registro
    if _registro is None:
        ruta = settings.yumi_eps_config.strip()
        _registro = cargar_registro_desde_archivo(ruta) if ruta else construir_registro_heredado()
    return _registro


def reiniciar_registro(registro: RegistroEps | None = None) -> None:
    """Reemplaza el registro en memoria (pruebas); sin argumento se vuelve a cargar."""
    global _registro
    _registro = registro


def validar_configuracion() -> None:
    """Falla el arranque si la configuración deja operar como otra EPS.

    Con varias EPS el origen decide a cuál se atiende; sin verificar el token
    contra su SYSCO, cualquiera podría falsear el Origin y operar como otra.
    """
    registro = obtener_registro()
    if not settings.yumi_eps_config.strip():
        logger.warning("[EPS] Sin YUMI_EPS_CONFIG: se usa una sola EPS armada con las variables de entorno.")
    if registro.es_multiple and not settings.emapa_verificar_sesion:
        raise ErrorRegistroEps(
            f"Hay {len(registro.entidades)} EPS configuradas y EMAPA_VERIFICAR_SESION está en false: "
            "sin verificar el token contra el SYSCO de cada EPS, cualquiera podría falsear el Origin "
            "y operar como otra EPS. Activa EMAPA_VERIFICAR_SESION o deja una sola EPS."
        )


# EPS de la petición en curso.
eps_ctx: ContextVar[Eps | None] = ContextVar("eps_ctx", default=None)
