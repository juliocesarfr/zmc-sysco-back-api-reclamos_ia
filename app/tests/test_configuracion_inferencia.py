"""Reglas de dominio de la configuración central; sin BD ni proveedores reales."""

import unittest
from dataclasses import FrozenInstanceError, replace
from datetime import datetime, timezone

from app.src.core.model.configuracion_inferencia import ConfiguracionInferencia


class ConfiguracionInferenciaTests(unittest.TestCase):
    def configuracion(self, **cambios):
        datos = {
            "proveedor": "openrouter",
            "modelo": "openai/gpt-4o-mini",
            "api_key_cifrada": "credencial-cifrada-de-prueba",
            "version": 1,
            "actualizado_por": "usuario-123",
            "actualizado_en": datetime(2026, 11, 25, 15, 0, tzinfo=timezone.utc),
        }
        return ConfiguracionInferencia(**(datos | cambios))

    def test_externo_requiere_credencial_propia(self):
        config = self.configuracion()
        self.assertTrue(config.requiere_api_key)
        self.assertFalse(config.es_proxy)
        self.assertFalse(config.es_local)
        with self.assertRaises(ValueError):
            self.configuracion(api_key_cifrada=None)

    def test_proxy_delega_modelo_y_credencial(self):
        config = self.configuracion(proveedor="proxy", modelo=None, api_key_cifrada=None)
        self.assertTrue(config.es_proxy)
        self.assertFalse(config.requiere_api_key)
        for cambios in ({"modelo": "auto"}, {"api_key_cifrada": "cifrada"}):
            with self.subTest(cambios=cambios), self.assertRaises(ValueError):
                replace(config, **cambios)

    def test_local_requiere_modelo_sin_credencial(self):
        config = self.configuracion(proveedor="local", modelo="llama3.2:3b", api_key_cifrada=None)
        self.assertTrue(config.es_local)
        self.assertFalse(config.requiere_api_key)
        with self.assertRaises(ValueError):
            replace(config, api_key_cifrada="cifrada")

    def test_proveedores_concretos_no_aceptan_modelo_automatico_ni_vacio(self):
        for proveedor in ("openrouter", "local"):
            for modelo in (None, "", "   ", "auto", "AUTO"):
                with self.subTest(proveedor=proveedor, modelo=modelo), self.assertRaises(ValueError):
                    self.configuracion(
                        proveedor=proveedor, modelo=modelo,
                        api_key_cifrada=None if proveedor == "local" else "cifrada",
                    )

    def test_datos_obligatorios_y_tipos_invalidos(self):
        for cambios in (
            {"proveedor": " "}, {"proveedor": None},
            {"modelo": 123}, {"api_key_cifrada": " "}, {"api_key_cifrada": 123},
            {"version": 0}, {"version": -1}, {"version": True}, {"version": "1"},
            {"actualizado_por": " "}, {"actualizado_por": None},
            {"actualizado_en": datetime(2026, 11, 25)}, {"actualizado_en": None},
        ):
            with self.subTest(cambios=cambios), self.assertRaises(ValueError):
                self.configuracion(**cambios)

    def test_normaliza_proveedor_sin_alterar_el_identificador_del_modelo(self):
        config = self.configuracion(proveedor=" OpenRouter ", modelo=" Qwen/Modelo-A ", actualizado_por=" usuario-123 ")
        self.assertEqual(config.proveedor, "openrouter")
        self.assertEqual(config.modelo, "Qwen/Modelo-A")
        self.assertEqual(config.actualizado_por, "usuario-123")

    def test_el_catalogo_no_esta_fijado_en_el_dominio(self):
        config = self.configuracion(proveedor="proveedor-nuevo")
        self.assertTrue(config.requiere_api_key)

    def test_una_nueva_version_no_modifica_la_configuracion_en_curso(self):
        anterior = self.configuracion()
        with self.assertRaises(FrozenInstanceError):
            anterior.proveedor = "proxy"
        nueva = replace(anterior, proveedor="proxy", modelo=None, api_key_cifrada=None, version=2)
        self.assertEqual((anterior.proveedor, anterior.version), ("openrouter", 1))
        self.assertEqual((nueva.proveedor, nueva.version), ("proxy", 2))

    def test_la_credencial_no_aparece_en_repr(self):
        config = self.configuracion()
        self.assertNotIn(config.api_key_cifrada, repr(config))
        self.assertNotIn("api_key_cifrada", repr(config))


if __name__ == "__main__":
    unittest.main()
