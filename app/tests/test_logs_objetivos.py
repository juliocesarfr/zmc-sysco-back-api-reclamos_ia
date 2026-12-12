"""La traza muestra el contexto efectivo y no modifica la generación de objetivos."""

import io
import json
import logging
import shutil
import tempfile
import unittest
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.src.core.model.caso import LlaveCaso
from app.src.application.services.contexto.constructor import ContextBuilder, constructor_contexto
from app.src.application.services.contexto.traza_objetivos import NOMBRE_LOGGER
from app.src.core.model.informe_atencion import InformeAtencion
from app.src.core.model.reclamo import Reclamo
from app.src.infrastructure.adapters.skills.skill_file_repository import DIRECTORIO_SKILLS, SkillFileRepository
from app.src.infrastructure.api_rest import investigacion as rutas
from app.src.infrastructure.config.logging_config import SoloObjetivos, configurar_logging


class RouterFalso:
    ultimo_uso = ("proveedor-prueba", "modelo-prueba")
    version_configuracion = 7

    def __init__(self, respuesta=None, error=None):
        self.respuesta = respuesta or '[{"descripcion":"¿Cómo se facturó?","medio":"record_facturacion","determinante":true}]'
        self.error = error
        self.mensajes = None

    def generar_json(self, mensajes, modelo_id, esquema=None, **kwargs):
        self.mensajes = mensajes
        if self.error:
            raise self.error
        return self.respuesta


def bloques(registros):
    return {
        r.getMessage().split("\n", 1)[0].split("][", 1)[1].split("]", 1)[0]:
        json.loads(r.getMessage().split("\n", 1)[1])
        for r in registros if r.name == NOMBRE_LOGGER
    }


class LogsObjetivosTest(unittest.TestCase):
    def setUp(self):
        self.repo = SkillFileRepository(DIRECTORIO_SKILLS)
        self.builder = ContextBuilder(self.repo)

    def test_registra_fuentes_secciones_y_mensajes_exactos_sin_recortar(self):
        router = RouterFalso(respuesta='[{"descripcion":"' + "Dato " * 250 + '","medio":"tarjeta_lectura"}]')
        with self.assertLogs(NOMBRE_LOGGER, level="INFO") as captura:
            ctx = self.builder.construir(
                "objetivos", clasificacion="A1. CONSUMO MEDIDO", codreclamo="R-log",
                instrucciones="CATALOGO DE MEDIOS", entrada="MOTIVO ORIGINAL",
                origenes={"instrucciones": {"elemento": "MEDIOS"}},
            )
            respuesta = ctx.ejecutar_json(router, "auto")
        datos = bloques(captura.records)
        self.assertEqual(respuesta, router.respuesta)
        self.assertEqual(datos["CONTEXTO_ENVIADO"]["mensajes"], [
            {"rol": m.rol, "contenido": m.contenido} for m in router.mensajes
        ])
        self.assertEqual(datos["RESPUESTA_MODELO"]["respuesta_cruda"], router.respuesta)
        self.assertEqual(datos["RESPUESTA_MODELO"]["modelo"], "modelo-prueba")
        fuentes = datos["FUENTES_Y_CAPAS"]
        self.assertEqual([c["nombre"] for c in fuentes["capas"]],
                         ["rol_base", "skill", "instrucciones", "entrada"])
        tipo = next(s for s in fuentes["capas"][1]["fuentes"] if s["tipo"] == "tipo_reclamo")
        self.assertEqual(tipo["secciones_incluidas"], ["Qué debe probar la empresa"])
        self.assertTrue(Path(tipo["ruta"]).is_file())
        self.assertEqual(fuentes["capas"][2]["fuentes"], {"elemento": "MEDIOS"})

    def test_la_fuente_es_el_reemplazo_realmente_utilizado(self):
        with tempfile.TemporaryDirectory() as carpeta:
            destino = Path(carpeta) / "tipos" / "consumo_medido.md"
            destino.parent.mkdir()
            shutil.copyfile(DIRECTORIO_SKILLS / "tipos" / "consumo_medido.md", destino)
            builder = ContextBuilder(SkillFileRepository(DIRECTORIO_SKILLS, carpeta))
            with self.assertLogs(NOMBRE_LOGGER, level="INFO") as captura:
                builder.construir("objetivos", clasificacion="A1", entrada="motivo")
            fuentes = bloques(captura.records)["FUENTES_Y_CAPAS"]["capas"][1]["fuentes"]
            tipo = next(s for s in fuentes if s["tipo"] == "tipo_reclamo")
            self.assertEqual(Path(tipo["ruta"]), destino)

    def test_declara_si_no_hay_skill_del_tipo(self):
        repo = SimpleNamespace(base=self.repo.base, para_paso=self.repo.para_paso,
                               para_tipo_reclamo=lambda **kwargs: None)
        with self.assertLogs(NOMBRE_LOGGER, level="INFO") as captura:
            ContextBuilder(repo).construir("objetivos", clasificacion="A2", entrada="motivo")
        tipo = bloques(captura.records)["FUENTES_Y_CAPAS"]["tipo_reclamo"]
        self.assertIsNone(tipo["skill_encontrada"])
        self.assertIn("No se encontró", tipo["observacion"])

    def test_registra_el_error_del_modelo_y_lo_propaga(self):
        with self.assertLogs(NOMBRE_LOGGER, level="INFO") as captura:
            ctx = self.builder.construir("objetivos", entrada="motivo")
            with self.assertRaisesRegex(RuntimeError, "proveedor caído"):
                ctx.ejecutar_json(RouterFalso(error=RuntimeError("proveedor caído")), "auto")
        respuesta = bloques(captura.records)["RESPUESTA_MODELO"]
        self.assertIsNone(respuesta["respuesta_cruda"])
        self.assertIn("proveedor caído", respuesta["error"])

    def cliente(self, informe, router):
        app = FastAPI()
        app.include_router(rutas.router)
        app.dependency_overrides[rutas.requerir_sesion_emapa] = lambda: "sesion-prueba"
        app.dependency_overrides[rutas.usar_config_llm] = lambda: None
        app.dependency_overrides[rutas.get_llm_router] = lambda: router
        store = SimpleNamespace(
            obtener=lambda llave: informe, invalidar_decision=lambda *args: None,
            resolver_llave=lambda eps_codigo, codreclamo, codsuc=None: LlaveCaso(eps_codigo, codsuc or "001", codreclamo),
        )
        return TestClient(app), patch.object(rutas, "informe_store", store)

    def informe(self, motivo):
        return InformeAtencion(
            numero="1", fecha=datetime(2026, 12, 2), asunto="a", reclamo="R-log", suministro="1",
            datos_reclamo=Reclamo(motivo_reclamo=motivo, clasificacion_reclamo="A1. CONSUMO MEDIDO"),
        )

    def test_solicitud_fuentes_contexto_respuesta_y_parseo_sin_headers(self):
        router = RouterFalso()
        cliente, store = self.cliente(self.informe("Motivo guardado en el informe"), router)
        with store, patch.object(constructor_contexto, "_skills", self.repo), \
                patch.object(constructor_contexto, "registro", None), \
                self.assertLogs(NOMBRE_LOGGER, level="INFO") as captura:
            respuesta = cliente.post(
                "/investigacion/objetivos", json={"codreclamo": "R-log", "modelo": "auto"},
                headers={"Authorization": "Bearer SECRETO-NO-LOGUEAR", "X-API-Key": "CLAVE-NO-LOGUEAR"},
            )
        self.assertEqual(respuesta.status_code, 200, respuesta.text)
        datos = bloques(captura.records)
        self.assertEqual(list(datos), ["SOLICITUD", "DATOS_DEL_CASO", "FUENTES_Y_CAPAS",
                                      "CONTEXTO_ENVIADO", "RESPUESTA_MODELO",
                                      "OBJETIVOS_INTERPRETADOS", "RESPUESTA_HTTP"])
        self.assertEqual(datos["SOLICITUD"]["body"], {"codreclamo": "R-log", "codsuc": None, "modelo": "auto"})
        self.assertEqual(datos["DATOS_DEL_CASO"]["motivo"]["valor"], "Motivo guardado en el informe")
        self.assertEqual(datos["RESPUESTA_HTTP"]["body"], respuesta.json())
        self.assertEqual(datos["OBJETIVOS_INTERPRETADOS"]["objetivos"], respuesta.json()["objetivos"])
        self.assertNotIn("SECRETO-NO-LOGUEAR", "\n".join(captura.output))
        self.assertNotIn("CLAVE-NO-LOGUEAR", "\n".join(captura.output))

    def test_sin_motivo_no_hay_contexto_ni_respuesta_inventados(self):
        router = RouterFalso()
        cliente, store = self.cliente(self.informe(""), router)
        with store, self.assertLogs(NOMBRE_LOGGER, level="INFO") as captura:
            respuesta = cliente.post("/investigacion/objetivos", json={"codreclamo": "R-log"})
        self.assertEqual(respuesta.status_code, 200)
        self.assertEqual(respuesta.json()["objetivos"], [])
        self.assertIsNone(router.mensajes)
        datos = bloques(captura.records)
        self.assertIn("SIN_LLAMADA_AL_MODELO", datos)
        self.assertNotIn("CONTEXTO_ENVIADO", datos)

    def test_sin_informe_explica_el_404_sin_invocar_modelo(self):
        router = RouterFalso()
        cliente, store = self.cliente(None, router)
        with store, self.assertLogs(NOMBRE_LOGGER, level="INFO") as captura:
            respuesta = cliente.post("/investigacion/objetivos", json={"codreclamo": "R-log"})
        self.assertEqual(respuesta.status_code, 404)
        self.assertIn("SIN_INFORME", bloques(captura.records))
        self.assertIsNone(router.mensajes)


class FiltroConsolaTest(unittest.TestCase):
    def test_filtra_ruido_pero_conserva_objetivos_y_errores(self):
        filtro = SoloObjetivos()
        for nombre, nivel, permitido in (
            (NOMBRE_LOGGER, logging.INFO, True), ("paso.objetivos", logging.INFO, True),
            ("contexto", logging.DEBUG, False), ("api.reclamos", logging.INFO, False),
            ("uvicorn.access", logging.INFO, False), ("tools.llm.openai_compat", logging.DEBUG, False),
            ("api.reclamos", logging.WARNING, True), ("uvicorn.error", logging.ERROR, True),
        ):
            with self.subTest(nombre=nombre, nivel=nivel):
                self.assertEqual(filtro.filter(logging.LogRecord(nombre, nivel, "", 0, "x", (), None)), permitido)

    def test_el_filtro_alcanza_handlers_de_uvicorn_y_se_puede_desactivar(self):
        raiz = logging.getLogger()
        uvicorn = logging.getLogger("uvicorn.access")
        salida = io.StringIO()
        handler = logging.StreamHandler(salida)
        uvicorn.addHandler(handler)
        loggers = [raiz, *(l for l in logging.Logger.manager.loggerDict.values() if isinstance(l, logging.Logger))]
        filtros = {h: list(h.filters) for l in loggers for h in l.handlers}
        niveles = {l: l.level for l in loggers}
        try:
            uvicorn.setLevel(logging.INFO)
            configurar_logging(solo_objetivos=True, detalle=False)
            uvicorn.info("acceso silenciado")
            self.assertEqual(salida.getvalue(), "")
            configurar_logging(solo_objetivos=False, detalle=False)
            uvicorn.info("acceso visible")
            self.assertIn("acceso visible", salida.getvalue())
        finally:
            for h, originales in filtros.items():
                h.filters[:] = originales
            for l, nivel in niveles.items():
                l.setLevel(nivel)
            uvicorn.removeHandler(handler)
            handler.close()
