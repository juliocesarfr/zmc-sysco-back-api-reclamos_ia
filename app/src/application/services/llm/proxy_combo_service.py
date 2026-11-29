"""Administración de combos y copia efectiva del Proxy por petición.

Los resultados administrativos solo contienen metadatos y modelos. Las
conexiones descifradas circulan exclusivamente en ProxyEfectivo, dentro
del backend. No se consulta el catálogo remoto ni se genera inferencia.
"""

from collections.abc import Mapping, Sequence, Set
from dataclasses import dataclass, field
from datetime import datetime, timezone
from types import MappingProxyType
from uuid import uuid4

from app.src.application.ports.configuracion_inferencia_port import (
    PuertoCatalogoSeleccionInferencia, PuertoTransaccionesInferencia,
)
from app.src.application.ports.configuracion_proxy_port import PuertoRepositorioConfiguracionProxy
from app.src.application.ports.proxy_combo_port import PuertoRepositorioComboProxy
from app.src.application.services.llm.configuracion_proveedor_service import (
    ConfiguracionProveedorEfectiva, ConfiguracionProveedorNoDefinida,
    ConfiguracionProveedorService,
)
from app.src.application.services.llm.permisos_inferencia import exigir_administracion_inferencia
from app.src.core.model.configuracion_proxy import (
    ConfiguracionProxy, ConflictoConfiguracionProxy,
)
from app.src.core.model.proxy_combo import ComboProxy, ConflictoComboProxy, ModeloComboProxy


class ComboProxyNoEncontrado(LookupError):
    """El combo solicitado ya no existe o nunca se guardó."""


class ConfiguracionProxyNoDefinida(RuntimeError):
    """Se intentó utilizar Proxy antes de activar un combo."""


@dataclass(frozen=True)
class ComboProxyPublico:
    id: str
    nombre: str
    revision: int
    creado_por: str
    creado_en: datetime
    actualizado_por: str
    actualizado_en: datetime
    items: tuple[ModeloComboProxy, ...]
    activo: bool


@dataclass(frozen=True)
class ConfiguracionProxyPublica:
    combo_activo_id: str | None
    revision: int
    actualizado_por: str | None
    actualizado_en: datetime | None
    combo_activo: ComboProxyPublico | None


@dataclass(frozen=True)
class ProxyEfectivo:
    """Copia INTERNA de selección, tarjetas y conexiones para una operación."""

    configuracion: ConfiguracionProxy
    combo: ComboProxy
    proveedores: Mapping[str, ConfiguracionProveedorEfectiva] = field(repr=False, hash=False)

    def __post_init__(self) -> None:
        self.combo.exigir_activable()
        if self.configuracion.combo_activo_id != self.combo.id:
            raise ValueError("La copia del Proxy no corresponde al combo activo.")
        proveedores = dict(self.proveedores)
        ids = {item.proveedor_id for item in self.combo.items}
        if set(proveedores) != ids or any(
            pid != conexion.configuracion.proveedor_id
            for pid, conexion in proveedores.items()
        ):
            raise ValueError("Las conexiones no corresponden a los proveedores del combo.")
        object.__setattr__(self, "proveedores", MappingProxyType(proveedores))


class ProxyComboService:
    def __init__(
        self,
        combos: PuertoRepositorioComboProxy,
        configuracion: PuertoRepositorioConfiguracionProxy,
        proveedores: ConfiguracionProveedorService,
        catalogo: PuertoCatalogoSeleccionInferencia,
        transacciones: PuertoTransaccionesInferencia,
    ):
        self._combos = combos
        self._configuracion = configuracion
        self._proveedores = proveedores
        self._catalogo = catalogo
        self._transacciones = transacciones

    def listar(self, *, permisos: Set[str]) -> list[ComboProxyPublico]:
        exigir_administracion_inferencia(permisos)
        with self._transacciones.transaccion(escritura=False):
            configuracion = self._obtener_configuracion()
            return [self._publico(combo, configuracion) for combo in self._combos.listar()]

    def consultar(self, combo_id: str, *, permisos: Set[str]) -> ComboProxyPublico:
        exigir_administracion_inferencia(permisos)
        combo_id = self._normalizar_id(combo_id)
        with self._transacciones.transaccion(escritura=False):
            configuracion = self._obtener_configuracion()
            return self._publico(self._obtener_combo(combo_id), configuracion)

    def consultar_configuracion(self, *, permisos: Set[str]) -> ConfiguracionProxyPublica:
        exigir_administracion_inferencia(permisos)
        with self._transacciones.transaccion(escritura=False):
            configuracion = self._obtener_configuracion()
            combo = (
                self._obtener_combo(configuracion.combo_activo_id)
                if configuracion.combo_activo_id is not None else None
            )
            return self._configuracion_publica(configuracion, combo)

    def crear(
        self, *, nombre: str, actualizado_por: str, permisos: Set[str],
        items: Sequence[ModeloComboProxy] = (),
    ) -> ComboProxyPublico:
        """Crea un combo inactivo; una lista vacía es un borrador válido."""
        exigir_administracion_inferencia(permisos)
        ahora = datetime.now(timezone.utc)
        combo = ComboProxy(
            id=str(uuid4()), nombre=nombre, revision=1,
            creado_por=actualizado_por, creado_en=ahora,
            actualizado_por=actualizado_por, actualizado_en=ahora, items=items,
        )
        with self._transacciones.transaccion():
            configuracion = self._obtener_configuracion()
            self._exigir_conexiones_guardadas(combo)
            self._combos.guardar(combo, revision_esperada=0)
            return self._publico(combo, configuracion)

    def guardar(
        self, *, combo_id: str, nombre: str, items: Sequence[ModeloComboProxy],
        revision_esperada: int, actualizado_por: str, permisos: Set[str],
    ) -> ComboProxyPublico:
        """Agrega, quita y reordena guardando toda la lista en una transacción."""
        exigir_administracion_inferencia(permisos)
        combo_id = self._normalizar_id(combo_id)
        self._validar_revision(revision_esperada, permite_cero=False)
        with self._transacciones.transaccion():
            configuracion = self._obtener_configuracion()
            actual = self._obtener_combo(combo_id)
            self._exigir_revision_combo(actual, revision_esperada)
            actual.exigir_editable(configuracion.combo_activo_id)
            nuevo = ComboProxy(
                id=actual.id, nombre=nombre, revision=actual.revision + 1,
                creado_por=actual.creado_por, creado_en=actual.creado_en,
                actualizado_por=actualizado_por, actualizado_en=datetime.now(timezone.utc),
                items=items,
            )
            self._exigir_conexiones_guardadas(nuevo)
            self._combos.guardar(nuevo, revision_esperada=revision_esperada)
            return self._publico(nuevo, configuracion)

    def eliminar(
        self, *, combo_id: str, revision_esperada: int, permisos: Set[str],
    ) -> None:
        exigir_administracion_inferencia(permisos)
        combo_id = self._normalizar_id(combo_id)
        self._validar_revision(revision_esperada, permite_cero=False)
        with self._transacciones.transaccion():
            configuracion = self._obtener_configuracion()
            combo = self._obtener_combo(combo_id)
            self._exigir_revision_combo(combo, revision_esperada)
            combo.exigir_editable(configuracion.combo_activo_id)
            self._combos.eliminar(combo.id, revision_esperada=revision_esperada)

    def activar(
        self, *, combo_id: str, revision_esperada: int,
        revision_combo_esperada: int, actualizado_por: str, permisos: Set[str],
    ) -> ConfiguracionProxyPublica:
        """Cambia solo el combo activo, sin establecer Proxy como modo global.

        Comprueba las revisiones de la selección y del combo para no activar
        tarjetas que cambiaron desde que el administrador las consultó.
        """
        exigir_administracion_inferencia(permisos)
        combo_id = self._normalizar_id(combo_id)
        self._validar_revision(revision_esperada, permite_cero=True)
        self._validar_revision(revision_combo_esperada, permite_cero=False)
        with self._transacciones.transaccion():
            actual = self._obtener_configuracion()
            if actual.revision != revision_esperada:
                raise ConflictoConfiguracionProxy(
                    "El combo activo cambió. Consulta la configuración vigente.",
                )
            combo = self._obtener_combo(combo_id)
            self._exigir_revision_combo(combo, revision_combo_esperada)
            combo.exigir_activable()
            self._exigir_conexiones_guardadas(combo)
            # Solo descifrado local. No valida cuota, acceso remoto o presencia
            # futura del modelo; tampoco envía solicitudes al proveedor.
            self._resolver_conexiones(combo)
            nueva = ConfiguracionProxy(
                combo_activo_id=combo.id, revision=actual.revision + 1,
                actualizado_por=actualizado_por, actualizado_en=datetime.now(timezone.utc),
            )
            self._configuracion.guardar(nueva, revision_esperada=revision_esperada)
            return self._configuracion_publica(nueva, combo)

    def obtener_para_inferencia(self) -> ProxyEfectivo:
        """Acceso INTERNO; abre una copia consistente de todo el Proxy."""
        with self._transacciones.transaccion(escritura=False):
            return self.obtener_para_inferencia_en_transaccion()

    def obtener_configuracion_en_transaccion(self) -> ConfiguracionProxy:
        """Lectura INTERNA de metadatos, incluido el estado inicial sin combo.

        El llamador debe abrir la transacción sobre la base compartida.
        """
        return self._obtener_configuracion()

    def obtener_activo_en_transaccion(self) -> tuple[ConfiguracionProxy, ComboProxy]:
        """Lectura INTERNA sin descifrado; el llamador debe abrir la transacción.

        Permite leer selección global y combo en una misma copia sin anidar
        BEGIN. Los repositorios deben compartir el gestor de transacciones.
        """
        configuracion = self._obtener_configuracion()
        if configuracion.combo_activo_id is None:
            raise ConfiguracionProxyNoDefinida(
                "Guarda y activa un combo antes de utilizar el Proxy.",
            )
        combo = self._obtener_combo(configuracion.combo_activo_id)
        combo.exigir_activable()
        return configuracion, combo

    def obtener_para_inferencia_en_transaccion(self) -> ProxyEfectivo:
        """Lectura INTERNA; participa en la transacción exterior ya abierta."""
        configuracion, combo = self.obtener_activo_en_transaccion()
        return ProxyEfectivo(
            configuracion=configuracion, combo=combo,
            proveedores=self._resolver_conexiones(combo),
        )

    def _exigir_conexiones_guardadas(self, combo: ComboProxy) -> None:
        ids: set[str] = set()
        for item in combo.items:
            # Para externos este puerto valida estructura y proveedor
            # registrado, sin utilizar el catálogo remoto de modelos.
            self._catalogo.validar_seleccion(item.proveedor_id, item.modelo_id)
            if item.proveedor_id not in ids:
                try:
                    self._proveedores.obtener_guardada(item.proveedor_id)
                except ConfiguracionProveedorNoDefinida:
                    raise ConfiguracionProveedorNoDefinida(
                        f"Configura y guarda el proveedor {item.proveedor_id} antes de agregar sus modelos.",
                    ) from None
                ids.add(item.proveedor_id)

    def _resolver_conexiones(self, combo: ComboProxy) -> dict[str, ConfiguracionProveedorEfectiva]:
        # Una sola conexión por proveedor, compartida por todas sus tarjetas.
        return {
            pid: self._proveedores.obtener_para_uso(pid)
            for pid in dict.fromkeys(item.proveedor_id for item in combo.items)
        }

    def _obtener_configuracion(self) -> ConfiguracionProxy:
        configuracion = self._configuracion.obtener()
        return configuracion if configuracion is not None else ConfiguracionProxy()

    def _obtener_combo(self, combo_id: str) -> ComboProxy:
        combo = self._combos.obtener(combo_id)
        if combo is None:
            raise ComboProxyNoEncontrado("El combo solicitado no existe.")
        if combo.id != combo_id:
            raise ValueError("El combo recuperado no corresponde al solicitado.")
        return combo

    @staticmethod
    def _normalizar_id(combo_id: str) -> str:
        if not isinstance(combo_id, str) or not combo_id.strip():
            raise ValueError("El identificador del combo es obligatorio.")
        combo_id = combo_id.strip()
        if len(combo_id) > 100 or any(ord(c) < 32 or ord(c) == 127 for c in combo_id):
            raise ValueError("El identificador del combo no es válido.")
        return combo_id

    @staticmethod
    def _validar_revision(revision: int, *, permite_cero: bool) -> None:
        if type(revision) is not int or revision < (0 if permite_cero else 1):
            raise ValueError("La revisión esperada no es válida.")

    @staticmethod
    def _exigir_revision_combo(combo: ComboProxy, revision_esperada: int) -> None:
        if combo.revision != revision_esperada:
            raise ConflictoComboProxy("El combo cambió. Consulta su revisión vigente.")

    @staticmethod
    def _publico(combo: ComboProxy, configuracion: ConfiguracionProxy) -> ComboProxyPublico:
        return ComboProxyPublico(
            id=combo.id, nombre=combo.nombre, revision=combo.revision,
            creado_por=combo.creado_por, creado_en=combo.creado_en,
            actualizado_por=combo.actualizado_por, actualizado_en=combo.actualizado_en,
            items=combo.items, activo=combo.id == configuracion.combo_activo_id,
        )

    @classmethod
    def _configuracion_publica(
        cls, configuracion: ConfiguracionProxy, combo: ComboProxy | None,
    ) -> ConfiguracionProxyPublica:
        return ConfiguracionProxyPublica(
            combo_activo_id=configuracion.combo_activo_id, revision=configuracion.revision,
            actualizado_por=configuracion.actualizado_por, actualizado_en=configuracion.actualizado_en,
            combo_activo=cls._publico(combo, configuracion) if combo is not None else None,
        )
