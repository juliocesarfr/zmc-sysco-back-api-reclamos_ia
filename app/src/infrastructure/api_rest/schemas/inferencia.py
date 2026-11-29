"""Contratos para el frontend administrativo; ninguna respuesta incluye claves."""

from datetime import datetime
from typing import Annotated

from pydantic import BaseModel, ConfigDict, Field, SecretStr, StrictInt, StringConstraints, model_validator

from app.src.core.model.validacion_credencial import (
    AlcanceValidacionCredencial, EstadoValidacionCredencial,
)


NombreParametro = Annotated[str, StringConstraints(min_length=1, max_length=100)]
ValorParametro = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=512)]
ParametrosProveedor = Annotated[dict[NombreParametro, ValorParametro], Field(max_length=16)]


class SesionActualResponse(BaseModel):
    usuario_id: str | None
    empresa_id: str | None
    permisos: list[str]


class ConfiguracionInferenciaResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    proveedor: str
    modelo: str | None
    credencial_configurada: bool
    version: int
    actualizado_por: str
    actualizado_en: datetime
    parametros_proveedor: dict[str, str] = Field(default_factory=dict)
    version_proveedor: int | None = None
    combo_activo_id: str | None = None
    combo_activo_nombre: str | None = None
    revision_proxy: int | None = None
    revision_combo: int | None = None


class ConfiguracionProveedorResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    proveedor_id: str
    credencial_configurada: bool
    parametros_proveedor: dict[str, str] = Field(default_factory=dict)
    version: int
    actualizado_por: str
    actualizado_en: datetime


class GuardarProveedorRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    api_key: SecretStr | None = Field(default=None, max_length=16384)
    parametros_proveedor: ParametrosProveedor | None = None
    version_esperada: StrictInt = Field(ge=0)


class PublicarInferenciaRequest(BaseModel):
    """Selección global; admite únicamente valores legados que no cambian conexión."""

    model_config = ConfigDict(extra="forbid")

    proveedor: str = Field(min_length=1, max_length=100)
    modelo: str | None = Field(default=None, max_length=512)
    version_esperada: StrictInt = Field(ge=0)

    @model_validator(mode="before")
    @classmethod
    def aceptar_campos_legados_vacios(cls, datos: object) -> object:
        """Las versiones anteriores del formulario enviaban estos campos vacíos.

        Se retiran antes de validar sin devolverlos a la capa de aplicación.
        Una clave o parámetros con contenido requieren el endpoint de conexión;
        nunca se descartan silenciosamente cambios de credenciales.
        """
        if not isinstance(datos, dict):
            return datos
        if datos.get("api_key") is not None:
            raise ValueError(
                "Guarda la API key mediante PUT /admin/inferencia/proveedores/{proveedor_id}. "
                "La selección global solo admite proveedor, modelo y version_esperada.",
            )
        parametros = datos.get("parametros_proveedor")
        if parametros is not None and parametros != {}:
            raise ValueError(
                "Guarda los parámetros mediante PUT /admin/inferencia/proveedores/{proveedor_id}. "
                "La selección global no modifica la conexión del proveedor.",
            )
        return {
            clave: valor for clave, valor in datos.items()
            if clave not in {"api_key", "parametros_proveedor"}
        }


class ValidarCredencialRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    proveedor: str = Field(min_length=1, max_length=100)
    api_key: SecretStr | None = Field(default=None, max_length=16384)
    parametros_proveedor: ParametrosProveedor | None = None
    version_esperada: StrictInt | None = Field(default=None, ge=0)


class ValidacionCredencialResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    proveedor: str
    estado: EstadoValidacionCredencial
    alcance: AlcanceValidacionCredencial
    mensaje: str


class DescubrirModelosRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    api_key: SecretStr | None = Field(default=None, max_length=16384)
    parametros_proveedor: ParametrosProveedor | None = None
