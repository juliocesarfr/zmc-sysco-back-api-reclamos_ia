"""Contexto de auditoría de la petición; no contiene claves ni decide el enrutamiento."""

from contextvars import ContextVar

from app.src.core.model.configuracion_inferencia import ConfiguracionInferencia


llm_ctx: ContextVar[ConfiguracionInferencia | None] = ContextVar("llm_ctx", default=None)


def set_llm_ctx(configuracion: ConfiguracionInferencia | None) -> None:
    llm_ctx.set(configuracion)


def get_llm_ctx() -> ConfiguracionInferencia | None:
    return llm_ctx.get()
