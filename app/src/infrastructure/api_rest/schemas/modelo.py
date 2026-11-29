from typing import Literal

from pydantic import BaseModel, ConfigDict, Field


class ModeloResponse(BaseModel):
    id: str
    # "local" = corre en Ollama (VPS) | "externo" = corre en la nube (OpenRouter)
    tipo: str = "local"


class ModelosListResponse(BaseModel):
    """Referencia legada del combo; no es un resultado de descubrimiento."""

    modelos: list[ModeloResponse]


class ProveedorResponse(BaseModel):
    id: str                        # "local" | "openrouter" | "openai" | "gemini"
    label: str                     # nombre visible
    tipo: str                      # "ollama" | "openai_compat"
    requiere_key: bool             # si el administrador debe configurar una API key
    credencial_configurada: bool = False
    configuracion_version: int | None = None
    # Vacío para externos: sus opciones se consultan en /modelos/proveedor/{id}.
    modelos: list[str] = Field(default_factory=list)
    disponible: bool = True        # false = no cumple requisitos para elegirse
    motivo_no_disponible: str | None = None
    validacion_credencial_disponible: bool = False
    motivo_validacion_no_disponible: str | None = None
    parametros_requeridos: list[str] = Field(default_factory=list)
    parametros_predeterminados: dict[str, str] = Field(default_factory=dict)
    opciones_parametros: dict[str, list[str]] = Field(default_factory=dict)


class ProveedoresListResponse(BaseModel):
    proveedores: list[ProveedorResponse]
    # Selección central vigente, o None antes de la primera publicación.
    proveedor_default: str | None
    configuracion_version: int | None = None


class PreciosModeloResponse(BaseModel):
    """Tarifas base del catálogo; importes decimales exactos como texto."""

    model_config = ConfigDict(from_attributes=True)

    moneda: Literal["USD"] = "USD"
    unidad_tokens: Literal[1000000] = 1_000_000
    entrada: str | None = None
    salida: str | None = None
    entrada_variable: bool = False
    salida_variable: bool = False
    tarifas_condicionales: bool = False


class ModeloDisponibleResponse(BaseModel):
    id: str
    nombre: str
    # None indica que la respuesta no permite determinar la gratuidad.
    gratuito: bool | None = None
    precios: PreciosModeloResponse | None = None


class ModelosProveedorResponse(BaseModel):
    """Opciones obtenidas de la consulta al proveedor, sin modelos añadidos."""
    proveedor: str
    modelos: list[ModeloDisponibleResponse] = Field(default_factory=list)
    # True también admite un resultado vacío; no acredita la API key.
    # False no incluye listas estáticas de sustitución. Proxy no consulta.
    descubierto: bool
    error: str | None = None
    codigo_error: str | None = None
    version_proveedor: int | None = None


class ModelosCargadosResponse(BaseModel):
    modelos: list[str] = Field(default_factory=list, description="Modelos actualmente en memoria")


class ModeloAccionRequest(BaseModel):
    modelo: str = Field(description="Nombre del modelo (tal como lo devuelve /modelos)")


class ModeloAccionResponse(BaseModel):
    modelo: str
    ok: bool
    en_memoria: bool
    tiempo: float
    error: str | None = None
