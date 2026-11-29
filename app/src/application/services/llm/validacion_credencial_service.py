"""Validación de borradores y preparación de conexiones para guardado.

La configuración previa se busca por proveedor, nunca por la selección
global. No publica selecciones ni guarda por sí mismo credenciales.
"""

from collections.abc import Mapping, Set
from dataclasses import dataclass, field
from types import MappingProxyType

from app.src.application.ports.cifrado_secretos_port import PuertoCifradoSecretos
from app.src.application.ports.configuracion_proveedor_port import (
    ConflictoConfiguracionProveedor, PuertoRepositorioConfiguracionProveedor,
)
from app.src.application.ports.validacion_credencial_port import PuertoValidacionCredencial
from app.src.application.services.llm.permisos_inferencia import exigir_administracion_inferencia
from app.src.core.model.configuracion_proveedor import ConfiguracionProveedor
from app.src.core.model.validacion_credencial import ResultadoValidacionCredencial


class ValidacionCredencialNoDisponible(RuntimeError):
    """La integración no devolvió una comprobación válida para el proveedor."""


class CredencialInferenciaNoValidada(ValueError):
    """Impide guardar y conserva el resultado seguro, incluido NO_COMPROBADA."""

    def __init__(self, resultado: ResultadoValidacionCredencial):
        self.resultado = resultado
        super().__init__(resultado.mensaje)


@dataclass(frozen=True)
class CredencialInferenciaPreparada:
    """Clave y parámetros internos de una misma configuración."""

    proveedor: str
    api_key: str = field(repr=False)
    parametros_proveedor: Mapping[str, str]

    def __post_init__(self) -> None:
        object.__setattr__(
            self, "parametros_proveedor", MappingProxyType(dict(self.parametros_proveedor)),
        )


class ValidacionCredencialService:
    def __init__(
        self,
        repositorio: PuertoRepositorioConfiguracionProveedor,
        cifrado: PuertoCifradoSecretos,
        validador: PuertoValidacionCredencial,
    ):
        self._repositorio = repositorio
        self._cifrado = cifrado
        self._validador = validador

    def validar(
        self, *, proveedor: str, permisos: Set[str],
        api_key: str | None = None,
        parametros_proveedor: Mapping[str, str] | None = None,
        version_esperada: int | None = None,
    ) -> ResultadoValidacionCredencial:
        """Valida un borrador o la conexión guardada, sin exigir modelo.

        Omitir la clave o los parámetros conserva exclusivamente ese dato de
        la conexión del proveedor solicitado. {} reemplaza los parámetros.
        La revisión esperada pertenece al proveedor, no a la selección global.
        Validar no guarda y su resultado no autoriza un guardado posterior:
        al guardar se comprueba nuevamente la misma conexión que se persistirá.
        """
        exigir_administracion_inferencia(permisos)
        proveedor = self._normalizar_proveedor(proveedor)
        if version_esperada is not None and (
            type(version_esperada) is not int or version_esperada < 0
        ):
            raise ValueError("La revisión esperada debe ser un entero no negativo.")
        actual = self._repositorio.obtener(proveedor)
        if version_esperada is not None and (actual.version if actual else 0) != version_esperada:
            raise ConflictoConfiguracionProveedor(
                "La configuración del proveedor cambió. Consulta su revisión vigente.",
            )
        preparada = self._preparar(
            proveedor=proveedor, api_key=api_key,
            parametros_proveedor=parametros_proveedor, configuracion_actual=actual,
        )
        return self._comprobar(preparada)

    def validar_para_guardado(
        self, *, proveedor: str, api_key: str | None,
        parametros_proveedor: Mapping[str, str] | None,
        configuracion_actual: ConfiguracionProveedor | None,
        permisos: Set[str],
    ) -> CredencialInferenciaPreparada:
        """Prepara la copia que leyó quien guarda, sin releer el repositorio.

        Solo VALIDA permite guardar. El repositorio comprueba luego la revisión
        bajo bloqueo para cubrir cambios durante la validación remota.
        """
        exigir_administracion_inferencia(permisos)
        preparada = self._preparar(
            proveedor=self._normalizar_proveedor(proveedor), api_key=api_key,
            parametros_proveedor=parametros_proveedor,
            configuracion_actual=configuracion_actual,
        )
        resultado = self._comprobar(preparada)
        if not resultado.es_valida:
            raise CredencialInferenciaNoValidada(resultado)
        return preparada

    def _preparar(
        self, *, proveedor: str, api_key: str | None,
        parametros_proveedor: Mapping[str, str] | None,
        configuracion_actual: ConfiguracionProveedor | None,
    ) -> CredencialInferenciaPreparada:
        if configuracion_actual is not None and configuracion_actual.proveedor_id != proveedor:
            raise ValueError("La configuración guardada pertenece a otro proveedor.")
        if api_key is None:
            if configuracion_actual is None:
                raise ValueError("Ingresa una API key para el proveedor seleccionado.")
            api_key = self._cifrado.descifrar(configuracion_actual.api_key_cifrada)
        if not isinstance(api_key, str) or not api_key.strip():
            raise ValueError("La API key del proveedor no puede estar vacía.")
        if parametros_proveedor is None:
            parametros_proveedor = (
                configuracion_actual.parametros_proveedor if configuracion_actual else {}
            )
        parametros = self._copiar_parametros(parametros_proveedor)
        normalizados = self._validador.normalizar_parametros(
            proveedor=proveedor, parametros_proveedor=parametros,
        )
        return CredencialInferenciaPreparada(
            proveedor=proveedor, api_key=api_key.strip(),
            parametros_proveedor=self._copiar_parametros(normalizados),
        )

    def _comprobar(self, preparada: CredencialInferenciaPreparada) -> ResultadoValidacionCredencial:
        resultado = self._validador.validar(
            proveedor=preparada.proveedor, api_key=preparada.api_key,
            parametros_proveedor=preparada.parametros_proveedor,
        )
        if (
            not isinstance(resultado, ResultadoValidacionCredencial)
            or resultado.proveedor != preparada.proveedor
        ):
            raise ValidacionCredencialNoDisponible(
                "No se obtuvo una validación para el proveedor seleccionado.",
            )
        return resultado

    @staticmethod
    def _normalizar_proveedor(proveedor: str) -> str:
        if not isinstance(proveedor, str) or not proveedor.strip():
            raise ValueError("El proveedor de inferencia es obligatorio.")
        proveedor = proveedor.strip().lower()
        if proveedor in {"proxy", "local", "ollama"}:
            raise ValueError("Proxy y Local no utilizan validación de credenciales externas.")
        return proveedor

    @staticmethod
    def _copiar_parametros(parametros: Mapping[str, str]) -> Mapping[str, str]:
        if not isinstance(parametros, Mapping):
            raise ValueError("Los parámetros del proveedor deben ser un mapeo de textos.")
        copia: dict[str, str] = {}
        for nombre, valor in parametros.items():
            if not isinstance(nombre, str) or not nombre.strip():
                raise ValueError("El nombre de cada parámetro debe ser un texto no vacío.")
            if not isinstance(valor, str) or not valor.strip():
                raise ValueError("El valor de cada parámetro debe ser un texto no vacío.")
            nombre = nombre.strip()
            if nombre in copia:
                raise ValueError("Los nombres de los parámetros no pueden repetirse.")
            copia[nombre] = valor.strip()
        return MappingProxyType(copia)
