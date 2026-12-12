"""Publica la configuración inicial de inferencia de un servidor con la base vacía.

Equivale al antiguo modo automático: un combo de Proxy con los proveedores
externos que tienen API key en el entorno, en el orden de PROVEEDORES_EXTERNOS.
Usa los mismos servicios que los endpoints /admin, de modo que las claves se
validan, se cifran con YUMI_INFERENCIA_CLAVE_CIFRADO y se guardan en la base.

Uso desde /code:
    python -m app.src.herramientas.configurar_inferencia_inicial [--validar] [--forzar]
"""

import argparse
import sys
from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import datetime, timezone

from fastapi import FastAPI

from app.src.application.services.llm.configuracion_inferencia_service import (
    ConfiguracionInferenciaNoDefinida, ConfiguracionInferenciaService,
)
from app.src.application.services.llm.permisos_inferencia import PERMISO_ADMINISTRAR_INFERENCIA
from app.src.application.services.llm.validacion_credencial_service import CredencialInferenciaNoValidada
from app.src.core.model.proxy_combo import ModeloComboProxy
from app.src.core.model.validacion_credencial import (
    AlcanceValidacionCredencial, EstadoValidacionCredencial, ResultadoValidacionCredencial,
)
from app.src.infrastructure.adapters.llm.validacion_credenciales.registro import RegistroValidacionCredenciales
from app.src.infrastructure.api_rest.deps import PROVEEDORES_EXTERNOS, catalogo_externo
from app.src.infrastructure.config.settings import settings
from app.src.infrastructure.security.cifrado_secretos import CifradoSecretosNoDisponible
from app.src.main import iniciar_configuracion_inferencia

AUTOR = "sistema:despliegue"
PERMISOS = frozenset({PERMISO_ADMINISTRAR_INFERENCIA})
NOMBRE_COMBO = "Automático"


@dataclass
class ProveedorCandidato:
    proveedor_id: str
    modelos: list[str] = field(default_factory=list)
    tiene_key: bool = False
    parametros: dict[str, str] = field(default_factory=dict)
    motivo_omision: str | None = None


@dataclass
class ResultadoConfiguracion:
    estado: str  # ya_configurada | publicada | validado | error
    mensaje: str = ""
    candidatos: list[ProveedorCandidato] = field(default_factory=list)

    @property
    def incluidos(self) -> list[ProveedorCandidato]:
        return [candidato for candidato in self.candidatos if candidato.motivo_omision is None]

    @property
    def omitidos(self) -> list[ProveedorCandidato]:
        return [candidato for candidato in self.candidatos if candidato.motivo_omision is not None]


class ValidadorSinRed:
    """Normaliza parámetros como el oficial, pero no consulta al proveedor."""

    def __init__(self, proveedores):
        self._registro = RegistroValidacionCredenciales(proveedores)

    def normalizar_parametros(self, *, proveedor: str, parametros_proveedor: Mapping[str, str]):
        return self._registro.normalizar_parametros(
            proveedor=proveedor, parametros_proveedor=parametros_proveedor,
        )

    def validar(self, *, proveedor: str, api_key: str, parametros_proveedor: Mapping[str, str]):
        return ResultadoValidacionCredencial(
            proveedor=proveedor, estado=EstadoValidacionCredencial.VALIDA,
            alcance=AlcanceValidacionCredencial.AUTENTICACION,
            mensaje="Comprobación remota omitida por --sin-validar-remoto.",
        )


def _clave_del_entorno(proveedor_id: str) -> str:
    return (getattr(settings, f"{proveedor_id}_api_key", "") or "").strip()


def detectar_candidatos() -> list[ProveedorCandidato]:
    """Proveedores externos en el orden histórico, con todos sus modelos."""
    externos = catalogo_externo()
    candidatos = []
    for proveedor_id in PROVEEDORES_EXTERNOS:
        candidato = ProveedorCandidato(proveedor_id=proveedor_id)
        candidatos.append(candidato)
        if proveedor_id not in externos or not externos[proveedor_id].modelos:
            candidato.motivo_omision = "no tiene modelo de referencia en el catálogo"
            continue
        candidato.modelos = list(dict.fromkeys(externos[proveedor_id].modelos))
        candidato.tiene_key = bool(_clave_del_entorno(proveedor_id))
        if not candidato.tiene_key:
            candidato.motivo_omision = "sin API key en el entorno"
            continue
        if proveedor_id == "cloudflare":
            codigo_cuenta = (settings.cloudflare_account_id or "").strip()
            if not codigo_cuenta:
                candidato.motivo_omision = "falta CLOUDFLARE_ACCOUNT_ID"
                continue
            candidato.parametros = {"account_id": codigo_cuenta}
    return candidatos


def _guardar_proveedor(servicio, candidato: ProveedorCandidato) -> None:
    existente = servicio.consultar(candidato.proveedor_id, permisos=PERMISOS)
    servicio.guardar(
        proveedor_id=candidato.proveedor_id,
        api_key=_clave_del_entorno(candidato.proveedor_id),
        parametros_proveedor=candidato.parametros or None,
        version_esperada=existente.version if existente else 0,
        actualizado_por=AUTOR, permisos=PERMISOS,
    )


def _publicar_proxy(app: FastAPI, candidatos: list[ProveedorCandidato]) -> None:
    proxy = app.state.servicio_proxy
    inferencia: ConfiguracionInferenciaService = app.state.servicio_inferencia
    modelos = [
        (candidato.proveedor_id, modelo) for candidato in candidatos for modelo in candidato.modelos
    ]
    items = tuple(
        ModeloComboProxy(
            proveedor_id=proveedor_id, modelo_id=modelo, nombre_modelo=modelo, posicion=posicion,
        )
        for posicion, (proveedor_id, modelo) in enumerate(modelos)
    )
    nombres = {combo.nombre for combo in proxy.listar(permisos=PERMISOS)}
    nombre = NOMBRE_COMBO
    if nombre in nombres:
        nombre = f"{NOMBRE_COMBO} {datetime.now(timezone.utc):%Y-%m-%d %H:%M}"
    combo = proxy.crear(nombre=nombre, items=items, actualizado_por=AUTOR, permisos=PERMISOS)
    seleccion_proxy = proxy.consultar_configuracion(permisos=PERMISOS)
    proxy.activar(
        combo_id=combo.id, revision_esperada=seleccion_proxy.revision,
        revision_combo_esperada=combo.revision, actualizado_por=AUTOR, permisos=PERMISOS,
    )
    try:
        version_actual = inferencia.consultar().version
    except ConfiguracionInferenciaNoDefinida:
        version_actual = 0
    inferencia.publicar(
        proveedor="proxy", modelo=None, version_esperada=version_actual,
        actualizado_por=AUTOR, permisos=PERMISOS,
    )


def configurar(*, solo_validar: bool = False, forzar: bool = False, validar_remoto: bool = True) -> ResultadoConfiguracion:
    candidatos = detectar_candidatos()
    resultado = ResultadoConfiguracion(estado="error", candidatos=candidatos)
    con_key = [candidato for candidato in candidatos if candidato.motivo_omision is None]

    if solo_validar:
        resultado.estado = "validado"
        if not settings.yumi_inferencia_clave_cifrado.get_secret_value().strip():
            resultado.mensaje = "Aviso: falta YUMI_INFERENCIA_CLAVE_CIFRADO; sin ella no se podrá publicar."
        return resultado

    if not con_key:
        resultado.mensaje = "Ningún proveedor externo tiene API key en el entorno; no hay nada que publicar."
        return resultado
    if not settings.yumi_inferencia_clave_cifrado.get_secret_value().strip():
        resultado.mensaje = (
            "Falta YUMI_INFERENCIA_CLAVE_CIFRADO. Genera una con: python -c \"from cryptography.fernet "
            "import Fernet; print(Fernet.generate_key().decode())\" y configúrala antes de ejecutar."
        )
        return resultado

    validador = None if validar_remoto else ValidadorSinRed(catalogo_externo().keys())
    app = FastAPI()
    base = iniciar_configuracion_inferencia(app, validador)
    try:
        try:
            actual = app.state.servicio_inferencia.consultar()
        except ConfiguracionInferenciaNoDefinida:
            actual = None
        if actual is not None and not forzar:
            resultado.estado = "ya_configurada"
            resultado.mensaje = (
                f"Ya hay configuración publicada (proveedor {actual.proveedor}, versión {actual.version}). "
                "No se cambia nada; usa --forzar para reemplazarla."
            )
            return resultado

        for candidato in con_key:
            try:
                _guardar_proveedor(app.state.servicio_proveedores, candidato)
            except CredencialInferenciaNoValidada as error:
                candidato.motivo_omision = f"la API key no pasó la validación ({error.resultado.estado.value}): {error}"
            except (CifradoSecretosNoDisponible, ValueError) as error:
                candidato.motivo_omision = f"no se pudo guardar: {error}"
        guardados = [candidato for candidato in candidatos if candidato.motivo_omision is None]
        if not guardados:
            resultado.mensaje = "Ningún proveedor pudo guardarse; no se publicó nada."
            return resultado
        _publicar_proxy(app, guardados)
        resultado.estado = "publicada"
        resultado.mensaje = "Configuración publicada en modo Proxy."
        return resultado
    except CifradoSecretosNoDisponible as error:
        resultado.mensaje = str(error)
        return resultado
    finally:
        base.cerrar_conexion()


def _redactar(texto: str) -> str:
    for proveedor_id in PROVEEDORES_EXTERNOS:
        clave = _clave_del_entorno(proveedor_id)
        if len(clave) >= 8:
            texto = texto.replace(clave, "***")
    return texto


def imprimir_resumen(resultado: ResultadoConfiguracion, solo_validar: bool) -> None:
    lineas = [f"Estado: {resultado.estado}"]
    if resultado.mensaje:
        lineas.append(resultado.mensaje)
    if resultado.estado in {"publicada", "validado", "error"} or solo_validar:
        lineas.append("Modo: proxy" + (" (simulación, no se publicó)" if solo_validar else ""))
        lineas.append("Combo: " + (" > ".join(
            f"{c.proveedor_id}/{modelo}" for c in resultado.incluidos for modelo in c.modelos) or "(vacío)"))
        lineas.append("Proveedores:")
        for candidato in resultado.candidatos:
            marca = "incluido" if candidato.motivo_omision is None else f"omitido: {candidato.motivo_omision}"
            lineas.append(f"  - {candidato.proveedor_id}: tiene key: {'sí' if candidato.tiene_key else 'no'}; {marca}")
    print(_redactar("\n".join(lineas)))


def main(argumentos: list[str] | None = None) -> int:
    analizador = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    analizador.add_argument("--validar", action="store_true", help="muestra el combo sin publicar ni abrir la base")
    analizador.add_argument("--forzar", action="store_true", help="publica aunque ya haya configuración")
    analizador.add_argument("--sin-validar-remoto", action="store_true",
                            help="no consulta a los proveedores para comprobar cada key (necesario para opencode y plugsky)")
    datos = analizador.parse_args(argumentos)
    resultado = configurar(
        solo_validar=datos.validar, forzar=datos.forzar, validar_remoto=not datos.sin_validar_remoto,
    )
    imprimir_resumen(resultado, datos.validar)
    return 0 if resultado.estado in {"publicada", "ya_configurada", "validado"} else 1


if __name__ == "__main__":
    sys.exit(main())
