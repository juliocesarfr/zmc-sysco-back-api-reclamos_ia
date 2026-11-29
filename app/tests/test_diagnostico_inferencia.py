"""Detalle del proveedor en logs sin publicar credenciales ni respuestas crudas."""

import json
import unittest
from unittest.mock import patch

import httpx
import openai

from app.src.infrastructure.adapters.llm.diagnostico_errores import registrar_error_proveedor
from app.src.infrastructure.adapters.llm.openai_provider_adapter import OpenAiCompatProviderAdapter


class DiagnosticoInferenciaTests(unittest.TestCase):
    def error_http(self, detalle, status=401, headers=None):
        respuesta = httpx.Response(
            status, json={"error": detalle}, headers=headers,
            request=httpx.Request("POST", "https://example.test", headers={
                "Authorization": "Bearer cabecera-no-registrar",
                "X-Privado": "dato-peticion-no-registrar",
            }),
        )
        return openai.AuthenticationError("Rechazo original", response=respuesta, body=detalle)

    def registrar(self, error, api_key="clave-prueba"):
        with self.assertLogs("tools.llm.diagnostico", level="WARNING") as logs:
            registrar_error_proveedor(
                error, proveedor="openrouter", operacion="generar",
                modelo="openai/gpt-4o-mini", api_key=api_key,
            )
        return "\n".join(logs.output)

    def test_registra_codigo_mensaje_metadata_e_identificador_http(self):
        error = self.error_http({
            "code": 401, "message": "User not found.",
            "metadata": {"provider_name": "Proveedor upstream", "raw": '{"code":"upstream_auth"}'},
        }, headers={"x-request-id": "req-diagnostico"})
        texto = self.registrar(error)
        registro = json.loads(texto.split("[LLM_DIAGNOSTICO] ", 1)[1])
        self.assertEqual(registro["http_status"], 401)
        self.assertEqual(registro["request_id"], "req-diagnostico")
        self.assertEqual(registro["detalle"]["message"], "User not found.")
        self.assertEqual(registro["detalle"]["metadata"]["raw"]["code"], "upstream_auth")
        self.assertNotIn("cabecera-no-registrar", texto)
        self.assertNotIn("dato-peticion-no-registrar", texto)

    def test_redacta_credencial_conocida_campos_sensibles_y_raw_json(self):
        error = self.error_http({
            "code": 401, "message": "Invalid credential clave-prueba",
            "metadata": {
                "api_key": "otra-clave",
                "Authorization": "Bearer clave-oculta",
                "raw": json.dumps({
                    "message": "Rejected sk-or-v1-123456789",
                    "apiKey": "valor-opaco",
                    "request": {"prompt": "texto-del-reclamo-no-registrar"},
                }),
            },
        })
        texto = self.registrar(error)
        for secreto in ("clave-prueba", "otra-clave", "clave-oculta", "sk-or-v1-123456789",
                        "valor-opaco", "texto-del-reclamo-no-registrar"):
            self.assertNotIn(secreto, texto)
        self.assertIn("Invalid credential", texto)
        self.assertIn("[REDACTADO]", texto)

    def test_respuesta_no_json_se_registra_sin_bearer(self):
        respuesta = httpx.Response(
            502, text="Gateway rejected Authorization=Bearer clave-prueba",
            request=httpx.Request("POST", "https://example.test"),
        )
        error = httpx.HTTPStatusError("Bad gateway", request=respuesta.request, response=respuesta)
        texto = self.registrar(error)
        self.assertIn("502", texto)
        self.assertIn("Gateway rejected", texto)
        self.assertNotIn("clave-prueba", texto)

    def test_error_sin_respuesta_http_no_rompe_el_diagnostico(self):
        error = openai.APIConnectionError(
            message="TLS handshake failed", request=httpx.Request("POST", "https://example.test"),
        )
        texto = self.registrar(error)
        self.assertIn("TLS handshake failed", texto)
        self.assertIn('"http_status": null', texto)

    def test_limita_tamano_despues_de_redactar(self):
        texto = self.registrar(self.error_http({"message": "clave-prueba " + "x" * 20000}))
        self.assertLess(len(texto), 8200)
        self.assertIn("[TRUNCADO]", texto)
        self.assertNotIn("clave-prueba", texto)

    def test_detalle_solo_aparece_en_log_y_no_en_excepcion_publica(self):
        adaptador = OpenAiCompatProviderAdapter("https://example.test", "clave-prueba", "openrouter")
        error = self.error_http({"code": 401, "message": "Diagnóstico original del proveedor"})
        with patch.object(adaptador, "_crear_cliente") as cliente:
            cliente.return_value.invoke.side_effect = error
            with self.assertLogs("tools.llm.diagnostico", level="WARNING") as logs:
                with self.assertRaises(openai.AuthenticationError) as capturada:
                    adaptador.generar_texto([], "modelo")
        self.assertIn("Diagnóstico original del proveedor", " ".join(logs.output))
        self.assertNotIn("Diagnóstico original del proveedor", str(capturada.exception))
        self.assertNotIn("Diagnóstico original del proveedor", str(capturada.exception.body))

    def test_un_error_del_formato_del_diagnostico_no_sustituye_la_excepcion(self):
        error = self.error_http({"message": "diagnóstico"})
        with patch("app.src.infrastructure.adapters.llm.diagnostico_errores.json.dumps", side_effect=ValueError):
            texto = self.registrar(error)
        self.assertIn("No se pudo extraer", texto)


if __name__ == "__main__":
    unittest.main()
