"""Consulta en vivo de modelos compatibles con chat, sin preferencia fija.

Las estrategias adaptan los catálogos de cada proveedor e incluyen opciones
gratuitas y de pago. La gratuidad es desconocida cuando la respuesta no aporta
información explícita suficiente. No se utilizan listas de referencia para
reemplazar una consulta fallida ni se valida aquí la credencial.
"""

import logging
from decimal import Decimal, InvalidOperation, localcontext
from typing import Callable, NamedTuple

import httpx

logger = logging.getLogger("tools.llm.descubrimiento")

# Timeout corto: esto alimenta un selector de UI. Si un proveedor tarda más que
# esto, se informa el fallo y el selector queda sin opciones descubiertas.
TIMEOUT_DESCUBRIMIENTO = 12.0

# Familias que el proveedor lista pero que NO sirven para chat (transcripción,
# embeddings, moderación, voz, imagen). Se filtran por subcadena del id porque
# ningún proveedor expone un campo homogéneo para distinguirlas.
_NO_CHAT = (
    "whisper", "embed", "guard", "orpheus", "tts", "rerank", "moderation",
    "safeguard", "imagen", "veo", "image", "aqa", "bge-", "reranker",
)


class PreciosModeloDescubierto(NamedTuple):
    """Precios base por millón de tokens; no equivalen al total facturado."""

    moneda: str
    unidad_tokens: int
    entrada: str | None
    salida: str | None
    entrada_variable: bool = False
    salida_variable: bool = False
    tarifas_condicionales: bool = False


class ModeloDescubierto(NamedTuple):
    id: str
    nombre: str
    gratuito: bool | None
    precios: PreciosModeloDescubierto | None = None


def es_modelo_de_chat(modelo_id: str) -> bool:
    return not any(t in modelo_id.lower() for t in _NO_CHAT)


def _get(url: str, api_key: str, params: dict | None = None) -> dict | list:
    r = httpx.get(
        url,
        headers={"Authorization": f"Bearer {api_key}"} if api_key else {},
        params=params,
        timeout=TIMEOUT_DESCUBRIMIENTO,
    )
    r.raise_for_status()
    return r.json()


def _listar(base_url: str, api_key: str) -> list[dict]:
    """GET /models estándar (OpenAI-compatible)."""
    res = _get(base_url.rstrip("/") + "/models", api_key)
    if isinstance(res, list):
        modelos = res
    elif isinstance(res, dict) and not res.get("error") and res.get("success") is not False:
        modelos = res.get("data")
    else:
        modelos = None
    if not isinstance(modelos, list) or any(
        not isinstance(m, dict) or not isinstance(m.get("id"), str) or not m["id"].strip()
        for m in modelos
    ):
        raise ValueError("El proveedor devolvió un catálogo de modelos con formato inesperado.")
    return modelos


def _decimal_openrouter(valor: object) -> Decimal | None:
    """Interpreta precios sin flotantes binarios ni reflejar valores inválidos."""
    texto = str(valor)
    if len(texto) > 128:
        return None
    try:
        importe = Decimal(texto)
    except InvalidOperation:
        return None
    if not importe.is_finite() or (importe < 0 and importe != -1):
        return None
    return importe


def _precio_por_millon(valor: object) -> tuple[str | None, bool]:
    importe = _decimal_openrouter(valor)
    if importe is None:
        return None, False
    if importe == -1:
        return None, True
    if importe == 0:
        return "0.00", False
    # Evita expandir exponentes arbitrarios en una respuesta malformada.
    if abs(importe.adjusted()) > 100:
        return None, False
    with localcontext() as contexto:
        contexto.prec = max(28, len(importe.as_tuple().digits) + 6)
        convertido = importe * Decimal(1_000_000)
    entero, _, decimales = format(convertido, "f").partition(".")
    # Conserva importes pequeños y precisión adicional, con al menos 2 decimales.
    return f"{entero}.{decimales.rstrip('0').ljust(2, '0')}", False


def _precios_openrouter(precios: object) -> PreciosModeloDescubierto | None:
    if not isinstance(precios, dict):
        return None
    entrada, entrada_variable = _precio_por_millon(precios.get("prompt"))
    salida, salida_variable = _precio_por_millon(precios.get("completion"))
    if entrada is None and salida is None and not entrada_variable and not salida_variable:
        return None
    return PreciosModeloDescubierto(
        moneda="USD", unidad_tokens=1_000_000,
        entrada=entrada, salida=salida,
        entrada_variable=entrada_variable, salida_variable=salida_variable,
        tarifas_condicionales=bool(precios.get("overrides")),
    )


def _gratuidad_openrouter(precios: object) -> bool | None:
    """Requiere precios de entrada/salida y contempla otros cargos publicados."""
    if not isinstance(precios, dict) or not {"prompt", "completion"}.issubset(precios):
        return None
    cambios = precios.get("overrides") or []
    if not isinstance(cambios, list) or any(not isinstance(c, dict) for c in cambios):
        return None
    importes = []
    registros = [{k: v for k, v in precios.items() if k != "overrides"}, *cambios]
    condiciones = {"min_prompt_tokens", "utc_start", "utc_end", "utc_days"}
    for registro in registros:
        for campo, valor in registro.items():
            if campo in condiciones:
                continue
            importe = _decimal_openrouter(valor)
            if importe is None or importe < 0:
                return None
            importes.append(importe)
    return all(importe == 0 for importe in importes)


# --------------------------------------------------------------------------
# Estrategias por proveedor
# --------------------------------------------------------------------------

def _openrouter(base_url: str, api_key: str) -> list[ModeloDescubierto]:
    """Incluye modelos gratuitos y de pago; interpreta los precios publicados."""
    out = []
    for m in _listar(base_url, api_key):
        if not es_modelo_de_chat(m["id"]):
            continue
        arquitectura = m.get("architecture")
        modalidades = arquitectura.get("output_modalities") if isinstance(arquitectura, dict) else None
        if isinstance(modalidades, list) and "text" not in modalidades:
            continue
        out.append(ModeloDescubierto(
            m["id"], m.get("name") or m["id"], _gratuidad_openrouter(m.get("pricing")),
            precios=_precios_openrouter(m.get("pricing")),
        ))
    return out


def _groq(base_url: str, api_key: str) -> list[ModeloDescubierto]:
    """Conserva los modelos de texto activos sin asumir gratuidad."""
    out = []
    for m in _listar(base_url, api_key):
        if not m.get("active", True) or not es_modelo_de_chat(m["id"]):
            continue
        if "text" not in (m.get("output_modalities") or ["text"]):
            continue
        out.append(ModeloDescubierto(m["id"], m["id"], None))
    return out


def _mistral(base_url: str, api_key: str) -> list[ModeloDescubierto]:
    """Mistral no publica precio en /models, pero sí una capacidad explícita."""
    out = []
    for m in _listar(base_url, api_key):
        if (m.get("capabilities") or {}).get("completion_chat") and es_modelo_de_chat(m["id"]):
            out.append(ModeloDescubierto(m["id"], m.get("name") or m["id"], None))
    return out


def _plugsky(base_url: str, api_key: str) -> list[ModeloDescubierto]:
    """El tier explícito aporta información de precio, sin excluir opciones."""
    return [
        ModeloDescubierto(
            m["id"], m.get("name") or m["id"],
            True if m.get("tier") == "free" else False if m.get("tier") == "paid" else None,
        )
        for m in _listar(base_url, api_key)
        if es_modelo_de_chat(m["id"])
    ]


def _opencode(base_url: str, api_key: str) -> list[ModeloDescubierto]:
    """Incluye todos los modelos de chat sin deducir su precio del identificador."""
    return [
        ModeloDescubierto(m["id"], m["id"], None)
        for m in _listar(base_url, api_key)
        if es_modelo_de_chat(m["id"])
    ]


def _gemini(base_url: str, api_key: str) -> list[ModeloDescubierto]:
    """Gemini devuelve los ids con prefijo `models/`, que hay que quitar para
    poder usarlos como modelo en las peticiones de chat."""
    out = []
    for m in _listar(base_url, api_key):
        mid = m["id"].removeprefix("models/")
        if "gemini" in mid and es_modelo_de_chat(mid):
            out.append(ModeloDescubierto(mid, m.get("display_name") or mid, None))
    return out


def _cerebras(base_url: str, api_key: str) -> list[ModeloDescubierto]:
    return [
        ModeloDescubierto(m["id"], m["id"], None)
        for m in _listar(base_url, api_key)
        if es_modelo_de_chat(m["id"])
    ]


def _githubmodels(base_url: str, api_key: str) -> list[ModeloDescubierto]:
    """GitHub Models (Azure AI) devuelve los ids como:
    'azureml://registries/azure-openai/models/gpt-4o-mini/versions/1'
    Pero para el chat requiere el nombre corto ('gpt-4o-mini')."""
    out = []
    for m in _listar(base_url, api_key):
        mid = m["id"]
        # Extraer el nombre corto del medio de la URI
        if "/models/" in mid:
            partes = mid.split("/models/")
            if len(partes) > 1:
                mid = partes[1].split("/")[0]
        
        if es_modelo_de_chat(mid):
            out.append(ModeloDescubierto(mid, m.get("name") or mid, None))
    return out


def _cloudflare(base_url: str, api_key: str) -> list[ModeloDescubierto]:
    """Cloudflare NO soporta GET /v1/models (devuelve 405). Su catálogo vive en
    /ai/models/search, a nivel de cuenta y con filtro por tarea."""
    cuenta_url = base_url.rstrip("/").removesuffix("/v1")
    d = _get(
        cuenta_url + "/models/search",
        api_key,
        params={"task": "Text Generation", "per_page": 100},
    )
    if (
        not isinstance(d, dict) or d.get("success") is False
        or not isinstance(d.get("result"), list)
    ):
        raise ValueError("Cloudflare devolvió un catálogo de modelos con formato inesperado.")
    return [
        ModeloDescubierto(m["name"], m["name"], None)
        for m in d["result"]
        if isinstance(m, dict) and isinstance(m.get("name"), str)
        and m["name"].strip() and es_modelo_de_chat(m["name"])
    ]


def _openai_compat_generico(base_url: str, api_key: str) -> list[ModeloDescubierto]:
    """Consulta estándar para proveedores sin una estrategia de catálogo propia."""
    return [
        ModeloDescubierto(m["id"], m.get("name") or m["id"], None)
        for m in _listar(base_url, api_key)
        if es_modelo_de_chat(m["id"])
    ]


Estrategia = Callable[[str, str], list[ModeloDescubierto]]

ESTRATEGIAS: dict[str, Estrategia] = {
    "openrouter": _openrouter,
    "groq": _groq,
    "mistral": _mistral,
    "plugsky": _plugsky,
    "opencode": _opencode,
    "gemini": _gemini,
    "cerebras": _cerebras,
    "cloudflare": _cloudflare,
    "githubmodels": _githubmodels,
}


def descubrir_modelos(
    proveedor_id: str, base_url: str, api_key: str
) -> list[ModeloDescubierto]:
    """Modelos de chat obtenidos exclusivamente de la consulta al proveedor.

    Lanza la excepción si falla para que el llamador informe el error y registre
    el diagnóstico seguro, sin completar el catálogo con modelos de settings.
    """
    fn = ESTRATEGIAS.get(proveedor_id, _openai_compat_generico)
    modelos = fn(base_url, api_key)
    logger.info(
        "[DESCUBRIMIENTO] %s -> %d modelo(s) de chat", proveedor_id, len(modelos),
    )
    return modelos
