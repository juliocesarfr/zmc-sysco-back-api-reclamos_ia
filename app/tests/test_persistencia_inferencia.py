"""Persistencia real: reinicios, una fila activa y carreras entre conexiones."""

import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from datetime import datetime, timezone
from pathlib import Path
from threading import Barrier

from app.src.application.ports.configuracion_inferencia_port import ConflictoConfiguracionInferencia
from app.src.core.model.configuracion_inferencia import ConfiguracionInferencia
from app.src.infrastructure.adapters.persistencia.sqlite_configuracion_inferencia_repository import (
    SqliteConfiguracionInferenciaRepository,
)


class PersistenciaInferenciaTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.ruta = Path(self.tmp.name) / "datos" / "inferencia.db"
        self.repo = SqliteConfiguracionInferenciaRepository(self.ruta)

    def tearDown(self):
        self.repo.cerrar_conexion()
        self.tmp.cleanup()

    def configuracion(self, **cambios):
        datos = dict(
            proveedor="proxy", modelo=None, api_key_cifrada=None, version=1,
            actualizado_por="admin", actualizado_en=datetime.now(timezone.utc),
        )
        return ConfiguracionInferencia(**(datos | cambios))

    def test_base_vacia_no_elige_proveedor(self):
        self.assertIsNone(self.repo.obtener())

    def test_configuracion_sobrevive_otra_conexion_y_reinicio(self):
        config = self.configuracion(proveedor="openrouter", modelo="modelo", api_key_cifrada="cifrada")
        self.repo.guardar(config, version_esperada=0)
        otra = SqliteConfiguracionInferenciaRepository(self.ruta)
        try:
            self.assertEqual(otra.obtener(), config)
            otra.guardar(replace(config, version=2, modelo="modelo-2"), version_esperada=1)
        finally:
            otra.cerrar_conexion()
        self.assertEqual(self.repo.obtener().modelo, "modelo-2")
        self.assertEqual(self.repo.obtener().version, 2)

    def test_version_obsoleta_no_modifica_la_fila(self):
        config = self.configuracion()
        self.repo.guardar(config, version_esperada=0)
        with self.assertRaises(ConflictoConfiguracionInferencia):
            self.repo.guardar(replace(config, actualizado_por="otro"), version_esperada=0)
        self.assertEqual(self.repo.obtener(), config)

    def test_error_no_deja_transaccion_abierta(self):
        config = self.configuracion()
        self.repo.guardar(config, version_esperada=0)
        with self.assertRaises(ConflictoConfiguracionInferencia):
            self.repo.guardar(config, version_esperada=0)
        self.repo.guardar(replace(config, version=2), version_esperada=1)
        self.assertEqual(self.repo.obtener().version, 2)

    def test_version_nueva_invalida_no_escribe(self):
        for esperada, nueva in ((0, 2), (-1, 1), (True, 2)):
            with self.subTest(esperada=esperada), self.assertRaises(ValueError):
                self.repo.guardar(self.configuracion(version=nueva), version_esperada=esperada)
        self.assertIsNone(self.repo.obtener())

    def test_dos_escritores_no_pueden_publicar_la_misma_version(self):
        self.repo.guardar(self.configuracion(), version_esperada=0)
        otra = SqliteConfiguracionInferenciaRepository(self.ruta)
        barrera = Barrier(2)
        def publicar(repo, autor):
            barrera.wait(timeout=5)
            try:
                repo.guardar(self.configuracion(version=2, actualizado_por=autor), version_esperada=1)
                return "publicado"
            except ConflictoConfiguracionInferencia:
                return "conflicto"
        try:
            with ThreadPoolExecutor(max_workers=2) as pool:
                futuros = [pool.submit(publicar, self.repo, "uno"), pool.submit(publicar, otra, "dos")]
                self.assertCountEqual([f.result(timeout=10) for f in futuros], ["publicado", "conflicto"])
        finally:
            otra.cerrar_conexion()
        self.assertEqual(self.repo.obtener().version, 2)
        filas = self.repo._conexion.execute("SELECT count(*) FROM configuracion_inferencia").fetchone()[0]
        self.assertEqual(filas, 1)


if __name__ == "__main__":
    unittest.main()
