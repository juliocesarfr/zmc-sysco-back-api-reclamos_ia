"""Contratos públicos del Proxy: combos y orden de tarjetas, nunca conexiones."""

from datetime import datetime

from pydantic import BaseModel, ConfigDict, Field, StrictInt

from app.src.core.model.proxy_combo import ModeloComboProxy


class ModeloComboRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    proveedor_id: str = Field(min_length=1, max_length=100)
    modelo_id: str = Field(min_length=1, max_length=512)
    nombre_modelo: str | None = Field(default=None, min_length=1, max_length=512)

    def a_dominio(self, posicion: int) -> ModeloComboProxy:
        return ModeloComboProxy(
            proveedor_id=self.proveedor_id, modelo_id=self.modelo_id,
            nombre_modelo=self.nombre_modelo if self.nombre_modelo is not None else self.modelo_id,
            posicion=posicion,
        )


class CrearComboRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    nombre: str = Field(min_length=1, max_length=100)
    # El orden de la lista determina las posiciones; el servidor las numera.
    items: list[ModeloComboRequest] = Field(default_factory=list)


class GuardarComboRequest(CrearComboRequest):
    items: list[ModeloComboRequest] = Field(...)
    revision_esperada: StrictInt = Field(ge=1)


class ActivarComboRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    combo_id: str = Field(min_length=1, max_length=100)
    revision_esperada: StrictInt = Field(ge=0)
    revision_combo_esperada: StrictInt = Field(ge=1)


class ModeloComboResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    proveedor_id: str
    modelo_id: str
    nombre_modelo: str
    posicion: int


class ComboProxyResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: str
    nombre: str
    revision: int
    creado_por: str
    creado_en: datetime
    actualizado_por: str
    actualizado_en: datetime
    items: list[ModeloComboResponse]
    activo: bool


class ConfiguracionProxyResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    combo_activo_id: str | None
    revision: int
    actualizado_por: str | None
    actualizado_en: datetime | None
    combo_activo: ComboProxyResponse | None
