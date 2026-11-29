"""Casos de uso para guardar y recuperar conexiones de proveedores.

Guardar no establece la selección global. Los resultados administrativos no
incluyen claves; la configuración efectiva solo circula dentro del backend.
"""

from collections.abc import Mapping, Set
from dataclasses import dataclass, field
from datetime import datetime, timezone
from types import MappingProxyType

from app.src.application.ports.cifrado_secretos_port import PuertoCifradoSecretos
from app.src.application.ports.configuracion_proveedor_port import (
    ConflictoConfiguracionProveedor, PuertoRepositorioConfiguracionProveedor,
)
from app.src.application.services.llm.permisos_inferencia import exigir_administracion_inferencia
from app.src.application.services.llm.validacion_credencial_service import ValidacionCredencialService
from app.src.core.model.configuracion_proveedor import ConfiguracionProveedor


class ConfiguracionProveedorNoDefinida(RuntimeError):
    """El proveedor solicitado aún no tiene conexión guardada."""


@dataclass(frozen=True)
class ConfiguracionProveedorPublica:
    proveedor_id: str
    credencial_configurada: bool
    version: int
    actualizado_por: str
    actualizado_en: datetime
    parametros_proveedor: Mapping[str, str] = field(
        default_factory=lambda: MappingProxyType({}), hash=False,
    )

    def __post_init__(self) -> None:
        object.__setattr__(
            self, "parametros_proveedor", MappingProxyType(dict(self.parametros_proveedor)),
        )


@dataclass(frozen=True)
class ConfiguracionProveedorEfectiva:
    """Copia interna de clave y parámetros para catálogo, inferencia o Proxy."""

    configuracion: ConfiguracionProveedor = field(repr=False)
    api_key: str = field(repr=False)


class ConfiguracionProveedorService:
    def __init__(
        self,
        repositorio: PuertoRepositorioConfiguracionProveedor,
        cifrado: PuertoCifradoSecretos,
        validacion_credencial: ValidacionCredencialService,
    ):
        self._repositorio = repositorio
        self._cifrado = cifrado
        self._validacion_credencial = validacion_credencial

    def consultar(
        self, proveedor_id: str, *, permisos: Set[str],
    ) -> ConfiguracionProveedorPublica | None:
        """Consulta administrativa; None permite mostrar que falta configurar."""
        exigir_administracion_inferencia(permisos)
        proveedor_id = self._normalizar_proveedor(proveedor_id)
        configuracion = self._repositorio.obtener(proveedor_id)
        return self._publica(configuracion) if configuracion is not None else None

    def listar(self, *, permisos: Set[str]) -> list[ConfiguracionProveedorPublica]:
        exigir_administracion_inferencia(permisos)
        return [self._publica(configuracion) for configuracion in self._repositorio.listar()]

    def guardar(
        self, *, proveedor_id: str,
        version_esperada: int, actualizado_por: str, permisos: Set[str],
        api_key: str | None = None,
        parametros_proveedor: Mapping[str, str] | None = None,
    ) -> ConfiguracionProveedorPublica:
        """Valida, cifra y guarda únicamente la conexión de este proveedor.

        0 crea la primera configuración. Omitir clave o parámetros conserva
        ese dato de la misma conexión; una clave vacía nunca significa usar
        otra fuente. Una publicación global no forma parte de esta operación.
        """
        exigir_administracion_inferencia(permisos)
        proveedor_id = self._normalizar_proveedor(proveedor_id)
        if type(version_esperada) is not int or version_esperada < 0:
            raise ValueError("La revisión esperada debe ser un entero no negativo.")
        if not isinstance(actualizado_por, str) or not actualizado_por.strip():
            raise ValueError("El autor del guardado es obligatorio.")

        actual = self._repositorio.obtener(proveedor_id)
        if (actual.version if actual else 0) != version_esperada:
            raise ConflictoConfiguracionProveedor(
                "La configuración del proveedor cambió. Consulta su revisión vigente.",
            )
        preparada = self._validacion_credencial.validar_para_guardado(
            proveedor=proveedor_id, api_key=api_key,
            parametros_proveedor=parametros_proveedor,
            configuracion_actual=actual, permisos=permisos,
        )
        # Si la clave se omitió, conservar el cifrado de la misma copia que se
        # validó. La comparación atómica del repositorio impide pisar una nueva.
        if api_key is None:
            if actual is None:
                raise ValueError("El proveedor no tiene una credencial guardada.")
            cifrada = actual.api_key_cifrada
        else:
            cifrada = self._cifrado.cifrar(preparada.api_key)

        nueva = ConfiguracionProveedor(
            proveedor_id=proveedor_id, api_key_cifrada=cifrada,
            parametros_proveedor=preparada.parametros_proveedor,
            version=version_esperada + 1, actualizado_por=actualizado_por,
            actualizado_en=datetime.now(timezone.utc),
        )
        self._repositorio.guardar(nueva, version_esperada=version_esperada)
        return self._publica(nueva)

    def obtener_guardada(self, proveedor_id: str) -> ConfiguracionProveedor:
        """Lectura INTERNA, independiente del proveedor global seleccionado.

        No comprueba remotamente la credencial ni necesita una selección global.
        Los controladores que la utilicen para administrar deben exigir permiso.
        """
        proveedor_id = self._normalizar_proveedor(proveedor_id)
        configuracion = self._repositorio.obtener(proveedor_id)
        if configuracion is None:
            raise ConfiguracionProveedorNoDefinida(
                "Configura y guarda el proveedor antes de utilizarlo.",
            )
        if configuracion.proveedor_id != proveedor_id:
            raise ValueError("La configuración recuperada pertenece a otro proveedor.")
        return configuracion

    def obtener_para_uso(self, proveedor_id: str) -> ConfiguracionProveedorEfectiva:
        """Descifra una sola copia guardada, sin entorno ni claves del navegador."""
        configuracion = self.obtener_guardada(proveedor_id)
        api_key = self._cifrado.descifrar(configuracion.api_key_cifrada)
        if not isinstance(api_key, str) or not api_key.strip():
            raise ValueError("No se pudo recuperar una credencial válida del proveedor.")
        return ConfiguracionProveedorEfectiva(configuracion=configuracion, api_key=api_key)

    @staticmethod
    def _normalizar_proveedor(proveedor_id: str) -> str:
        if not isinstance(proveedor_id, str) or not proveedor_id.strip():
            raise ValueError("El identificador del proveedor es obligatorio.")
        proveedor_id = proveedor_id.strip().lower()
        if proveedor_id in {"proxy", "local", "ollama"}:
            raise ValueError("Proxy y Local no son proveedores externos configurables.")
        return proveedor_id

    @staticmethod
    def _publica(configuracion: ConfiguracionProveedor) -> ConfiguracionProveedorPublica:
        return ConfiguracionProveedorPublica(
            proveedor_id=configuracion.proveedor_id,
            credencial_configurada=bool(configuracion.api_key_cifrada),
            parametros_proveedor=configuracion.parametros_proveedor,
            version=configuracion.version, actualizado_por=configuracion.actualizado_por,
            actualizado_en=configuracion.actualizado_en,
        )
