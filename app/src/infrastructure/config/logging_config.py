"""Filtro de consola para inspeccionar objetivos sin el ruido de otros pasos."""

import logging

from app.src.application.services.contexto.traza_objetivos import NOMBRE_LOGGER


class SoloObjetivos(logging.Filter):
    def filter(self, record: logging.LogRecord) -> bool:
        return (
            record.name == NOMBRE_LOGGER
            or record.name.startswith(NOMBRE_LOGGER + ".")
            or record.name == "paso.objetivos"
            or record.levelno >= logging.WARNING
        )


def configurar_logging(*, solo_objetivos: bool, detalle: bool) -> None:
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s | %(levelname)-5s | %(name)s | %(message)s",
        datefmt="%H:%M:%S",
    )
    logging.getLogger("httpx").setLevel(logging.WARNING)
    logging.getLogger(NOMBRE_LOGGER).setLevel(logging.INFO)
    if detalle:
        for nombre in (
            "paso.analisis_medio", "paso.fundamentacion", "paso.objetivos",
            "paso.conclusion", "paso.conciliacion", "paso.resolucion", "contexto",
            "tools.llm.openai_compat", "tools.llm.ollama",
        ):
            logging.getLogger(nombre).setLevel(logging.DEBUG)

    # El filtro va en los handlers: ponerlo solo en el logger raíz no filtra
    # los registros propagados por hijos. Uvicorn tiene handlers propios.
    loggers = [logging.getLogger(), *(
        item for item in logging.Logger.manager.loggerDict.values()
        if isinstance(item, logging.Logger)
    )]
    for handler in {handler for item in loggers for handler in item.handlers}:
        for filtro in tuple(handler.filters):
            if isinstance(filtro, SoloObjetivos):
                handler.removeFilter(filtro)
        if solo_objetivos:
            handler.addFilter(SoloObjetivos())
