"""Traza de objetivos: datos del caso y contexto, nunca headers ni credenciales."""

import json
import logging

NOMBRE_LOGGER = "objetivos.traza"
logger = logging.getLogger(NOMBRE_LOGGER)


def registrar_objetivos(etapa: str, codreclamo: str | None, **datos) -> None:
    logger.info(
        "[OBJETIVOS][%s] reclamo=%s\n%s",
        etapa, codreclamo or "sin_codigo",
        json.dumps(datos, ensure_ascii=False, indent=2, default=str),
    )
