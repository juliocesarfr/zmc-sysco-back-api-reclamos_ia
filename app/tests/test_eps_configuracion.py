"""Textos, códigos y prompts que salen de la EPS de la petición o del caso."""

import base64
import json
import sqlite3
import tempfile
import time
import unittest
from datetime import datetime
from pathlib import Path
from unittest.mock import patch

from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.src.application.services.codigos_eps import codigos_de
from app.src.application.services.contexto.constructor import ContextBuilder
from app.src.application.services.informe.informe_store import InformeAtencionStore
from app.src.application.services.informe.sustentacion import construir_sustentacion
from app.src.application.usecase.pasos.resolucion import cierre_legal
from app.src.core.model.caso import LlaveCaso
from app.src.core.model.informe_atencion import InformeAtencion
from app.src.core.model.reclamo import Reclamo
from app.src.infrastructure.adapters.persistencia.sqlite_caso_repository import SqliteCasoRepository
from app.src.infrastructure.adapters.skills.skill_file_repository import DIRECTORIO_SKILLS, SkillFileRepository
from app.src.infrastructure.api_rest import sesion
from app.src.infrastructure.api_rest.eps_configuracion import router as router_configuracion
from app.src.infrastructure.config import registro_eps
from app.src.infrastructure.config.registro_eps import (
    Eps, EpsNoResueltaError, ErrorRegistroEps, RegistroEps, empresa_token_ctx, eps_ctx, eps_del_caso,
)
from app.src.infrastructure.config.settings import settings

PRIMERA = Eps(codigo="016", nombre="Primera EPS", dominios=("comercial.primera.test",),
              sysco_api_base_url="https://sysco.primera.test/backend",
              sigla_informe="PRI", ciudad="Ciudad Uno", cargo_destinatario="Jefe Uno",
              razon_social="EPS PRIMERA S.A.", nombre_asistente="Asistente Uno")
SEGUNDA = Eps(codigo="020", nombre="Segunda EPS", dominios=("comercial.segunda.test",),
              sysco_api_base_url="https://sysco.segunda.test/backend",
              sigla_informe="SEG", nombre_asistente="Asistente Dos")


def _token(empresa: str | None = "EPS DE PRUEBA S.A.") -> str:
    def codificar(dato: dict) -> str:
        return base64.urlsafe_b64encode(json.dumps(dato).encode()).decode().rstrip("=")
    carga = {"exp": time.time() + 3600, "codemp": "001"}
    if empresa is not None:
        carga["empresa"] = empresa
    return f"{codificar({'alg': 'none'})}.{codificar(carga)}.firma"


def _informe(eps_codigo: str, codreclamo: str = "R-1") -> InformeAtencion:
    return InformeAtencion(
        numero="1", fecha=datetime(2026, 11, 13), asunto="a", reclamo=codreclamo, suministro="9",
        eps_codigo=eps_codigo, codsuc="001",
        datos_reclamo=Reclamo(clasificacion_reclamo="A1. CONSUMO MEDIDO", motivo_reclamo="m",
                              meses_reclamados="SETIEMBRE-2026"),
    )


class _ConRegistro(unittest.TestCase):
    def setUp(self):
        eps_ctx.set(None)
        empresa_token_ctx.set(None)

    def tearDown(self):
        registro_eps.reiniciar_registro(None)
        eps_ctx.set(None)
        empresa_token_ctx.set(None)

    def usar_registro(self, *entidades: Eps):
        registro_eps.reiniciar_registro(RegistroEps(list(entidades)))


class ConfiguracionEndpointTests(_ConRegistro):
    def setUp(self):
        super().setUp()
        sesion._cache.clear()
        app = FastAPI()
        app.include_router(router_configuracion)
        self.cliente = TestClient(app)
        parche = patch.object(settings, "emapa_verificar_sesion", False)
        parche.start()
        self.addCleanup(parche.stop)

    def pedir(self, origen: str | None = None, token: str | None = None):
        cabeceras = {"Authorization": f"Bearer {token or _token()}"}
        if origen:
            cabeceras["Origin"] = origen
        return self.cliente.get("/eps/configuracion", headers=cabeceras)

    def test_registro_heredado_devuelve_los_valores_de_emapa(self):
        with patch.object(settings, "yumi_eps_config", ""):
            registro_eps.reiniciar_registro(None)
            respuesta = self.pedir(token=_token("EPS EMAPA SAN MARTIN S.A."))
        self.assertEqual(respuesta.status_code, 200)
        self.assertEqual(respuesta.json(), {
            "codigo": "016", "nombre": "EMAPA San Martín", "razon_social": "EPS EMAPA SAN MARTIN S.A.",
            "sigla_informe": "EMAPA-SM", "ciudad": "Tarapoto", "destinatario": "",
            "cargo_destinatario": "Jefe de la Oficina de Atención al Cliente",
            "asunto_conciliacion": "RESULTADOS DE LA EVALUACION DE RECLAMO PRESENTADO",
            "reglamentos": ["Reglamento General de Reclamos", "Reglamento de Calidad", "Reglamento de Facturación"],
            "modelos": [{"valor": "gpt-4o", "etiqueta": "gpt-4o"}, {"valor": "gpt-4o-mini", "etiqueta": "gpt-4o-mini"}],
            "modelo_por_defecto": "gpt-4o", "nombre_asistente": "Yumi", "tipos_reclamo_habilitados": ["001"],
        })

    def test_con_dos_eps_devuelve_la_de_la_peticion(self):
        self.usar_registro(PRIMERA, SEGUNDA)
        segunda = self.pedir("https://comercial.segunda.test").json()
        primera = self.pedir("https://comercial.primera.test").json()
        self.assertEqual((segunda["codigo"], segunda["sigla_informe"], segunda["nombre_asistente"]), ("020", "SEG", "Asistente Dos"))
        self.assertEqual((primera["codigo"], primera["razon_social"]), ("016", "EPS PRIMERA S.A."))

    def test_la_razon_social_sale_del_token_si_el_registro_no_la_tiene(self):
        self.usar_registro(SEGUNDA)
        self.assertEqual(self.pedir(token=_token("Empresa del Token")).json()["razon_social"], "Empresa del Token")

    def test_sin_razon_social_ni_claim_queda_en_blanco(self):
        self.usar_registro(SEGUNDA)
        self.assertEqual(self.pedir(token=_token(None)).json()["razon_social"], "")

    def test_nombres_en_token_rechaza_otra_empresa_con_403(self):
        estricta = Eps(codigo="020", nombre="X", dominios=("a.test",), sysco_api_base_url="https://s.test",
                       nombres_en_token=("EPS Ñandú S.A.",))
        self.usar_registro(estricta)
        respuesta = self.pedir(token=_token("OTRA EMPRESA"))
        self.assertEqual(respuesta.status_code, 403)
        self.assertEqual(respuesta.json()["detail"], "El token no corresponde a esta empresa.")
        self.assertEqual(self.pedir(token=_token(None)).status_code, 403)

    def test_nombres_en_token_ignora_mayusculas_tildes_y_espacios(self):
        estricta = Eps(codigo="020", nombre="X", dominios=("a.test",), sysco_api_base_url="https://s.test",
                       nombres_en_token=("EPS Ñandú S.A.",))
        self.usar_registro(estricta)
        self.assertEqual(self.pedir(token=_token("eps  nandu s.a.")).status_code, 200)

    def test_sin_nombres_en_token_no_se_valida(self):
        self.usar_registro(SEGUNDA)
        self.assertEqual(self.pedir(token=_token("cualquiera")).status_code, 200)


class TextosDelCasoTests(_ConRegistro):
    def test_el_numero_del_informe_lleva_la_sigla_de_la_eps(self):
        self.usar_registro(PRIMERA, SEGUNDA)
        almacen = InformeAtencionStore()
        primero = almacen.crear_metadata(LlaveCaso("016", "001", "55"), "9")
        segundo = almacen.crear_metadata(LlaveCaso("020", "001", "55"), "9")
        self.assertTrue(primero.numero.endswith("-PRI"))
        self.assertTrue(segundo.numero.endswith("-SEG"))
        self.assertEqual(primero.destinatario, "Jefe Uno")
        self.assertEqual(segundo.destinatario, "")

    def test_el_cierre_legal_lleva_la_razon_social(self):
        self.usar_registro(PRIMERA, SEGUNDA)
        self.assertIn("EPS PRIMERA S.A. SE ENCUENTRA FACULTADA", cierre_legal(_informe("016")))
        empresa_token_ctx.set("Empresa Dos S.A.")
        texto = cierre_legal(_informe("020"))
        self.assertIn("EMPRESA DOS S.A. SE ENCUENTRA FACULTADA", texto)
        self.assertNotIn("EMAPA", texto)

    def test_la_solicitante_de_la_sustentacion_es_la_razon_social(self):
        self.usar_registro(PRIMERA)
        datos = construir_sustentacion(_informe("016"))
        self.assertEqual(datos.medidor.solicitante, "EPS PRIMERA S.A.")

    def test_con_varias_eps_y_sin_pista_no_se_adivina(self):
        self.usar_registro(PRIMERA, SEGUNDA)
        with self.assertRaises(EpsNoResueltaError):
            eps_del_caso(None)
        self.assertEqual(eps_del_caso("020").codigo, "020")
        with self.assertRaises(EpsNoResueltaError):
            eps_del_caso("999")


class PromptPorEpsTests(_ConRegistro):
    def construir_system(self, constructor: ContextBuilder, eps_codigo: str) -> str:
        contexto = constructor.construir(
            "resumen_medio", _informe(eps_codigo), medio_id="tarjeta_lectura", medio_nombre="Tarjeta",
            datos={}, hechos=[],
        )
        return contexto.system

    def test_dos_eps_seguidas_con_la_misma_skill_cada_una_ve_su_nombre(self):
        self.usar_registro(PRIMERA, SEGUNDA)
        constructor = ContextBuilder(SkillFileRepository(DIRECTORIO_SKILLS))
        primera = self.construir_system(constructor, "016")
        segunda = self.construir_system(constructor, "020")
        primera_de_nuevo = self.construir_system(constructor, "016")
        self.assertIn("Eres Asistente Uno, el analista de reclamos de Primera EPS", primera)
        self.assertIn("Eres Asistente Dos, el analista de reclamos de Segunda EPS", segunda)
        self.assertEqual(primera, primera_de_nuevo)
        for texto in (primera, segunda):
            self.assertNotIn("EMAPA", texto)
            self.assertNotIn("[[", texto)


class CodigosPorEpsTests(_ConRegistro):
    def test_sin_sobreescritura_se_conservan_los_valores_de_siempre(self):
        codigos = codigos_de(SEGUNDA)
        self.assertEqual(codigos.modalidad["1"], "ASIGNADO")
        self.assertEqual(codigos.categorias_matriz[0][2], {"001", "101"})
        self.assertEqual(codigos.indicadores_tarjeta_lectura["catetar"]["001"], "DOMESTICO")

    def test_la_eps_sobrescribe_solo_lo_que_declara(self):
        propia = Eps(codigo="030", nombre="P", dominios=("p.test",), sysco_api_base_url="https://p.test", codigos={
            "modalidad": {"1": "FIJO"},
            "forma_facturacion": {"2": "Estimado"},
            "categorias_matriz": [{"sigla": "RES", "nombre": "RESIDENCIAL", "codigos": ["010"]}],
            "indicadores_tarjeta_lectura": {"catetar": {"010": "RESIDENCIAL"}},
            "indicadores_inspeccion_externa": {"fugas": {"1": "Hay fuga."}},
        })
        codigos = codigos_de(propia)
        self.assertEqual(codigos.modalidad, {"0": "DIF. LECTURAS", "1": "FIJO", "2": "PROMEDIO"})
        self.assertEqual(codigos.forma_facturacion["2"], "Estimado")
        self.assertEqual(codigos.categorias_matriz, (("RES", "RESIDENCIAL", frozenset({"010"})),))
        self.assertEqual(codigos.indicadores_inspeccion_interna["catetar"]["010"], "RESIDENCIAL")
        self.assertIn("Hay fuga.", codigos.alertas_externa)
        self.assertEqual(codigos_de(SEGUNDA).modalidad["1"], "ASIGNADO")

    def test_una_clave_desconocida_falla(self):
        invalida = Eps(codigo="031", nombre="P", dominios=("q.test",), sysco_api_base_url="https://q.test",
                       codigos={"modalidades": {}})
        with self.assertRaises(ErrorRegistroEps):
            codigos_de(invalida)

    def test_la_sustentacion_usa_los_codigos_de_la_eps_del_caso(self):
        propia = Eps(codigo="030", nombre="P", dominios=("p.test",), sysco_api_base_url="https://p.test",
                     codigos={"metodologia_promedio": "LAS 3 ULTIMAS LECTURAS"})
        self.usar_registro(PRIMERA, propia)
        self.assertEqual(construir_sustentacion(_informe("030")).valores.meses_promedio, "LAS 3 ULTIMAS LECTURAS")
        self.assertEqual(construir_sustentacion(_informe("016")).valores.meses_promedio,
                         "LAS 6 ULTIMAS LECTURAS VALIDAS DEL MES")


class LlamadaSinEpsTests(_ConRegistro):
    def registrar(self, repo, eps_codigo, codsuc=None):
        repo.registrar_llamada(
            codreclamo="R-9", paso="resumen_medio", skill=None, skill_version=None, modelo="m",
            capas={}, system="s", usuario="u", respuesta="r", duracion_ms=1, error=None,
            eps_codigo=eps_codigo, codsuc=codsuc,
        )

    def test_sin_eps_la_llamada_no_se_enlaza_al_caso_de_otra(self):
        self.usar_registro(PRIMERA, SEGUNDA)
        with tempfile.TemporaryDirectory() as carpeta:
            ruta = Path(carpeta) / "yumi.db"
            repo = SqliteCasoRepository(ruta)
            try:
                almacen = InformeAtencionStore()
                almacen.configurar_persistencia(repo)
                almacen.crear_metadata(LlaveCaso("016", "001", "R-9"), "9")
                self.registrar(repo, None)
                self.registrar(repo, "020")
                self.registrar(repo, "016")
                con = sqlite3.connect(ruta)
                casos = [fila[0] for fila in con.execute("SELECT caso_id FROM llamadas_llm ORDER BY id")]
                con.close()
            finally:
                repo.cerrar_conexion()
        self.assertIsNone(casos[0])
        self.assertIsNone(casos[1])
        self.assertIsNotNone(casos[2])

    def test_el_constructor_registra_la_eps_de_la_peticion_si_no_hay_informe(self):
        self.usar_registro(PRIMERA, SEGUNDA)
        eps_ctx.set(SEGUNDA)
        self.assertEqual(ContextBuilder._eps_codigo_de_llamada(None), "020")
        self.assertEqual(ContextBuilder._eps_codigo_de_llamada(_informe("016")), "016")
        eps_ctx.set(None)
        self.assertIsNone(ContextBuilder._eps_codigo_de_llamada(None))
