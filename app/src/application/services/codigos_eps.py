"""Códigos del ERP que cambian de una EPS a otra.

Los valores de siempre (los de EMAPA) son los de por defecto. Cada EPS puede
sobreescribirlos en la sección ``codigos`` de su entrada del registro; lo que
no declara conserva el valor de por defecto.
"""

import copy
from dataclasses import dataclass

from app.src.core.model.indicadores.inspeccion_externa_indicadores import INDICADORES_INSPECCION_EXTERNA
from app.src.core.model.indicadores.inspeccion_interna_indicadores import INDICADORES_INSPECCION_INTERNA
from app.src.core.model.indicadores.targeta_lecturas_indicadores import INDICADORES_TARJETA_LECTURA
from app.src.infrastructure.config.registro_eps import ErrorRegistroEps, Eps, eps_del_caso

FORMA_FACTURACION_POR_DEFECTO = {"0": "Lectura", "1": "Asignado", "2": "Promedio"}
MODALIDAD_POR_DEFECTO = {"0": "DIF. LECTURAS", "1": "ASIGNADO", "2": "PROMEDIO"}
TIPO_ASIGNADO_POR_DEFECTO = "1"
METODOLOGIA_PROMEDIO_POR_DEFECTO = "LAS 6 ULTIMAS LECTURAS VALIDAS DEL MES"
# Las 6 columnas fijas de la matriz CATEGORÍA / UNIDADES DE USO del informe de
# sustentación: (sigla, nombre, códigos de categoría tarifaria que caen en ella).
CATEGORIAS_MATRIZ_POR_DEFECTO = (
    ("DOM", "DOMÉSTICO", frozenset({"001", "101"})),
    ("DOM 2", "DOMÉSTICO 2", frozenset({"002"})),
    ("COM", "COMERCIAL", frozenset({"015"})),
    ("IND", "INDUSTRIAL", frozenset({"022"})),
    ("EST", "ESTATAL", frozenset({"024"})),
    ("SOC", "SOCIAL", frozenset({"026", "027"})),
)

_CLAVES_VALIDAS = {
    "forma_facturacion", "modalidad", "tipo_asignado", "metodologia_promedio", "categorias_matriz",
    "indicadores_tarjeta_lectura", "indicadores_inspeccion_externa", "indicadores_inspeccion_interna",
}


@dataclass(frozen=True)
class CodigosErp:
    forma_facturacion: dict
    modalidad: dict
    tipo_asignado: str
    metodologia_promedio: str
    categorias_matriz: tuple
    indicadores_tarjeta_lectura: dict
    indicadores_inspeccion_externa: dict
    indicadores_inspeccion_interna: dict
    alertas_externa: frozenset
    alertas_interna: frozenset


def _combinar_tablas(base: dict, sobreescritura, nombre: str) -> dict:
    """Mezcla código por código; lo que la EPS no declara queda como estaba."""
    resultado = copy.deepcopy(base)
    if sobreescritura is None:
        return resultado
    if not isinstance(sobreescritura, dict):
        raise ErrorRegistroEps(f"codigos.{nombre} debe ser un objeto de tablas.")
    for tabla, codigos in sobreescritura.items():
        if not isinstance(codigos, dict):
            raise ErrorRegistroEps(f"codigos.{nombre}.{tabla} debe ser un objeto código: texto.")
        resultado.setdefault(tabla, {}).update({str(codigo): str(texto) for codigo, texto in codigos.items()})
    return resultado


def _mapa_simple(base: dict, sobreescritura, nombre: str) -> dict:
    if sobreescritura is None:
        return dict(base)
    if not isinstance(sobreescritura, dict):
        raise ErrorRegistroEps(f"codigos.{nombre} debe ser un objeto código: texto.")
    return {**base, **{str(codigo): str(texto) for codigo, texto in sobreescritura.items()}}


def _categorias_matriz(sobreescritura) -> tuple:
    if sobreescritura is None:
        return CATEGORIAS_MATRIZ_POR_DEFECTO
    if not isinstance(sobreescritura, list) or not sobreescritura:
        raise ErrorRegistroEps("codigos.categorias_matriz debe ser una lista de columnas.")
    columnas = []
    for columna in sobreescritura:
        if not isinstance(columna, dict) or not columna.get("sigla") or not columna.get("nombre"):
            raise ErrorRegistroEps("Cada columna de codigos.categorias_matriz necesita sigla, nombre y codigos.")
        columnas.append((str(columna["sigla"]), str(columna["nombre"]),
                         frozenset(str(codigo) for codigo in columna.get("codigos") or [])))
    return tuple(columnas)


def _alertas_externa(indicadores: dict) -> frozenset:
    pares = (("fugas", "1"), ("funcionamed", "0"), ("estadocaja", "002"), ("estconexion", "002"),
             ("atipico", "1"), ("tipofugas", "002"), ("tipofugas", "003"), ("tipofugas", "004"))
    return frozenset(indicadores[tabla][codigo] for tabla, codigo in pares if codigo in indicadores.get(tabla, {}))


def _alertas_interna(indicadores: dict) -> frozenset:
    pares = (("atipico", "1"), ("estadoabas", "2"))
    return frozenset(indicadores[tabla][codigo] for tabla, codigo in pares if codigo in indicadores.get(tabla, {}))


def construir_codigos(sobreescrituras: dict | None) -> CodigosErp:
    sobreescrituras = sobreescrituras or {}
    desconocidas = set(sobreescrituras) - _CLAVES_VALIDAS
    if desconocidas:
        raise ErrorRegistroEps(f"Claves desconocidas en codigos: {', '.join(sorted(desconocidas))}.")
    tarjeta = _combinar_tablas(INDICADORES_TARJETA_LECTURA, sobreescrituras.get("indicadores_tarjeta_lectura"),
                               "indicadores_tarjeta_lectura")
    externa = _combinar_tablas(INDICADORES_INSPECCION_EXTERNA, sobreescrituras.get("indicadores_inspeccion_externa"),
                               "indicadores_inspeccion_externa")
    interna = _combinar_tablas(INDICADORES_INSPECCION_INTERNA, sobreescrituras.get("indicadores_inspeccion_interna"),
                               "indicadores_inspeccion_interna")
    # La categoría tarifaria de la inspección interna es la misma de la tarjeta.
    interna["catetar"] = tarjeta["catetar"]
    return CodigosErp(
        forma_facturacion=_mapa_simple(FORMA_FACTURACION_POR_DEFECTO, sobreescrituras.get("forma_facturacion"), "forma_facturacion"),
        modalidad=_mapa_simple(MODALIDAD_POR_DEFECTO, sobreescrituras.get("modalidad"), "modalidad"),
        tipo_asignado=str(sobreescrituras.get("tipo_asignado") or TIPO_ASIGNADO_POR_DEFECTO),
        metodologia_promedio=str(sobreescrituras.get("metodologia_promedio") or METODOLOGIA_PROMEDIO_POR_DEFECTO),
        categorias_matriz=_categorias_matriz(sobreescrituras.get("categorias_matriz")),
        indicadores_tarjeta_lectura=tarjeta,
        indicadores_inspeccion_externa=externa,
        indicadores_inspeccion_interna=interna,
        alertas_externa=_alertas_externa(externa),
        alertas_interna=_alertas_interna(interna),
    )


CODIGOS_POR_DEFECTO = construir_codigos(None)
_por_eps: dict[str, tuple[dict, CodigosErp]] = {}


def codigos_de(eps: Eps) -> CodigosErp:
    if not eps.codigos:
        return CODIGOS_POR_DEFECTO
    guardado = _por_eps.get(eps.codigo)
    if guardado is None or guardado[0] != eps.codigos:
        guardado = (eps.codigos, construir_codigos(eps.codigos))
        _por_eps[eps.codigo] = guardado
    return guardado[1]


def codigos_del_caso(eps_codigo: str | None = None) -> CodigosErp:
    """Códigos de la EPS del caso o, sin código, de la petición en curso."""
    return codigos_de(eps_del_caso(eps_codigo))
