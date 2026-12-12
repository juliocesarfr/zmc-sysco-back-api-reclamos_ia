"""Consulta de encabezados e informes históricos desde el repositorio de casos."""

from app.src.application.ports.caso_repository_port import PuertoRepositorioCasos
from app.src.core.model.caso import PaginaCasosFinalizados
from app.src.core.model.informe_atencion import InformeAtencion


class ConsultaCasosService:
    def __init__(self, repositorio: PuertoRepositorioCasos):
        self.repositorio = repositorio

    def listar_finalizados(
        self, *, eps_codigo: str, usuario: str | None = None, codigo: str | None = None,
        offset: int = 0, limite: int = 50,
    ) -> PaginaCasosFinalizados:
        if offset < 0:
            raise ValueError("El offset no puede ser negativo.")
        if not 1 <= limite <= 100:
            raise ValueError("El límite debe estar entre 1 y 100.")
        usuario = (usuario or "").strip() or None
        codigo = (codigo or "").strip() or None
        if any(len(valor) > 100 for valor in (usuario, codigo) if valor):
            raise ValueError("Los filtros no pueden superar 100 caracteres.")
        return self.repositorio.listar_finalizados(
            eps_codigo=eps_codigo, usuario=usuario, codigo=codigo, offset=offset, limite=limite,
        )

    def recuperar_finalizado(self, caso_id: int, codreclamo: str, eps_codigo: str) -> InformeAtencion | None:
        """Recupera el informe histórico exacto sin modificar su estado."""
        return self.repositorio.recuperar_finalizado(caso_id, codreclamo, eps_codigo)
