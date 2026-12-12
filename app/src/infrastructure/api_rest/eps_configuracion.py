"""Configuración de la EPS de la petición, para que el frontend no lleve textos fijos."""

from fastapi import APIRouter, Depends

from app.src.infrastructure.api_rest.eps import eps_actual
from app.src.infrastructure.api_rest.schemas.eps import ConfiguracionEpsResponse, ModeloEpsResponse
from app.src.infrastructure.api_rest.sesion import requerir_sesion_emapa
from app.src.infrastructure.config.registro_eps import empresa_token_ctx

router = APIRouter(prefix="/eps", tags=["eps"], dependencies=[Depends(requerir_sesion_emapa)])


@router.get("/configuracion", response_model=ConfiguracionEpsResponse)
async def obtener_configuracion_eps() -> ConfiguracionEpsResponse:
    """Textos y opciones de la EPS que resolvió la petición. La razón social
    sale del registro y, si está vacía, del claim ``empresa`` del token; sin
    ninguno de los dos queda en blanco."""
    eps = eps_actual()
    return ConfiguracionEpsResponse(
        codigo=eps.codigo,
        nombre=eps.nombre,
        razon_social=eps.razon_social or empresa_token_ctx.get() or "",
        sigla_informe=eps.sigla_informe,
        ciudad=eps.ciudad,
        destinatario=eps.destinatario,
        cargo_destinatario=eps.cargo_destinatario,
        asunto_conciliacion=eps.asunto_conciliacion,
        reglamentos=list(eps.reglamentos),
        modelos=[ModeloEpsResponse(valor=modelo.valor, etiqueta=modelo.etiqueta) for modelo in eps.modelos],
        modelo_por_defecto=eps.modelo_por_defecto,
        nombre_asistente=eps.nombre_asistente,
        tipos_reclamo_habilitados=list(eps.tipos_reclamo_habilitados),
    )
