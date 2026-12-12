import base64
import json
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, patch

from fastapi import Depends, FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.testclient import TestClient

from app.src.infrastructure.adapters.emapa_http_adapter import EmapaHttpAdapter, crear_adaptador_emapa
from app.src.infrastructure.api_rest import sesion
from app.src.infrastructure.api_rest.eps import eps_actual, resolver_eps
from app.src.infrastructure.api_rest.permisos import requerir_admin_inferencia
from app.src.infrastructure.config import registro_eps
from app.src.infrastructure.config.cors import parametros_cors
from app.src.infrastructure.config.registro_eps import (
    ErrorRegistroEps, EpsNoResueltaError, Eps, RegistroEps, cargar_registro_desde_archivo,
    construir_registro_heredado, eps_ctx,
)
from app.src.infrastructure.config.settings import settings

EMAPA = Eps(codigo="016", nombre="EMAPA", dominios=("comercial.emapa.test",),
            sysco_api_base_url="https://sysco.emapa.test/backend")
OTRA = Eps(codigo="020", nombre="Otra EPS", dominios=("comercial.otra.test",),
           sysco_api_base_url="https://sysco.otra.test/backend",
           origenes_cors=("https://extra.otra.test",))


def _token(vigente: bool = True) -> str:
    def codificar(dato: dict) -> str:
        return base64.urlsafe_b64encode(json.dumps(dato).encode()).decode().rstrip("=")
    exp = time.time() + (3600 if vigente else -10)
    return f"{codificar({'alg': 'none'})}.{codificar({'exp': exp, 'codemp': '001'})}.firma"


class _BaseConRegistro(unittest.TestCase):
    def tearDown(self):
        registro_eps.reiniciar_registro(None)
        eps_ctx.set(None)

    def usar_registro(self, *entidades: Eps):
        registro_eps.reiniciar_registro(RegistroEps(list(entidades)))


class ResolucionDeEpsTests(_BaseConRegistro):
    def cliente(self) -> TestClient:
        app = FastAPI()

        @app.get("/eps")
        async def ruta(eps: Eps = Depends(resolver_eps)):
            return {"codigo": eps.codigo, "actual": eps_actual().codigo}
        return TestClient(app)

    def test_origin_ignora_esquema_y_puerto(self):
        self.usar_registro(EMAPA, OTRA)
        respuesta = self.cliente().get("/eps", headers={"Origin": "https://COMERCIAL.otra.test:8443"})
        self.assertEqual(respuesta.json(), {"codigo": "020", "actual": "020"})

    def test_sin_origin_usa_el_host_del_referer(self):
        self.usar_registro(EMAPA, OTRA)
        respuesta = self.cliente().get("/eps", headers={"Referer": "http://comercial.emapa.test/pagina?x=1"})
        self.assertEqual(respuesta.json()["codigo"], "016")

    def test_una_sola_eps_sin_origin(self):
        self.usar_registro(EMAPA)
        self.assertEqual(self.cliente().get("/eps").json()["codigo"], "016")

    def test_una_sola_eps_con_origen_no_registrado_usa_esa(self):
        self.usar_registro(EMAPA)
        respuesta = self.cliente().get("/eps", headers={"Origin": "http://localhost:5173"})
        self.assertEqual(respuesta.json()["codigo"], "016")

    def test_varias_eps_origen_desconocido_da_403(self):
        self.usar_registro(EMAPA, OTRA)
        respuesta = self.cliente().get("/eps", headers={"Origin": "https://intruso.test"})
        self.assertEqual(respuesta.status_code, 403)
        self.assertIn("no está autorizado", respuesta.json()["detail"])

    def test_varias_eps_sin_origen_da_403(self):
        self.usar_registro(EMAPA, OTRA)
        respuesta = self.cliente().get("/eps")
        self.assertEqual(respuesta.status_code, 403)
        self.assertIn("identificar la empresa", respuesta.json()["detail"])


class RegistroTests(_BaseConRegistro):
    def test_sin_archivo_se_arma_una_eps_con_las_variables_actuales(self):
        with patch.object(settings, "yumi_eps_config", ""), \
                patch.object(settings, "emapa_api_base_url", "https://api.legado.test:8889/back/"):
            registro_eps.reiniciar_registro(None)
            registro = registro_eps.obtener_registro()
        self.assertIsNotNone(registro.unica)
        self.assertEqual(registro.unica.sysco_api_base_url, "https://api.legado.test:8889/back")
        self.assertIs(registro.buscar_por_origen("https://api.legado.test:1234"), registro.unica)

    def test_carga_yaml_y_json(self):
        with tempfile.TemporaryDirectory() as carpeta:
            ruta_yaml = Path(carpeta) / "eps.yaml"
            ruta_yaml.write_text(
                "eps:\n  - codigo: '016'\n    nombre: EMAPA\n    dominios: [a.test]\n"
                "    sysco_api_base_url: https://s.test/b\n    ciudad: Tarapoto\n", encoding="utf-8")
            registro = cargar_registro_desde_archivo(ruta_yaml)
            self.assertEqual(registro.unica.ciudad, "Tarapoto")
            ruta_json = Path(carpeta) / "eps.json"
            ruta_json.write_text(json.dumps({"eps": [{
                "codigo": "020", "nombre": "O", "dominios": ["b.test"], "sysco_api_base_url": "https://s2.test"}]}),
                encoding="utf-8")
            self.assertEqual(cargar_registro_desde_archivo(ruta_json).unica.codigo, "020")

    def test_el_ejemplo_del_repositorio_es_valido(self):
        raiz = Path(__file__).resolve().parents[2]
        registro = cargar_registro_desde_archivo(raiz / "eps.example.yaml")
        self.assertEqual(registro.unica.codigo, "016")
        self.assertEqual(registro.unica.sysco_api_base_url,
                         "https://comercial.emapasanmartin.com:8889/sysco-comercial/backend")

    def test_dominio_repetido_o_sin_entradas_es_error(self):
        copia = Eps(codigo="999", nombre="X", dominios=EMAPA.dominios, sysco_api_base_url="https://x.test")
        with self.assertRaises(ErrorRegistroEps):
            RegistroEps([EMAPA, copia])
        with self.assertRaises(ErrorRegistroEps):
            RegistroEps([])

    def test_el_arranque_falla_con_varias_eps_y_sin_verificar_la_sesion(self):
        self.usar_registro(EMAPA, OTRA)
        with patch.object(settings, "emapa_verificar_sesion", False), \
                self.assertRaises(ErrorRegistroEps) as capturado:
            registro_eps.validar_configuracion()
        self.assertIn("EMAPA_VERIFICAR_SESION", str(capturado.exception))

    def test_con_varias_eps_y_verificacion_activa_el_arranque_sigue(self):
        self.usar_registro(EMAPA, OTRA)
        with patch.object(settings, "emapa_verificar_sesion", True):
            registro_eps.validar_configuracion()

    def test_con_una_sola_eps_se_permite_sin_verificar(self):
        self.usar_registro(EMAPA)
        with patch.object(settings, "emapa_verificar_sesion", False):
            registro_eps.validar_configuracion()


class CacheDeVerificacionTests(_BaseConRegistro):
    def setUp(self):
        sesion._cache.clear()
        self.usar_registro(EMAPA, OTRA)
        app = FastAPI()

        @app.get("/ok")
        async def ruta(token: str = Depends(sesion.requerir_sesion_emapa)):
            return {"url": EmapaHttpAdapter()._get_url("/x")}
        self.cliente = TestClient(app)

    def tearDown(self):
        sesion._cache.clear()
        super().tearDown()

    def llamar(self, origen: str, token: str):
        return self.cliente.get("/ok", headers={"Origin": origen, "Authorization": f"Bearer {token}"})

    def test_un_token_verificado_para_una_eps_no_vale_para_otra(self):
        token = _token()
        with patch.object(settings, "emapa_verificar_sesion", True), \
                patch.object(sesion, "_sysco_acepta", new=AsyncMock(return_value=True)) as acepta:
            self.assertEqual(self.llamar("https://comercial.emapa.test", token).status_code, 200)
            self.assertEqual(self.llamar("https://comercial.emapa.test", token).status_code, 200)
            self.assertEqual(acepta.await_count, 1)
            self.assertEqual(self.llamar("https://comercial.otra.test", token).status_code, 200)
            self.assertEqual(acepta.await_count, 2)
            self.assertEqual(acepta.await_args.args[1].codigo, "020")

    def test_el_rechazo_de_una_eps_no_afecta_a_la_otra(self):
        token = _token()
        with patch.object(settings, "emapa_verificar_sesion", True), \
                patch.object(sesion, "_sysco_acepta",
                             new=AsyncMock(side_effect=lambda _token, eps: eps.codigo == "020")):
            self.assertEqual(self.llamar("https://comercial.emapa.test", token).status_code, 401)
            self.assertEqual(self.llamar("https://comercial.otra.test", token).status_code, 200)

    def test_la_url_del_adaptador_sigue_a_la_eps_de_la_peticion(self):
        token = _token()
        with patch.object(settings, "emapa_verificar_sesion", False):
            respuesta = self.llamar("https://comercial.otra.test", token)
        self.assertEqual(respuesta.json()["url"], "https://sysco.otra.test/backend/x")

    def test_la_clave_incluye_la_eps(self):
        self.assertNotEqual(sesion.clave_de_verificacion(EMAPA, "t"), sesion.clave_de_verificacion(OTRA, "t"))
        self.assertTrue(sesion.clave_de_verificacion(EMAPA, "t").startswith("016:"))


class AdaptadorTests(_BaseConRegistro):
    def test_url_base_viene_de_la_eps_y_sin_eps_de_la_configuracion(self):
        eps_ctx.set(OTRA)
        self.assertEqual(crear_adaptador_emapa()._get_url("/a"), "https://sysco.otra.test/backend/a")

    def test_con_varias_eps_y_sin_eps_en_el_contexto_no_hay_url_de_respaldo(self):
        self.usar_registro(EMAPA, OTRA)
        eps_ctx.set(None)
        with patch.object(settings, "emapa_api_base_url", "https://respaldo.test"), \
                self.assertRaises(EpsNoResueltaError):
            crear_adaptador_emapa()._get_url("/a")

    def test_con_varias_eps_el_token_del_env_no_se_presta(self):
        self.usar_registro(EMAPA, OTRA)
        eps_ctx.set(OTRA)
        with patch.object(settings, "emapa_access_token", "token-del-env"):
            self.assertNotIn("Authorization", crear_adaptador_emapa()._get_headers())

    def test_con_una_sola_eps_se_mantiene_el_respaldo_de_la_configuracion(self):
        self.usar_registro(EMAPA)
        eps_ctx.set(None)
        with patch.object(settings, "emapa_api_base_url", "https://respaldo.test"):
            self.assertEqual(crear_adaptador_emapa()._get_url("/a"), "https://respaldo.test/a")

    def test_el_token_no_se_escribe_en_el_log(self):
        secreto = "abcdefghijklmnopqrstuvwxyz0123456789"
        with self.assertLogs("tools.emapa_api", level="DEBUG") as capturado, \
                patch.object(settings, "emapa_access_token", ""):
            adaptador = EmapaHttpAdapter()
            adaptador.set_token(secreto)
            adaptador._get_headers()
        self.assertFalse(any(secreto[:8] in linea for linea in capturado.output))


class CorsTests(_BaseConRegistro):
    def test_origenes_salen_del_registro_y_de_cors_origins(self):
        self.usar_registro(EMAPA, OTRA)
        with patch.object(settings, "cors_origins", "http://dev.test:9000/, https://otro.test"), \
                patch.object(settings, "cors_permitir_localhost", False):
            parametros = parametros_cors(registro_eps.obtener_registro())
        self.assertEqual(parametros["allow_origins"],
                         ["https://extra.otra.test", "http://dev.test:9000", "https://otro.test"])
        self.assertNotIn("localhost", parametros["allow_origin_regex"])

    def test_preflight_acepta_dominios_registrados_con_cualquier_puerto(self):
        self.usar_registro(EMAPA, OTRA)
        with patch.object(settings, "cors_origins", ""), patch.object(settings, "cors_permitir_localhost", True):
            app = FastAPI()
            app.add_middleware(CORSMiddleware, allow_methods=["*"], allow_headers=["*"],
                               **parametros_cors(registro_eps.obtener_registro()))
        cliente = TestClient(app)

        def permitido(origen: str) -> bool:
            respuesta = cliente.options("/", headers={
                "Origin": origen, "Access-Control-Request-Method": "GET"})
            return respuesta.headers.get("access-control-allow-origin") == origen

        self.assertTrue(permitido("https://comercial.emapa.test:8443"))
        self.assertTrue(permitido("https://extra.otra.test"))
        self.assertTrue(permitido("http://localhost:5173"))
        self.assertFalse(permitido("https://comercial.emapa.test.malo.test"))
        self.assertFalse(permitido("https://intruso.test"))


class SeguridadTests(unittest.TestCase):
    def test_el_error_generico_no_expone_el_detalle(self):
        from app.src.main import app

        @app.get("/__prueba_error")
        async def fallar():
            raise RuntimeError("clave-secreta-interna")

        cliente = TestClient(app, raise_server_exceptions=False)
        with self.assertLogs("api.main", level="ERROR"):
            respuesta = cliente.get("/__prueba_error")
        self.assertEqual(respuesta.status_code, 500)
        self.assertNotIn("clave-secreta-interna", respuesta.text)

    def test_la_escritura_de_normativa_exige_administrador(self):
        from app.src.infrastructure.api_rest.normativa_articulos import router as articulos
        from app.src.infrastructure.api_rest.normativa_documentos import router as documentos

        for router in (articulos, documentos):
            for ruta in router.routes:
                exige = any(d.dependency is requerir_admin_inferencia for d in ruta.dependencies)
                escribe = bool(ruta.methods & {"POST", "PUT", "DELETE", "PATCH"})
                self.assertEqual(exige, escribe, f"{ruta.methods} {ruta.path}")


if __name__ == "__main__":
    unittest.main()
