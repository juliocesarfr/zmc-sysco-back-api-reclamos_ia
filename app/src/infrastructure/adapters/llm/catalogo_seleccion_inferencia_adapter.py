"""Validación de selección sin acoplar aplicación a settings ni a Ollama."""

from collections.abc import Callable, Mapping

from app.src.infrastructure.adapters.llm.ollama_provider_adapter import modelos_chat_instalados
from app.src.infrastructure.config.settings import settings
from app.src.infrastructure.system.hardware import hardware_apto_para_local


class CatalogoSeleccionInferenciaAdapter:
    def __init__(self, catalogo_externo: Callable[[], Mapping]):
        self._catalogo_externo = catalogo_externo

    def validar_seleccion(self, proveedor: str, modelo: str | None) -> None:
        if (
            not isinstance(modelo, str) or not modelo.strip()
            or modelo.strip().lower() == "auto"
            or any(ord(c) < 32 for c in modelo)
        ):
            raise ValueError("Selecciona un modelo concreto válido para el proveedor.")
        if proveedor == "local":
            apto, _ = hardware_apto_para_local(
                requiere_gpu=settings.ollama_requiere_gpu,
                min_ram_gb=settings.ollama_min_ram_gb,
            )
            if not apto:
                raise ValueError("El servidor no cumple los requisitos para inferencia local.")
            if modelo not in modelos_chat_instalados(settings.ollama_base_url):
                raise ValueError("El modelo local no está instalado o no es un modelo de chat.")
            return
        info = self._catalogo_externo().get(proveedor)
        if info is None:
            raise ValueError("Proveedor de inferencia desconocido.")
        # La cuenta de Cloudflare forma parte de la configuración administrada;
        # no se exige CLOUDFLARE_ACCOUNT_ID del combo Proxy para elegirlo.
        if proveedor != "cloudflare" and not info.base_url:
            raise ValueError("El proveedor no tiene su dirección de servicio configurada.")
        # No restringir a la lista estática: el descubrimiento puede ofrecer
        # modelos nuevos. Este chequeo no prueba la API key ni ejecuta inferencia.
