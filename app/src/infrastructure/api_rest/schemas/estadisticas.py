"""Contrato de las dos vistas: evolución temporal y atenciones por usuario."""

from datetime import date, datetime

from pydantic import BaseModel, ConfigDict, Field

from app.src.core.model.estadisticas import AgrupacionAtenciones


class TotalesAtencionesSchema(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    atenciones_finalizadas: int
    reclamos_unicos: int
    en_atencion: int


class PuntoAtencionesSchema(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    periodo: date
    atenciones_finalizadas: int
    reclamos_unicos: int


class AtencionesUsuarioSchema(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    usuario: str | None
    atenciones_finalizadas: int
    reclamos_unicos: int
    en_atencion: int


class CriteriosAtencionesSchema(BaseModel):
    zona_horaria: str = "America/Lima"
    fecha_finalizacion: str = "casos.actualizado_en"
    atribucion_usuario: str = "creado_por: usuario que abrió la atención"
    alcance_en_atencion: str = "Estado actual, independiente del intervalo consultado"
    alcance_finalizadas: str = "Atenciones cerradas en Yumi; no acredita resolución en SYSCO"
    reaperturas: str = "Cada atención cuenta; reclamos_unicos deduplica por codreclamo"


class ResumenAtencionesResponse(BaseModel):
    desde: date
    hasta: date
    agrupacion: AgrupacionAtenciones
    totales: TotalesAtencionesSchema
    serie_temporal: list[PuntoAtencionesSchema]
    por_usuario: list[AtencionesUsuarioSchema]
    criterios: CriteriosAtencionesSchema = Field(default_factory=CriteriosAtencionesSchema)
    generado_en: datetime
