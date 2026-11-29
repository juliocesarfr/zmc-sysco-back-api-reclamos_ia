"""Administración de inferencia por lista de cuentas autorizadas en el servidor.

La sesión se valida con SYSCO y la identidad utiliza codemp + codusu. Los roles
o nombres declarados por el cliente no conceden permisos. La lista se carga
al arrancar desde YUMI_INFERENCIA_ADMINISTRADORES; vacía deniega a todos.
"""

from dataclasses import dataclass

from fastapi import Depends, HTTPException

from app.src.application.services.llm.configuracion_inferencia_service import PERMISO_ADMINISTRAR_INFERENCIA
from app.src.infrastructure.api_rest.sesion import (
    identidad_del_token_verificado, requerir_sesion_emapa,
)
from app.src.infrastructure.config.settings import settings


@dataclass(frozen=True)
class SesionActual:
    usuario_id: str | None
    empresa_id: str | None
    permisos: frozenset[str]


def resolver_permisos_inferencia(
    empresa_id: str | None, usuario_id: str | None,
) -> frozenset[str]:
    # Desactivar la comprobación de SYSCO en desarrollo no debe permitir
    # administrar credenciales compartidas con un JWT fabricado localmente.
    if not settings.emapa_verificar_sesion or not empresa_id or not usuario_id:
        return frozenset()
    cuentas = {entrada.strip() for entrada in settings.yumi_inferencia_administradores.split(",")}
    if f"{empresa_id}:{usuario_id}" in cuentas:
        return frozenset({PERMISO_ADMINISTRAR_INFERENCIA})
    return frozenset()


async def obtener_sesion_actual(token: str = Depends(requerir_sesion_emapa)) -> SesionActual:
    empresa_id, usuario_id = identidad_del_token_verificado(token)
    return SesionActual(
        usuario_id=usuario_id, empresa_id=empresa_id,
        permisos=resolver_permisos_inferencia(empresa_id, usuario_id),
    )


def requerir_admin_inferencia(
    sesion: SesionActual = Depends(obtener_sesion_actual),
) -> SesionActual:
    if (
        not sesion.empresa_id or not sesion.usuario_id
        or PERMISO_ADMINISTRAR_INFERENCIA not in sesion.permisos
    ):
        raise HTTPException(status_code=403, detail="No tienes permiso para administrar la inferencia.")
    return sesion
