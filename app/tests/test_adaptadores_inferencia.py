"""Integración de credenciales explícitas, catálogo e inicialización."""

import asyncio
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import httpx
import openai
from cryptography.fernet import Fernet
from fastapi import FastAPI
from pydantic import SecretStr

from app.src.infrastructure.adapters.llm.catalogo_seleccion_inferencia_adapter import CatalogoSeleccionInferenciaAdapter
from app.src.infrastructure.adapters.llm.openai_provider_adapter import OpenAiCompatProviderAdapter
from app.src.infrastructure.api_rest.deps import catalogo_externo
from app.src.infrastructure.config.settings import settings
from app.src.main import auth_error_handler, iniciar_configuracion_inferencia, lifespan


class AdaptadoresInferenciaTests(unittest.TestCase):
    def test_adaptador_utiliza_exclusivamente_la_credencial_inyectada(self):
        adaptador = OpenAiCompatProviderAdapter("https://example.test/v1", "clave-central", "openrouter")
        with patch("app.src.infrastructure.adapters.llm.openai_provider_adapter.ChatOpenAI") as cliente:
            adaptador._crear_cliente("modelo-central", 0.0)
        self.assertEqual(cliente.call_args.kwargs["api_key"].get_secret_value(), "clave-central")

    def test_credencial_vacia_no_permite_fallback_del_sdk_a_entorno(self):
        adaptador = OpenAiCompatProviderAdapter("https://example.test/v1", "", "openrouter")
        with patch.dict("os.environ", {"OPENAI_API_KEY": "no-usar"}):
            with self.assertRaises(RuntimeError):
                adaptador._crear_cliente("modelo", 0.0)

    def test_catalogo_acepta_modelo_dinamico_y_rechaza_proveedor_inexistente(self):
        catalogo = CatalogoSeleccionInferenciaAdapter(catalogo_externo)
        catalogo.validar_seleccion("openrouter", "modelo-nuevo-descubierto")
        for proveedor, modelo in (("desconocido", "modelo"), ("openrouter", "auto"), ("openrouter", "modelo\ninvalido")):
            with self.subTest(proveedor=proveedor, modelo=modelo), self.assertRaises(ValueError):
                catalogo.validar_seleccion(proveedor, modelo)

    def test_catalogo_local_exige_hardware_y_modelo_instalado(self):
        catalogo = CatalogoSeleccionInferenciaAdapter(catalogo_externo)
        ruta = "app.src.infrastructure.adapters.llm.catalogo_seleccion_inferencia_adapter"
        with patch(ruta + ".hardware_apto_para_local", return_value=(False, "sin GPU")):
            with self.assertRaises(ValueError):
                catalogo.validar_seleccion("local", "modelo")
        with patch(ruta + ".hardware_apto_para_local", return_value=(True, None)), \
                patch(ruta + ".modelos_chat_instalados", return_value=["modelo-instalado"]):
            catalogo.validar_seleccion("local", "modelo-instalado")
            with self.assertRaises(ValueError):
                catalogo.validar_seleccion("local", "otro")

    def test_inicializacion_recupera_seleccion_y_credencial_tras_reinicio(self):
        with tempfile.TemporaryDirectory() as temporal:
            ruta = str(Path(temporal) / "inferencia.db")
            with patch.object(settings, "yumi_inferencia_db_path", ruta), \
                    patch.object(settings, "yumi_inferencia_clave_cifrado", SecretStr(Fernet.generate_key().decode())):
                primera = FastAPI()
                repo = iniciar_configuracion_inferencia(primera)
                try:
                    primera.state.servicio_inferencia.publicar(
                        proveedor="openrouter", modelo="modelo", api_key="clave-central",
                        version_esperada=0, actualizado_por="admin",
                        permisos=frozenset({"administrar_inferencia"}),
                    )
                finally:
                    repo.cerrar_conexion()
                segunda = FastAPI()
                repo = iniciar_configuracion_inferencia(segunda)
                try:
                    efectiva = segunda.state.servicio_inferencia.obtener_para_inferencia()
                    self.assertEqual(efectiva.configuracion.version, 1)
                    self.assertEqual(efectiva.api_key, "clave-central")
                finally:
                    repo.cerrar_conexion()

    def test_fallo_de_arranque_cierra_la_base_de_inferencia(self):
        aplicacion = FastAPI()
        aplicacion.state.servicio_inferencia = object()
        async def arrancar():
            async with lifespan(aplicacion):
                self.fail("El arranque debía fallar.")
        with patch("app.src.main.iniciar_configuracion_inferencia") as iniciar, \
                patch("app.src.main.repositorio_skills", side_effect=RuntimeError("arranque fallido")):
            with self.assertRaisesRegex(RuntimeError, "arranque fallido"):
                asyncio.run(arrancar())
            iniciar.return_value.cerrar_conexion.assert_called_once()
        self.assertFalse(hasattr(aplicacion.state, "servicio_inferencia"))

    def test_errores_del_proveedor_no_filtran_secretos_a_otros_usuarios(self):
        secreto = "api-key-no-reflejar"
        respuesta = httpx.Response(
            401, json={"error": {"message": secreto}},
            request=httpx.Request("POST", "https://example.test", headers={"Authorization": secreto}),
        )
        error = openai.AuthenticationError(secreto, response=respuesta, body={"error": secreto})
        adaptador = OpenAiCompatProviderAdapter("https://example.test", secreto, "openrouter")
        with patch.object(adaptador, "_crear_cliente") as cliente:
            cliente.return_value.invoke.side_effect = error
            for operacion in (adaptador.generar_texto, adaptador.generar_json):
                with self.subTest(operacion=operacion.__name__), self.assertRaises(openai.AuthenticationError) as capturada:
                    operacion([], "modelo")
                self.assertNotIn(secreto, str(capturada.exception))
                self.assertNotIn(secreto, str(capturada.exception.body))
                self.assertNotIn("Authorization", capturada.exception.request.headers)
        with self.assertLogs("api.main", level="WARNING") as logs:
            resultado = asyncio.run(auth_error_handler(None, error))
        self.assertNotIn(secreto, resultado.body.decode())
        self.assertNotIn(secreto, " ".join(logs.output))

    def test_error_de_credencial_del_proveedor_no_devuelve_401_de_sesion(self):
        respuesta = httpx.Response(401, request=httpx.Request("POST", "https://example.test"))
        error = openai.AuthenticationError("Credencial rechazada", response=respuesta, body={})
        resultado = asyncio.run(auth_error_handler(None, error))
        self.assertEqual(resultado.status_code, 502)


if __name__ == "__main__":
    unittest.main()
