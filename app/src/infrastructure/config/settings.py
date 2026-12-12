from pydantic import SecretStr, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    # --- Proveedores de LLM externo (compatibles con la API de OpenAI) ---
    # Estas API keys pertenecen al combo Proxy. Un proveedor concreto utiliza
    # exclusivamente la clave publicada en la configuración central.
    # Los *_models siguen proporcionando el catálogo estático del combo.

    # Los cinco proveedores del combo externo. Todos exponen una API compatible
    # con OpenAI, así que los atiende el mismo OpenAiCompatProviderAdapter: lo
    # único que cambia es base_url + api_key. El ORDEN del proxy no se define
    # aquí sino en deps.PROVEEDORES_EXTERNOS.

    # OpenRouter — agregador; da acceso a modelos :free y a gpt-4o-mini barato.
    openrouter_api_key: str = ""
    openrouter_base_url: str = "https://openrouter.ai/api/v1"
    openrouter_models: str = "openai/gpt-4o-mini,openai/gpt-oss-20b:free"

    # Groq — ~15M tok/mes, latencia muy baja.
    groq_api_key: str = ""
    groq_base_url: str = "https://api.groq.com/openai/v1"
    groq_models: str = "llama-3.3-70b-versatile,openai/gpt-oss-20b"

    # Cloudflare Workers AI — la URL lleva el account id, por eso se arma en
    # deps a partir de cloudflare_account_id. Gratis ~10K Neurons/día, que son
    # del orden de 150 respuestas LLM diarias: sirve de red de seguridad, no
    # como proveedor principal.
    cloudflare_api_key: str = ""
    cloudflare_account_id: str = ""
    cloudflare_models: str = "@cf/meta/llama-3.3-70b-instruct-fp8-fast,@cf/meta/llama-3.1-8b-instruct-fp8"

    # Mistral — free "Experiment"
    mistral_api_key: str = ""
    mistral_base_url: str = "https://api.mistral.ai/v1"
    mistral_models: str = "mistral-small-latest,mistral-large-latest"

    # Gemini — ~1,500 req/día en Flash
    gemini_api_key: str = ""
    gemini_base_url: str = "https://generativelanguage.googleapis.com/v1beta/openai/"
    gemini_models: str = "gemini-2.0-flash,gemini-1.5-flash"
    

    # OpenCode Zen — modelos free sin tope publicado (limitado por rate).
    opencode_api_key: str = ""
    opencode_base_url: str = "https://opencode.ai/zen/v1"
    opencode_models: str = "deepseek-v4-flash-free,nemotron-3-ultra-free"

    # GitHub Models — Azure AI gratuito para cuentas GitHub
    githubmodels_api_key: str = ""
    githubmodels_base_url: str = "https://models.inference.ai.azure.com"
    githubmodels_models: str = "Llama-3.3-70B-Instruct,Mistral-small,Phi-3-mini-4k-instruct"

    # Plugsky — proveedor asiático con alta cuota gratuita y modelos openai-compat
    plugsky_api_key: str = ""
    plugsky_base_url: str = "https://api.plugsky.com/v1"
    plugsky_models: str = "gpt-4o-mini,claude-3-haiku-20240307"

    



#Provedores sin capa gratuita pero con bajo precio

    # DeepSeek — muy barato oficial ($0.14 / 1M tokens)
    deepseek_api_key: str = ""
    deepseek_base_url: str = "https://api.deepseek.com/v1"
    deepseek_models: str = "deepseek-chat,deepseek-reasoner"

    # SiliconFlow — alternativa extremadamente barata/gratuita en China
    siliconflow_api_key: str = ""
    siliconflow_base_url: str = "https://api.siliconflow.cn/v1"
    siliconflow_models: str = "Qwen/Qwen2.5-7B-Instruct,deepseek-ai/DeepSeek-V3"

    # Cerebras — ~30M tok/mes. Su ToS concede uso "personal or business",
    # el más claro de los cinco para un despliegue corporativo.
    cerebras_api_key: str = ""
    cerebras_base_url: str = "https://api.cerebras.ai/v1"
    cerebras_models: str = "zai-glm-4.7,gpt-oss-120b"



#Infraestructura de inferencia LOCAL (Ollama) — 
    # --- Requisitos de hardware para habilitar inferencia LOCAL (chat) ---
    # No aplica a los embeddings
    ollama_base_url: str = "http://ollama:11434"
    ollama_requiere_gpu: bool = True
    ollama_min_ram_gb: float = 8.0
    # Multilingüe (español), 1024 dims. Archivo ~640 MB, pero CARGADO ocupa
    # ~1.2 GB (medido con `ollama ps`): el contenedor de Ollama necesita
    # mem_limit >= 1.5g. Cambiarlo obliga a REINDEXAR
    # (python -m app.src.application.services.rag.chunk_and_index).
    ollama_embedding_model: str = "qwen3-embedding:0.6b"
    # Cuánto mantiene Ollama el modelo de embeddings cargado tras su último uso.
    # Su valor por defecto (5 min) lo descargaba entre casos y la primera
    # búsqueda de cada fundamentación pagaba la recarga (~6 s medidos). "-1" lo
    # deja cargado siempre: la memoria ya está reservada para él (mem_limit del
    # contenedor de Ollama, que solo carga este modelo). Ej.: "-1", "30m", "0".
    ollama_embedding_keep_alive: str = "-1"


    # --- Configuración de tiempo de espera y reintentos ---
    timeout_seconds: int = 60
    max_retries: int = 2


    # --- Configuración de la API de EMAPA ---
    emapa_api_base_url: str = "https://comercial.emapasanmartin.com:8889/sysco-comercial/backend"
    emapa_access_token: str = ""
    # Exige sesión de EMAPA válida (JWT vigente y aceptado por SYSCO) en los
    # endpoints con datos de reclamos. Solo desactivar en desarrollo/pruebas.
    emapa_verificar_sesion: bool = True

    # Registro de EPS (YAML o JSON). Vacío = una sola EPS armada con
    # EMAPA_API_BASE_URL.
    yumi_eps_config: str = ""
    # Orígenes CORS extra separados por coma (desarrollo, pruebas). Los de las
    # EPS salen del registro.
    cors_origins: str = ""
    cors_permitir_localhost: bool = True


    # --- Configuración de la API de Qdrant ---
    qdrant_url: str = "http://127.0.0.1:6333"
    qdrant_collection_name: str = "sunass_reglamento"


    # --- Memoria del caso persistente (SQLite) ---
    # Ruta del archivo de base de datos. Vacío = <repo>/volumes/yumi_db/yumi.db
    # (en Docker, /code/volumes/yumi_db/yumi.db, montado desde el host).
    # "desactivado" = sin persistencia (solo memoria, como antes).
    yumi_db_path: str = ""

    # --- Selección central de inferencia ---
    # Vacío = <repo>/volumes/yumi_db/inferencia.db. No se inicializa con una
    # selección implícita: la primera publicación administrativa usa versión 0.
    yumi_inferencia_db_path: str = ""
    # Clave Fernet estable, externa a SQLite. Nunca generar otra al reiniciar.
    # Puede quedar vacía si solo se utiliza Proxy o Local.
    yumi_inferencia_clave_cifrado: SecretStr = SecretStr("")
    # Lista de cuentas exactas empresa:codusu, separadas por comas.
    # Vacío no concede permisos. Solo se configura en el servidor.
    yumi_inferencia_administradores: str = ""

    @field_validator("yumi_inferencia_administradores")
    @classmethod
    def validar_administradores_inferencia(cls, valor: str) -> str:
        if not valor.strip():
            return ""
        entradas = []
        for entrada in valor.split(","):
            partes = [parte.strip() for parte in entrada.split(":")]
            if len(partes) != 2 or not all(partes):
                raise ValueError("Usa empresa:usuario en YUMI_INFERENCIA_ADMINISTRADORES.")
            entrada = ":".join(partes)
            if entrada not in entradas:
                entradas.append(entrada)
        return ",".join(entradas)

    # --- Skills editables en producción ---
    # Carpeta de reemplazos: un .md aquí con la misma ruta relativa que una
    # skill del repositorio (p.ej. base/reglas_generales.md) la reemplaza sin
    # redesplegar. Vacío = <repo>/volumes/skills (en Docker, /code/volumes/skills).
    # "desactivado" = solo las skills del repositorio.
    yumi_skills_path: str = ""

    # --- Método del veredicto ---
    # "dictamen": evalúa los criterios de las skills contra los hechos del caso.
    # "objetivos": método anterior (clasifica los objetivos determinantes).
    yumi_veredicto: str = "dictamen"

    # --- Base normativa (fuente de verdad del texto de los reglamentos) ---
    # Vacío = <repo>/volumes/yumi_db/normativa.db (en Docker,
    # /code/volumes/yumi_db/normativa.db). Si está vacía, se carga sola desde
    # los PDFs de app/src/storage/files al primer uso.
    yumi_normativa_db_path: str = ""
    # Cómo encuentra la fundamentación los artículos:
    # "indice": el LLM elige desde el índice de títulos + búsqueda léxica (BM25)
    #           sobre la base normativa. No usa Ollama ni Qdrant.
    # "vectorial": búsqueda en Qdrant con embeddings (método anterior).
    yumi_busqueda_normativa: str = "indice"

    # --- Logs ---
    # En consola se muestra la traza completa de objetivos. Se silencian los
    # INFO/DEBUG de otros pasos y accesos HTTP; WARNING/ERROR se conservan.
    yumi_log_solo_objetivos: bool = True
    # Con solo_objetivos=false, true añade el detalle de TODOS los pasos.
    # La traza completa de objetivos no necesita activar este flag.
    yumi_log_detalle: bool = False



settings = Settings()
