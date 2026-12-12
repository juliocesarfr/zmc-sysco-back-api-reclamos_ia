"""Herramienta de despliegue: publica el Proxy inicial con las claves del entorno."""

import contextlib
import io
import logging
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from cryptography.fernet import Fernet
from fastapi import FastAPI
from pydantic import SecretStr

from app.src.application.services.llm.configuracion_inferencia_service import ConfiguracionInferenciaNoDefinida
from app.src.core.model.validacion_credencial import (
    AlcanceValidacionCredencial, EstadoValidacionCredencial, ResultadoValidacionCredencial,
)
from app.src.herramientas import configurar_inferencia_inicial as herramienta
from app.src.infrastructure.adapters.llm.validacion_credenciales.registro import RegistroValidacionCredenciales
from app.src.infrastructure.config.settings import settings
from app.src.main import iniciar_configuracion_inferencia

CLAVES_FALSAS = {
    "openrouter_api_key": "clave-falsa-openrouter-123",
    "groq_api_key": "clave-falsa-groq-456",
    "cloudflare_api_key": "clave-falsa-cloudflare-789",
}
CUENTA_FALSA = "a" * 32
TODAS_LAS_CLAVES = [f"{pid}_api_key" for pid in herramienta.PROVEEDORES_EXTERNOS]


class ConfigurarInferenciaInicialTests(unittest.TestCase):
    def setUp(self):
        self.temporal = tempfile.TemporaryDirectory()
        self.ruta = str(Path(self.temporal.name) / "inferencia.db")
        self.parches = [
            patch.object(settings, "yumi_inferencia_db_path", self.ruta),
            patch.object(settings, "yumi_inferencia_clave_cifrado", SecretStr(Fernet.generate_key().decode())),
            patch.object(settings, "cloudflare_account_id", CUENTA_FALSA),
        ]
        for atributo in TODAS_LAS_CLAVES:
            self.parches.append(patch.object(settings, atributo, CLAVES_FALSAS.get(atributo, "")))
        for parche in self.parches:
            parche.start()
            self.addCleanup(parche.stop)
        self.addCleanup(self.temporal.cleanup)

    def ejecutar(self, *argumentos):
        salida = io.StringIO()
        with contextlib.redirect_stdout(salida), contextlib.redirect_stderr(salida), \
                self.assertLogs(level=logging.DEBUG) as registro:
            logging.getLogger().debug("inicio")
            codigo = herramienta.main(["--sin-validar-remoto", *argumentos])
        return codigo, salida.getvalue() + "\n".join(registro.output)

    def consultar(self):
        aplicacion = FastAPI()
        base = iniciar_configuracion_inferencia(aplicacion)
        try:
            return aplicacion.state.servicio_inferencia.consultar(), aplicacion.state.servicio_inferencia.obtener_para_inferencia()
        finally:
            base.cerrar_conexion()

    def test_base_vacia_publica_proxy_con_los_proveedores_con_key_en_orden(self):
        codigo, texto = self.ejecutar()
        self.assertEqual(codigo, 0)
        publica, efectiva = self.consultar()
        self.assertEqual(publica.proveedor, "proxy")
        self.assertEqual(publica.actualizado_por, "sistema:despliegue")
        orden = list(dict.fromkeys(item.proveedor_id for item in efectiva.proxy.combo.items))
        self.assertEqual(orden, ["openrouter", "groq", "cloudflare"])
        externos = herramienta.catalogo_externo()
        esperados = [(p, m) for p in orden for m in dict.fromkeys(externos[p].modelos)]
        self.assertEqual([(i.proveedor_id, i.modelo_id) for i in efectiva.proxy.combo.items], esperados)
        self.assertEqual(efectiva.proxy.proveedores["groq"].api_key, CLAVES_FALSAS["groq_api_key"])
        self.assertEqual(efectiva.proxy.proveedores["cloudflare"].configuracion.parametros_proveedor["account_id"], CUENTA_FALSA)
        self.assertIn("mistral: tiene key: no; omitido: sin API key en el entorno", texto)

    def test_obtener_para_inferencia_falla_antes_y_funciona_despues(self):
        aplicacion = FastAPI()
        base = iniciar_configuracion_inferencia(aplicacion)
        try:
            with self.assertRaises(ConfiguracionInferenciaNoDefinida):
                aplicacion.state.servicio_inferencia.obtener_para_inferencia()
        finally:
            base.cerrar_conexion()
        self.ejecutar()
        self.assertTrue(self.consultar()[1].configuracion.es_proxy)

    def test_segunda_ejecucion_no_cambia_nada(self):
        self.ejecutar()
        antes = self.consultar()[0]
        codigo, texto = self.ejecutar()
        self.assertEqual(codigo, 0)
        self.assertIn("ya_configurada", texto)
        self.assertEqual(self.consultar()[0], antes)

    def test_forzar_publica_una_version_nueva_con_otro_combo(self):
        self.ejecutar()
        antes = self.consultar()[0]
        codigo, _ = self.ejecutar("--forzar")
        self.assertEqual(codigo, 0)
        despues = self.consultar()[0]
        self.assertEqual(despues.version, antes.version + 1)
        self.assertNotEqual(despues.combo_activo_id, antes.combo_activo_id)

    def test_sin_clave_fernet_termina_con_mensaje_claro(self):
        with patch.object(settings, "yumi_inferencia_clave_cifrado", SecretStr("")):
            codigo, texto = self.ejecutar()
        self.assertEqual(codigo, 1)
        self.assertIn("YUMI_INFERENCIA_CLAVE_CIFRADO", texto)

    def test_sin_ninguna_key_no_publica(self):
        for atributo in TODAS_LAS_CLAVES:
            patch.object(settings, atributo, "").start()
        self.addCleanup(patch.stopall)
        codigo, texto = self.ejecutar()
        self.assertEqual(codigo, 1)
        self.assertIn("Ningún proveedor externo tiene API key", texto)

    def test_validar_no_publica_ni_crea_la_base(self):
        codigo, texto = self.ejecutar("--validar")
        self.assertEqual(codigo, 0)
        self.assertIn("openrouter/", texto)
        self.assertFalse(Path(self.ruta).exists())

    def test_cloudflare_sin_cuenta_se_omite_con_motivo(self):
        with patch.object(settings, "cloudflare_account_id", ""):
            codigo, texto = self.ejecutar()
        self.assertEqual(codigo, 0)
        self.assertIn("cloudflare: tiene key: sí; omitido: falta CLOUDFLARE_ACCOUNT_ID", texto)
        self.assertEqual(list(dict.fromkeys(item.proveedor_id for item in self.consultar()[1].proxy.combo.items)), ["openrouter", "groq"])

    def test_key_rechazada_por_el_proveedor_se_omite(self):
        def validar(self_, *, proveedor, api_key, parametros_proveedor):
            estado = EstadoValidacionCredencial.RECHAZADA if proveedor == "groq" else EstadoValidacionCredencial.VALIDA
            return ResultadoValidacionCredencial(
                proveedor, estado, AlcanceValidacionCredencial.AUTENTICACION, "Resultado de prueba.",
            )
        salida = io.StringIO()
        with patch.object(RegistroValidacionCredenciales, "validar", validar), contextlib.redirect_stdout(salida):
            codigo = herramienta.main([])
        self.assertEqual(codigo, 0)
        self.assertIn("groq: tiene key: sí; omitido: la API key no pasó la validación", salida.getvalue())
        self.assertEqual(list(dict.fromkeys(item.proveedor_id for item in self.consultar()[1].proxy.combo.items)), ["openrouter", "cloudflare"])

    def test_ninguna_clave_aparece_en_la_salida(self):
        _, texto = self.ejecutar()
        _, texto_validar = self.ejecutar("--validar")
        _, texto_forzar = self.ejecutar("--forzar")
        for clave in CLAVES_FALSAS.values():
            for salida in (texto, texto_validar, texto_forzar):
                self.assertNotIn(clave, salida)


if __name__ == "__main__":
    unittest.main()
