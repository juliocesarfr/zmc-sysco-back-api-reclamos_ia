from pydantic import BaseModel


class ModeloEpsResponse(BaseModel):
    valor: str
    etiqueta: str


class ConfiguracionEpsResponse(BaseModel):
    codigo: str
    nombre: str
    razon_social: str
    sigla_informe: str
    ciudad: str
    destinatario: str
    cargo_destinatario: str
    asunto_conciliacion: str
    reglamentos: list[str]
    modelos: list[ModeloEpsResponse]
    modelo_por_defecto: str
    nombre_asistente: str
    tipos_reclamo_habilitados: list[str]
