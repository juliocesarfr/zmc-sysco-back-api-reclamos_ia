import logging
import threading
from typing import Any
from app.src.application.ports.model_port import PuertoCatalogoModelos
from app.src.application.ports.provider_port import PuertoProveedorLLM, MensajeLLM
from app.src.application.services.llm import uso_tokens
from app.src.core.model.configuracion_inferencia import ConfiguracionInferencia
from app.src.core.model.proxy_combo import ComboProxy

logger = logging.getLogger("services.llm_router")

# Sentinela: "sin preferencia de modelo, usa lo mejor disponible". Es lo que
# usan los pasos por defecto cuando el frontend no especifica `modelo`.
#
# Con un id FIJO (p.ej. "openai/gpt-4o-mini") el fallback entre proveedores no
# cruza proveedores distintos: ese id solo lo declara OpenRouter en el
# catálogo, así que si OpenRouter falla, el router lanza error de inmediato en
# vez de probar Groq/Cloudflare/etc, aunque estén configurados en el combo
# (cada proveedor usa su propio nombre de modelo: "llama-3.3-70b-versatile" en
# Groq no es "openai/gpt-4o-mini"). Con MODELO_AUTO, el router recorre
# orden_proveedores probando en cada uno SU modelo preferido — así el proxy sí
# cruza proveedores con nomenclaturas distintas.
MODELO_AUTO = "auto"
MODELO_EXTERNO_DEFAULT = MODELO_AUTO


class LlmRouterService:
    """
    Orquestador principal (OmniRouter interno) para interactuar con los LLMs.
    Desacopla a los pasos del workflow de los proveedores específicos.
    """
    def __init__(
        self,
        catalogo: PuertoCatalogoModelos,
        providers: dict[str, PuertoProveedorLLM],
        orden_proveedores: list[str] | None = None,
        *,
        configuracion: ConfiguracionInferencia | None = None,
        combo_proxy: ComboProxy | None = None,
    ):
        """
        :param catalogo: Puerto para consultar modelos disponibles.
        :param providers: Diccionario de adaptadores de proveedores inyectados
                          (ej. {"openai": OpenAiAdapter, "openrouter": ...})
        :param orden_proveedores: Proveedores candidatos, en orden de intento.
            Lo fija el composition root según el modo que eligió el usuario
            (externo con proxy, o local sin proxy). El router NO decide el modo:
            solo respeta la lista que recibe. Si es None, se usan todos los
            proveedores inyectados (comportamiento histórico).
        :param configuracion: Selección central fija para toda esta operación.
            Si existe, prevalece sobre el modelo que envíe un paso o navegador.
            Un proveedor concreto se ejecuta sin fallback. Proxy conserva el
            combo recibido y su selección automática de modelos.
            None mantiene la compatibilidad hasta conectar infraestructura.
        :param combo_proxy: Copia del combo activo con pares proveedor/modelo
            en orden global. Prevalece sobre modelos recibidos del navegador;
            un mismo proveedor puede aparecer con varios modelos distintos.
            None conserva la construcción anterior hasta integrar los combos.
        """
        self.catalogo = catalogo
        self.providers = dict(providers)
        self.orden_proveedores = list(orden_proveedores) if orden_proveedores else list(providers.keys())
        self._configuracion = configuracion
        if combo_proxy is not None:
            if configuracion is not None and not configuracion.es_proxy:
                raise ValueError("Un combo solo puede utilizarse en modo Proxy.")
            combo_proxy.exigir_activable()
        self._combo_proxy = combo_proxy
        if configuracion is not None and not configuracion.es_proxy:
            if configuracion.proveedor not in providers:
                raise ValueError("No se inyectó el proveedor de la configuración central.")
            self.orden_proveedores = [configuracion.proveedor]
        # Quién respondió la última llamada hecha desde este hilo.
        self._local = threading.local()

    @property
    def version_configuracion(self) -> int | None:
        """Versión central de esta operación, disponible para trazabilidad."""
        return self._configuracion.version if self._configuracion is not None else None

    @property
    def combo_proxy_id(self) -> str | None:
        return self._combo_proxy.id if self._combo_proxy is not None else None

    @property
    def revision_combo_proxy(self) -> int | None:
        return self._combo_proxy.revision if self._combo_proxy is not None else None

    @property
    def ultimo_uso(self) -> tuple[str, str] | None:
        """(proveedor, modelo) que respondió la última llamada de este hilo, o
        None si falló. Con "auto" o con respaldo entre proveedores, el modelo
        pedido no dice quién respondió; el registro de llamadas lo lee de aquí."""
        return getattr(self._local, "ultimo_uso", None)

    def _invocar(self, provider: PuertoProveedorLLM, pid: str, operacion: str,
                 mensajes: list[MensajeLLM], modelo_id: str,
                 esquema: dict[str, Any] | None, temperatura: float,
                 max_tokens: int | None) -> str:
        # max_tokens solo se pasa cuando la llamada lo define, para no exigirlo
        # a proveedores que no lo declaren.
        extras = {"max_tokens": max_tokens} if max_tokens else {}
        if operacion == "texto":
            respuesta = provider.generar_texto(mensajes, modelo_id, temperatura, **extras)
        else:
            respuesta = provider.generar_json(mensajes, modelo_id, esquema, temperatura, **extras)
        self._local.ultimo_uso = (pid, modelo_id)
        return respuesta

    def _ejecutar_con_fallback(
        self,
        modelo_id: str,
        operacion: str,
        mensajes: list[MensajeLLM],
        esquema: dict[str, Any] | None = None,
        temperatura: float = 0.0,
        max_tokens: int | None = None,
    ) -> str:
        self._local.ultimo_uso = None
        uso_tokens.limpiar()
        if self._combo_proxy is not None:
            return self._ejecutar_combo(
                operacion, mensajes, esquema, temperatura, max_tokens,
            )
        if self._configuracion is not None:
            if self._configuracion.es_proxy:
                # Un modelo antiguo enviado por el navegador no fija el combo.
                modelo_id = MODELO_AUTO
            else:
                configuracion = self._configuracion
                # El dominio exige un modelo explícito para todo proveedor concreto.
                assert configuracion.modelo is not None
                return self._invocar(
                    self.providers[configuracion.proveedor],
                    configuracion.proveedor, operacion, mensajes,
                    configuracion.modelo, esquema, temperatura, max_tokens,
                )
        if modelo_id == MODELO_AUTO:
            return self._ejecutar_auto(operacion, mensajes, esquema, temperatura, max_tokens)

        # `orden_proveedores` acota el modo (externo / local). El catálogo acota
        # quién declara este modelo estáticamente.
        soportan = self.catalogo.proveedores_para(modelo_id)
        provider_ids = []
        
        if self.orden_proveedores:
            # Siempre intentar el primer proveedor de la lista, ya que suele ser 
            # la elección explícita del usuario y podría tener el modelo por descubrimiento dinámico.
            provider_ids.append(self.orden_proveedores[0])
            
        if soportan:
            for p in self.orden_proveedores:
                if p in soportan and p not in provider_ids:
                    provider_ids.append(p)
        else:
            # Modelo no declarado en el catálogo (p.ej. uno de Ollama recién
            # descargado, o uno dinámico puro). Se intentan los proveedores del modo.
            logger.warning(
                "[LlmRouter] Modelo '%s' no está en el catálogo; se intentará con %s",
                modelo_id, self.orden_proveedores,
            )
            for p in self.orden_proveedores:
                if p not in provider_ids:
                    provider_ids.append(p)

        if not provider_ids:
            raise RuntimeError(f"No hay proveedores configurados para el modelo {modelo_id}")

        last_error = None
        for pid in provider_ids:
            if pid not in self.providers:
                logger.warning(f"[LlmRouter] El catálogo sugiere el proveedor '{pid}' pero no está inyectado/configurado.")
                continue

            provider = self.providers[pid]
            try:
                return self._invocar(provider, pid, operacion, mensajes, modelo_id,
                                     esquema, temperatura, max_tokens)
            except Exception as e:
                logger.error(f"[LlmRouter] Error con proveedor '{pid}' para modelo '{modelo_id}': {e}")
                last_error = e
                # Continua con el siguiente proveedor en la lista (Fallback)

        if last_error:
            # Relanzamos la excepción original para que los exception_handlers de FastAPI 
            # (ej. 402 Payment Required, 401 Auth) la procesen correctamente en vez de ser un 500
            raise last_error
            
        raise RuntimeError(f"Todos los proveedores fallaron para el modelo {modelo_id}.")

    def _ejecutar_combo(
        self,
        operacion: str,
        mensajes: list[MensajeLLM],
        esquema: dict[str, Any] | None,
        temperatura: float,
        max_tokens: int | None = None,
    ) -> str:
        """Intenta todas las tarjetas en su orden, sin agrupar por proveedor."""
        combo = self._combo_proxy
        if combo is None:
            raise RuntimeError("No se recibió un combo para ejecutar el Proxy.")
        ultimo_error: Exception | None = None
        for item in combo.items:
            provider = self.providers.get(item.proveedor_id)
            if provider is None:
                logger.warning(
                    "[LlmRouter] Combo %s omite %s: no tiene una conexión utilizable.",
                    combo.id, item.proveedor_id,
                )
                continue
            try:
                return self._invocar(
                    provider, item.proveedor_id, operacion, mensajes,
                    item.modelo_id, esquema, temperatura, max_tokens,
                )
            except Exception as exc:
                # El adaptador registra su diagnóstico seguro. No añadir aquí
                # cuerpos de terceros ni representaciones de credenciales.
                logger.warning(
                    "[LlmRouter] Falló la tarjeta %d del combo %s (%s / %s).",
                    item.posicion, combo.id, item.proveedor_id, item.modelo_id,
                )
                ultimo_error = exc
        if ultimo_error is not None:
            # Conservar el tipo para que infraestructura traduzca el error
            # del proveedor, en lugar de interpolar su contenido en otro error.
            raise ultimo_error
        raise RuntimeError("El combo activo no tiene conexiones utilizables.")

    def _ejecutar_auto(
        self,
        operacion: str,
        mensajes: list[MensajeLLM],
        esquema: dict[str, Any] | None,
        temperatura: float,
        max_tokens: int | None = None,
    ) -> str:
        """Recorre orden_proveedores probando, en CADA proveedor, su propio
        modelo preferido (el primero de su lista configurada) — no un id fijo.
        Es lo que permite que el proxy cruce proveedores aunque cada uno llame
        distinto al mismo tipo de modelo."""
        last_error: Exception | None = None
        intentos = 0
        for pid in self.orden_proveedores:
            if pid not in self.providers:
                continue
            modelos = self.catalogo.modelos_para_proveedor(pid)
            if not modelos:
                logger.warning(
                    "[LlmRouter] (auto) Proveedor '%s' sin modelos configurados; se omite.", pid,
                )
                continue

            modelo_id = modelos[0]
            intentos += 1
            provider = self.providers[pid]
            try:
                return self._invocar(provider, pid, operacion, mensajes, modelo_id,
                                     esquema, temperatura, max_tokens)
            except Exception as e:
                logger.error(
                    "[LlmRouter] (auto) Error con proveedor '%s' modelo '%s': %s", pid, modelo_id, e,
                )
                last_error = e

        if intentos == 0:
            raise RuntimeError(
                f"Ningún proveedor de {self.orden_proveedores} tiene modelos configurados."
            )
        raise RuntimeError(
            f"Todos los proveedores del combo {self.orden_proveedores} fallaron en modo auto. "
            f"Último error: {last_error}"
        )

    def generar_texto(self, mensajes: list[MensajeLLM], modelo_id: str, temperatura: float = 0.0,
                      max_tokens: int | None = None) -> str:
        """Genera texto delegando al mejor proveedor disponible."""
        return self._ejecutar_con_fallback(modelo_id, "texto", mensajes, temperatura=temperatura,
                                           max_tokens=max_tokens)

    def generar_json(self, mensajes: list[MensajeLLM], modelo_id: str, esquema: dict[str, Any] | None = None,
                     temperatura: float = 0.0, max_tokens: int | None = None) -> str:
        """Genera JSON delegando al mejor proveedor disponible."""
        return self._ejecutar_con_fallback(modelo_id, "json", mensajes, esquema=esquema,
                                           temperatura=temperatura, max_tokens=max_tokens)
