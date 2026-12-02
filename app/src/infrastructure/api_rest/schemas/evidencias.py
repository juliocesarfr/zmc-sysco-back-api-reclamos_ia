from pydantic import BaseModel, Field


class MesConsumo(BaseModel):
    anio: int
    mes: int
    etiqueta: str
    etiqueta_corta: str
    consumo: float | None = None
    consumo_medido: float | None = None
    consumo_facturado: float | None = None
    importe: float | None = None
    forma_facturacion: str | None = None
    lectura_anterior: float | None = None
    lectura_actual: float | None = None
    fecha_lectura: str | None = None
    estado_lectura: str | None = None
    nromed: str | None = None
    refacturado: bool = False
    # Rebaja aplicada al mes al refacturarlo (S/): importe - importe_rebaja es
    # lo que finalmente correspondía cobrar.
    importe_rebaja: float | None = None
    fecha_rebaja: str | None = None
    reclamado: bool = False


class IndicadoresConsumo(BaseModel):
    periodo: str
    anio: int
    mes: int
    consumo_reclamado: float | None = None
    consumo_medido: float | None = None
    importe_reclamado: float | None = None
    lectura_anterior: float | None = None
    lectura_actual: float | None = None
    fecha_lectura: str | None = None
    forma_facturacion: str | None = None
    promedio_previo: float | None = None
    meses_base: int = 0
    periodo_base: str | None = None
    minimo_previo: float | None = None
    maximo_previo: float | None = None
    veces_promedio: float | None = None
    variacion_pct: float | None = None
    nivel: str
    interpretacion: str


class PuntoInspeccion(BaseModel):
    punto: str
    resultado: str
    estado: str          # "conforme" | "alerta"


class PuntoAgua(BaseModel):
    tipo: str
    cantidad: int


class InspeccionExternaEvidencia(BaseModel):
    nroinspeccion: str | None = None
    fecha: str | None = None
    puntos: list[PuntoInspeccion] = []
    observaciones: list[str] = []
    alertas: int = 0


class InspeccionInternaEvidencia(BaseModel):
    nroinspeccion: str | None = None
    fecha: str | None = None
    puntos: list[PuntoInspeccion] = []
    puntos_agua: list[PuntoAgua] = []
    total_puntos_agua: int = 0
    unidades_uso: int = 0
    observaciones: list[str] = []
    alertas: int = 0


class Hito(BaseModel):
    fecha: str
    texto: str
    tipo: str


class Verificacion(BaseModel):
    id: int
    descripcion: str
    medio: str | None = None
    seccion: str
    resultado: str | None = None
    evidencia: str | None = None


class HechoEvidencia(BaseModel):
    """Hecho que el análisis dejó asociado a un medio probatorio."""

    id: str | None = None
    medio_id: str | None = None
    tipo: str
    clase: str = "problema"
    detalle: str
    periodo: str | None = None
    valor: dict | None = None


class MedioModeloEvidencia(BaseModel):
    """Entidad normalizada y hechos del modelo de un medio."""

    entidad: dict = Field(default_factory=dict)
    problemas: list[HechoEvidencia] = Field(default_factory=list)
    constataciones: list[HechoEvidencia] = Field(default_factory=list)


class ArticuloFundamentacion(BaseModel):
    article: str | None = None
    numeral: str | None = None
    texto: str | None = None
    aplica: bool | None = None


class ProblemaFundamentadoEvidencia(HechoEvidencia):
    medio_nombre: str
    accion: str | None = None
    responsable: str | None = None
    base_legal: str | None = None
    articulos: list[ArticuloFundamentacion] = Field(default_factory=list)


class FundamentacionEvidencia(BaseModel):
    texto: str | None = None
    problemas: list[ProblemaFundamentadoEvidencia] = Field(default_factory=list)


class FactorDictamenEvidencia(BaseModel):
    criterio: str
    nombre: str = ""
    aplica: str = "no_evaluado"
    favorece: str | None = None
    hechos: list[str] = Field(default_factory=list)
    explicacion: str = ""
    fuerza: str = ""
    estado_criterio: str = ""


class DictamenEvidencia(BaseModel):
    veredicto: str | None = None
    estado: str = ""
    factores: list[FactorDictamenEvidencia] = Field(default_factory=list)
    conflictos: list[str] = Field(default_factory=list)
    pruebas_faltantes: list[str] = Field(default_factory=list)
    veredicto_propuesto: str | None = None
    razonamiento: str = ""
    regla: str = ""


class ObjetivoEvidencia(BaseModel):
    id: int
    descripcion: str
    medio: str | None = None
    determinante: bool = False
    resultado: str | None = None
    evidencia: str | None = None


class MotivoEvidencia(BaseModel):
    codigo: str
    objetivos_afectados: list[int] = Field(default_factory=list)
    descripcion: str
    evidencia_pendiente: str | None = None
    accion_necesaria: str | None = None


class ConclusionEvidencia(BaseModel):
    veredicto: str | None = None
    texto: str | None = None
    estado_evaluacion: str = "pendiente"
    mensaje_evaluacion: str | None = None
    origen_decision: str | None = None
    motivos: list[MotivoEvidencia] = Field(default_factory=list)
    objetivos: list[ObjetivoEvidencia] = Field(default_factory=list)
    dictamen: DictamenEvidencia | None = None
    hechos: dict[str, dict] = Field(default_factory=dict)


class DisponibilidadEvidencias(BaseModel):
    consumo: bool = False
    inspeccion_externa: bool = False
    inspeccion_interna: bool = False


class ResumenEvidenciasResponse(BaseModel):
    codreclamo: str
    veredicto: str | None = None
    verificaciones: list[Verificacion] = Field(default_factory=list)
    linea_tiempo: list[Hito] = Field(default_factory=list)
    conclusion: ConclusionEvidencia | None = None


class EvidenciasResponse(BaseModel):
    codreclamo: str
    suministro: str | None = None
    clasificacion: str | None = None
    tipo_reclamo: str | None = None
    meses_reclamados: str | None = None
    periodos_reclamados: list[str] = []
    fecha_recepcion: str | None = None
    veredicto: str | None = None
    verificaciones: list[Verificacion] = Field(default_factory=list)
    serie: list[MesConsumo] = Field(default_factory=list)
    indicadores: IndicadoresConsumo | None = None
    inspeccion_externa: InspeccionExternaEvidencia | None = None
    inspeccion_interna: InspeccionInternaEvidencia | None = None
    linea_tiempo: list[Hito] = Field(default_factory=list)
    # Contrato estructurado de la vista unificada. `entidad` y `valor` siguen
    # siendo libres porque cada medio tiene campos propios, pero la envoltura
    # compartida se valida aquí para detectar cambios incompatibles.
    medios: dict[str, MedioModeloEvidencia] = Field(default_factory=dict)
    fundamentacion: FundamentacionEvidencia | None = None
    conclusion: ConclusionEvidencia | None = None
    disponible: DisponibilidadEvidencias
    generado: str


class FotoEvidencia(BaseModel):
    id: str
    categoria: str       # "lectura" | "inspeccion" | "formulario" | "otra"
    titulo: str
    fecha: str | None = None
    periodo: str | None = None
    nombre: str | None = None
    mime: str
    ancho: int | None = None
    alto: int | None = None
    kb: int
    base64: str


class ConsultaFotos(BaseModel):
    desde: str
    hasta: str
    archivos: int


class FotosEvidenciaResponse(BaseModel):
    codreclamo: str
    fotos: list[FotoEvidencia] = []
    consultas: list[ConsultaFotos] = []
    omitidas: dict[str, int] = {}
    resumen: dict[str, int] = {}
    tiempo_s: float = 0
    obtenido: str
    desde_cache: bool = False
