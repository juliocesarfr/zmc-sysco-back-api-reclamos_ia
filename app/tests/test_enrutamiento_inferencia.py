"""La configuración central prevalece sobre la selección enviada por cada paso."""

import unittest
from datetime import datetime, timezone

from app.src.application.ports.provider_port import MensajeLLM
from app.src.application.services.llm.llm_router_service import LlmRouterService
from app.src.core.model.configuracion_inferencia import ConfiguracionInferencia


class CatalogoRouterPrueba:
    def modelos_para_proveedor(self, proveedor):
        return {"openrouter": ["modelo-or"], "groq": ["modelo-groq"]}[proveedor]

    def proveedores_para(self, modelo):
        return {"modelo-or": ["openrouter"], "modelo-groq": ["groq"]}.get(modelo, [])


class ProveedorRouterPrueba:
    def __init__(self, error=None):
        self.error = error
        self.llamadas = []

    def generar_texto(self, mensajes, modelo_id, temperatura=0.0, max_tokens=None):
        return self._responder("texto", mensajes, modelo_id, None, temperatura, max_tokens)

    def generar_json(self, mensajes, modelo_id, esquema=None, temperatura=0.0, max_tokens=None):
        return self._responder("json", mensajes, modelo_id, esquema, temperatura, max_tokens)

    def _responder(self, operacion, mensajes, modelo, esquema, temperatura, max_tokens):
        self.llamadas.append((operacion, modelo, esquema, temperatura, max_tokens))
        if self.error:
            raise self.error
        return "respuesta"


class EnrutamientoInferenciaTests(unittest.TestCase):
    def setUp(self):
        self.openrouter = ProveedorRouterPrueba()
        self.groq = ProveedorRouterPrueba()
        self.providers = {"openrouter": self.openrouter, "groq": self.groq}
        self.mensajes = [MensajeLLM("user", "Prueba")]

    def configuracion(self, proveedor="openrouter", modelo="modelo-central"):
        return ConfiguracionInferencia(
            proveedor=proveedor, modelo=None if proveedor == "proxy" else modelo,
            api_key_cifrada=None if proveedor in ("proxy", "local") else "cifrada",
            version=3, actualizado_por="admin",
            actualizado_en=datetime(2026, 11, 25, tzinfo=timezone.utc),
        )

    def router(self, configuracion):
        # El orden inicial intenta inducir otra selección: la central prevalece.
        return LlmRouterService(
            CatalogoRouterPrueba(), self.providers, ["groq", "openrouter"],
            configuracion=configuracion,
        )

    def test_modelo_central_prevalece_en_texto_y_json(self):
        router = self.router(self.configuracion())
        for modelo_cliente in ("modelo-groq", "auto", ""):
            with self.subTest(modelo_cliente=modelo_cliente):
                router.generar_texto(self.mensajes, modelo_cliente, 0.2, max_tokens=500)
                router.generar_json(self.mensajes, modelo_cliente, {"type": "object"}, 0.3, max_tokens=700)
        self.assertEqual(self.groq.llamadas, [])
        self.assertEqual({l[1] for l in self.openrouter.llamadas}, {"modelo-central"})
        self.assertEqual(self.openrouter.llamadas[0], ("texto", "modelo-central", None, 0.2, 500))
        self.assertEqual(self.openrouter.llamadas[1], ("json", "modelo-central", {"type": "object"}, 0.3, 700))
        self.assertEqual(router.ultimo_uso, ("openrouter", "modelo-central"))
        self.assertEqual(router.version_configuracion, 3)

    def test_proveedor_concreto_no_cae_al_combo_si_falla(self):
        self.openrouter.error = RuntimeError("Proveedor concreto no disponible")
        router = self.router(self.configuracion())
        for operacion in (router.generar_texto, router.generar_json):
            with self.subTest(operacion=operacion.__name__), self.assertRaises(RuntimeError):
                operacion(self.mensajes, "auto")
        self.assertEqual(self.groq.llamadas, [])
        self.assertIsNone(router.ultimo_uso)

    def test_proxy_ignora_modelo_del_cliente_y_conserva_orden_y_modelos_del_combo(self):
        self.groq.error = RuntimeError("Primer proveedor caído")
        router = self.router(self.configuracion("proxy"))
        for operacion in (router.generar_texto, router.generar_json):
            operacion(self.mensajes, "modelo-antiguo-de-la-sesion")
        self.assertEqual([l[1] for l in self.groq.llamadas], ["modelo-groq", "modelo-groq"])
        self.assertEqual([l[1] for l in self.openrouter.llamadas], ["modelo-or", "modelo-or"])
        self.assertEqual(router.ultimo_uso, ("openrouter", "modelo-or"))

    def test_cada_operacion_conserva_su_configuracion(self):
        anterior = self.router(self.configuracion())
        nueva = self.router(self.configuracion("groq", "modelo-nuevo"))
        anterior.generar_texto(self.mensajes, "auto")
        nueva.generar_texto(self.mensajes, "auto")
        anterior.generar_texto(self.mensajes, "auto")
        self.assertEqual([l[1] for l in self.openrouter.llamadas], ["modelo-central", "modelo-central"])
        self.assertEqual([l[1] for l in self.groq.llamadas], ["modelo-nuevo"])

    def test_local_usa_solo_su_modelo(self):
        local = ProveedorRouterPrueba()
        self.providers["local"] = local
        router = self.router(self.configuracion("local", "modelo-local"))
        router.generar_texto(self.mensajes, "modelo-or")
        self.assertEqual(local.llamadas[0][1], "modelo-local")
        self.assertEqual(self.openrouter.llamadas, [])
        self.assertEqual(self.groq.llamadas, [])

    def test_falla_al_construir_si_no_se_inyecto_el_proveedor_configurado(self):
        with self.assertRaises(ValueError):
            self.router(self.configuracion("otro-proveedor"))

    def test_sin_configuracion_se_mantiene_el_enrutamiento_anterior(self):
        router = LlmRouterService(CatalogoRouterPrueba(), self.providers, ["openrouter", "groq"])
        router.generar_texto(self.mensajes, "modelo-elegido")
        self.assertEqual(self.openrouter.llamadas[0][1], "modelo-elegido")
        self.assertIsNone(router.version_configuracion)
        router.generar_json(self.mensajes, "auto")
        self.assertEqual(self.openrouter.llamadas[1][1], "modelo-or")


if __name__ == "__main__":
    unittest.main()
