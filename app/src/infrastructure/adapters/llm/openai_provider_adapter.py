import logging
from typing import Any

import httpx
import openai
from langchain_openai import ChatOpenAI
from langchain_core.messages import SystemMessage, HumanMessage, AIMessage, BaseMessage
from pydantic import SecretStr

from app.src.application.ports.provider_port import PuertoProveedorLLM, MensajeLLM
from app.src.application.services.llm import uso_tokens
from app.src.infrastructure.adapters.llm.diagnostico_errores import registrar_error_proveedor

logger = logging.getLogger("tools.llm.openai_compat")

MAX_TOKENS_RESPUESTA = 1500


def _log_respuesta_cruda(etiqueta: str, modelo_id: str, response: BaseMessage) -> None:
    """Deja rastro del texto crudo que devolvió el modelo, antes de que el
    paso lo parsee. Sin esto, cuando el parseo falla solo queda el error y no
    se sabe qué escribió realmente el modelo."""
    contenido = str(response.content)
    meta = response.response_metadata or {}
    uso_tokens.desde_respuesta(response)
    logger.debug(
        "[OpenAI Compat] Respuesta %s | modelo=%s | chars=%d | finish_reason=%s | uso=%s",
        etiqueta, modelo_id, len(contenido),
        meta.get("finish_reason", "?"), meta.get("token_usage", {}),
    )
    logger.debug("[OpenAI Compat] Contenido crudo %s:\n%s", etiqueta, contenido)


def _convertir_mensajes(mensajes: list[MensajeLLM]) -> list[BaseMessage]:
    lc_mensajes = []
    for m in mensajes:
        if m.rol == "system":
            lc_mensajes.append(SystemMessage(content=m.contenido))
        elif m.rol == "user":
            lc_mensajes.append(HumanMessage(content=m.contenido))
        elif m.rol == "assistant":
            lc_mensajes.append(AIMessage(content=m.contenido))
        else:
            # Fallback
            lc_mensajes.append(HumanMessage(content=m.contenido))
    return lc_mensajes


class OpenAiCompatProviderAdapter(PuertoProveedorLLM):
    """
    Adaptador para cualquier proveedor que sea compatible con la API de OpenAI.
    Esto incluye OpenAI, OpenRouter, y Gemini (usando su base_url de OpenAI compat).
    """
    def __init__(self, base_url: str, api_key: str, provider_id: str | None = None):
        self.base_url = base_url
        self.api_key = api_key
        self.provider_id = (provider_id or "").strip().lower()

    def _crear_cliente(self, modelo_id: str, temperatura: float,
                       max_tokens: int | None = None) -> ChatOpenAI:
        # La construcción del adaptador ya eligió la credencial: administrada
        # para un proveedor concreto, o la del combo cuando se seleccionó Proxy.
        # No consultar ContextVar ni headers; tampoco permitir el fallback del
        # SDK a OPENAI_API_KEY cuando la credencial inyectada esté vacía.
        api_key = self.api_key
        if not api_key:
            raise RuntimeError("El proveedor de inferencia no tiene una credencial configurada.")
        logger.debug(
            "[OpenAI Compat] _crear_cliente | base_url=%s | modelo=%s",
            self.base_url, modelo_id,
        )

        return ChatOpenAI(
            model=modelo_id,
            api_key=SecretStr(api_key),
            base_url=self.base_url,
            temperature=temperatura,
            max_retries=2,
            request_timeout=60,  # 60s en vez del default de 600s
            # Techo de seguridad: sin él, una generación descarrilada corre hasta
            # el límite del modelo (16k tokens ≈ 3 min y ~1 centavo por llamada).
            # Casi todas las salidas de los pasos caben en unos cientos de
            # tokens; el paso que necesita más (el dictamen, un factor por
            # criterio) pide su propio tope en su especificación de contexto.
            max_tokens=max_tokens or MAX_TOKENS_RESPUESTA,
        )

    def _invocar_seguro(self, mensajes: list[MensajeLLM], modelo_id: str,
                        temperatura: float, max_tokens: int | None) -> BaseMessage:
        """Sanear errores antes de que lleguen a logs, persistencia o streams."""
        try:
            llm = self._crear_cliente(modelo_id, temperatura, max_tokens)
            return llm.invoke(_convertir_mensajes(mensajes))
        except openai.APIStatusError as exc:
            registrar_error_proveedor(
                exc, proveedor=self.provider_id, operacion="generar",
                modelo=modelo_id, api_key=self.api_key,
            )
            mensaje = f"El proveedor rechazó la solicitud de inferencia (HTTP {exc.status_code})."
            clase = openai.APIStatusError
            if isinstance(exc, openai.AuthenticationError):
                mensaje = "La credencial del proveedor de inferencia fue rechazada."
                clase = openai.AuthenticationError
            elif isinstance(exc, openai.RateLimitError):
                mensaje = "El proveedor de inferencia alcanzó su límite de uso."
                clase = openai.RateLimitError
            body = {"error": {"message": mensaje}}
            respuesta = httpx.Response(
                exc.status_code, json=body,
                request=httpx.Request("POST", "https://proveedor.invalid/inferencia"),
            )
            raise clase(mensaje, response=respuesta, body=body) from None
        except openai.APIConnectionError as exc:
            registrar_error_proveedor(
                exc, proveedor=self.provider_id, operacion="conectar",
                modelo=modelo_id, api_key=self.api_key,
            )
            raise openai.APIConnectionError(
                message="No se pudo conectar con el proveedor de inferencia.",
                request=httpx.Request("POST", "https://proveedor.invalid/inferencia"),
            ) from None
        except Exception:
            raise RuntimeError("No se pudo completar la llamada al proveedor de inferencia.") from None

    def generar_texto(self, mensajes: list[MensajeLLM], modelo_id: str, temperatura: float = 0.0,
                      max_tokens: int | None = None) -> str:
        logger.debug(f"[OpenAI Compat] Generando texto con modelo: {modelo_id}")
        response = self._invocar_seguro(mensajes, modelo_id, temperatura, max_tokens)
        _log_respuesta_cruda("texto", modelo_id, response)

        # response es un AIMessage
        return str(response.content)

    def generar_json(self, mensajes: list[MensajeLLM], modelo_id: str, esquema: dict[str, Any] | None = None,
                     temperatura: float = 0.0, max_tokens: int | None = None) -> str:
        # NO se usa response_format={"type": "json_object"}: ese modo obliga a que
        # la respuesta sea un objeto JSON de nivel superior, pero los prompts de
        # los pasos piden una LISTA (`[{...}, {...}]`). Ese conflicto hacía que
        # el modelo generase sin parar hasta agotar max_tokens, devolviendo un
        # JSON truncado ("Could not parse response content as the length limit
        # was reached"). El _parse() de cada paso ya extrae el JSON por regex y
        # tolera texto alrededor, así que basta con pedirlo en el prompt.
        logger.debug(f"[OpenAI Compat] Generando JSON con modelo: {modelo_id}")
        response = self._invocar_seguro(mensajes, modelo_id, temperatura, max_tokens)
        _log_respuesta_cruda("json", modelo_id, response)

        return str(response.content)
