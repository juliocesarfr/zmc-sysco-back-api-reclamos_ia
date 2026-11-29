"""Establecimiento y lectura de la selección global de inferencia.

Guardar conexiones pertenece a ConfiguracionProveedorService. Este servicio
solo selecciona proveedor y modelo y resuelve una copia consistente para uso.
"""

from collections.abc import Mapping, Set
from dataclasses import dataclass, field
from datetime import datetime, timezone
from types import MappingProxyType

from app.src.application.ports.configuracion_inferencia_port import (
    ConflictoConfiguracionInferencia, PuertoCatalogoSeleccionInferencia,
    PuertoRepositorioConfiguracionInferencia, PuertoTransaccionesInferencia,
)
# Conservados para los consumidores que importan el permiso desde este módulo.
from app.src.application.services.llm.permisos_inferencia import (
    AdministracionInferenciaNoPermitida,
    PERMISO_ADMINISTRAR_INFERENCIA,
    exigir_administracion_inferencia,
)
from app.src.application.services.llm.configuracion_proveedor_service import (
    ConfiguracionProveedorEfectiva, ConfiguracionProveedorService,
)
from app.src.application.services.llm.proxy_combo_service import ProxyComboService, ProxyEfectivo
from app.src.core.model.configuracion_inferencia import ConfiguracionInferencia
from app.src.core.model.configuracion_proveedor import ConfiguracionProveedor
from app.src.core.model.configuracion_proxy import ConfiguracionProxy
from app.src.core.model.proxy_combo import ComboProxy


class ConfiguracionInferenciaNoDefinida(RuntimeError):
    """Se intentó utilizar inferencia antes de establecer una selección."""


@dataclass(frozen=True)
class ConfiguracionInferenciaPublica:
    """Vista derivada de selección y conexión, sin credenciales cifradas ni claras."""

    proveedor: str
    modelo: str | None
    credencial_configurada: bool
    version: int
    actualizado_por: str
    actualizado_en: datetime
    parametros_proveedor: Mapping[str, str] = field(
        default_factory=lambda: MappingProxyType({}), hash=False,
    )
    version_proveedor: int | None = None
    combo_activo_id: str | None = None
    combo_activo_nombre: str | None = None
    revision_proxy: int | None = None
    revision_combo: int | None = None

    def __post_init__(self) -> None:
        object.__setattr__(
            self, "parametros_proveedor", MappingProxyType(dict(self.parametros_proveedor)),
        )


@dataclass(frozen=True)
class ConfiguracionInferenciaEfectiva:
    """Copia interna consistente de selección y conexión para UNA petición."""

    configuracion: ConfiguracionInferencia
    proveedor: ConfiguracionProveedorEfectiva | None = field(default=None, repr=False)
    proxy: ProxyEfectivo | None = field(default=None, repr=False)

    @property
    def api_key(self) -> str | None:
        return self.proveedor.api_key if self.proveedor is not None else None

    @property
    def parametros_proveedor(self) -> Mapping[str, str]:
        return (
            self.proveedor.configuracion.parametros_proveedor
            if self.proveedor is not None else MappingProxyType({})
        )

    @property
    def version_proveedor(self) -> int | None:
        return self.proveedor.configuracion.version if self.proveedor is not None else None


class ConfiguracionInferenciaService:
    def __init__(
        self,
        repositorio: PuertoRepositorioConfiguracionInferencia,
        proveedores: ConfiguracionProveedorService,
        catalogo: PuertoCatalogoSeleccionInferencia,
        transacciones: PuertoTransaccionesInferencia,
        proxy: ProxyComboService | None = None,
    ):
        self._repositorio = repositorio
        self._proveedores = proveedores
        self._catalogo = catalogo
        self._transacciones = transacciones
        # Temporalmente opcional para conservar el arranque existente hasta
        # conectar los repositorios y dependencias en infraestructura.
        self._proxy = proxy

    def consultar(self) -> ConfiguracionInferenciaPublica:
        """Consulta de la selección vigente sin necesitar descifrar la conexión."""
        with self._transacciones.transaccion(escritura=False):
            configuracion = self._obtener()
            conexion = (
                self._proveedores.obtener_guardada(configuracion.proveedor)
                if configuracion.requiere_api_key else None
            )
            seleccion_proxy, combo = None, None
            if configuracion.es_proxy and self._proxy is not None:
                seleccion_proxy = self._proxy.obtener_configuracion_en_transaccion()
                if seleccion_proxy.tiene_combo_activo:
                    seleccion_proxy, combo = self._proxy.obtener_activo_en_transaccion()
            return self._publica(
                configuracion, conexion, seleccion_proxy=seleccion_proxy, combo=combo,
            )

    def publicar(
        self, *, proveedor: str, modelo: str | None,
        version_esperada: int, actualizado_por: str, permisos: Set[str],
    ) -> ConfiguracionInferenciaPublica:
        """Establece proveedor/modelo sin aceptar claves o parámetros de borrador.

        La conexión externa ya debe estar guardada. Esta selección no fija una
        revisión histórica de sus credenciales: cada nueva petición resolverá
        la conexión guardada que esté vigente en ese momento.
        """
        exigir_administracion_inferencia(permisos)
        if type(version_esperada) is not int or version_esperada < 0:
            raise ValueError("La revisión esperada debe ser un entero no negativo.")
        nueva = ConfiguracionInferencia(
            proveedor=proveedor, modelo=modelo, version=version_esperada + 1,
            actualizado_por=actualizado_por, actualizado_en=datetime.now(timezone.utc),
        )
        actual = self._repositorio.obtener()
        if (actual.version if actual else 0) != version_esperada:
            raise ConflictoConfiguracionInferencia(
                "La selección global cambió. Consulta la revisión vigente.",
            )
        if not nueva.es_proxy:
            self._catalogo.validar_seleccion(nueva.proveedor, nueva.modelo)

        seleccion_proxy, combo = None, None
        if nueva.es_proxy and self._proxy is not None:
            # Antes de establecer Proxy debe existir un combo no vacío con
            # conexiones guardadas que puedan descifrarse localmente.
            efectiva_proxy = self._proxy.obtener_para_inferencia()
            seleccion_proxy, combo = efectiva_proxy.configuracion, efectiva_proxy.combo

        conexion = None
        if nueva.requiere_api_key:
            # Leer y descifrar comprueba que exista una conexión utilizable
            # localmente. No consulta catálogos ni promete cuota o acceso remoto.
            conexion = self._proveedores.obtener_para_uso(nueva.proveedor).configuracion

        self._repositorio.guardar(nueva, version_esperada=version_esperada)
        return self._publica(
            nueva, conexion, seleccion_proxy=seleccion_proxy, combo=combo,
        )

    def obtener_para_inferencia(self) -> ConfiguracionInferenciaEfectiva:
        """Lee selección, combo y conexiones dentro de la misma transacción.

        Los repositorios y el gestor de transacciones deben compartir base.
        Una vez cerrada la lectura, el resultado inmutable conserva sus datos
        aunque otra sesión cambie el combo, la selección o las credenciales.
        Local no solicita conexiones de proveedores externos.
        """
        with self._transacciones.transaccion(escritura=False):
            configuracion = self._obtener()
            proveedor = (
                self._proveedores.obtener_para_uso(configuracion.proveedor)
                if configuracion.requiere_api_key else None
            )
            proxy = (
                self._proxy.obtener_para_inferencia_en_transaccion()
                if configuracion.es_proxy and self._proxy is not None else None
            )
            return ConfiguracionInferenciaEfectiva(
                configuracion=configuracion, proveedor=proveedor, proxy=proxy,
            )

    def obtener_configuracion_proveedor(
        self, proveedor: str,
    ) -> ConfiguracionProveedorEfectiva:
        """Acceso INTERNO para catálogo/Proxy, sin depender de la selección global.

        Si no existe conexión guardada se informa su ausencia; no se intenta
        utilizar claves de entorno ni una conexión de otro proveedor.
        """
        return self._proveedores.obtener_para_uso(proveedor)

    def obtener_credencial_proveedor(self, proveedor: str) -> str:
        """Acceso interno para consumidores que únicamente necesitan la clave."""
        return self.obtener_configuracion_proveedor(proveedor).api_key

    def _obtener(self) -> ConfiguracionInferencia:
        configuracion = self._repositorio.obtener()
        if configuracion is None:
            raise ConfiguracionInferenciaNoDefinida(
                "Un administrador debe establecer la configuración de inferencia.",
            )
        return configuracion

    @staticmethod
    def _publica(
        configuracion: ConfiguracionInferencia,
        conexion: ConfiguracionProveedor | None,
        *, seleccion_proxy: ConfiguracionProxy | None = None,
        combo: ComboProxy | None = None,
    ) -> ConfiguracionInferenciaPublica:
        return ConfiguracionInferenciaPublica(
            proveedor=configuracion.proveedor, modelo=configuracion.modelo,
            credencial_configurada=bool(conexion and conexion.api_key_cifrada),
            parametros_proveedor=conexion.parametros_proveedor if conexion else {},
            version_proveedor=conexion.version if conexion else None,
            version=configuracion.version, actualizado_por=configuracion.actualizado_por,
            actualizado_en=configuracion.actualizado_en,
            combo_activo_id=combo.id if combo is not None else None,
            combo_activo_nombre=combo.nombre if combo is not None else None,
            revision_proxy=seleccion_proxy.revision if seleccion_proxy is not None else None,
            revision_combo=combo.revision if combo is not None else None,
        )
