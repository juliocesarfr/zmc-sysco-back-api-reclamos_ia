"""API real con SQLite/cifrado reales; SYSCO y los proveedores se simulan."""

import base64
import json
import tempfile
import time
import unittest
from pathlib import Path

import httpx
from unittest.mock import patch

from cryptography.fernet import Fernet
from fastapi import Depends, FastAPI
from fastapi.exceptions import RequestValidationError
from fastapi.testclient import TestClient
from starlette.concurrency import run_in_threadpool

from app.src.application.ports.provider_port import MensajeLLM
from app.src.application.services.llm.configuracion_inferencia_service import ConfiguracionInferenciaService
from app.src.infrastructure.adapters.llm.catalogo_seleccion_inferencia_adapter import CatalogoSeleccionInferenciaAdapter
from app.src.infrastructure.adapters.persistencia.sqlite_configuracion_inferencia_repository import SqliteConfiguracionInferenciaRepository
from app.src.infrastructure.api_rest import deps, inferencia, modelos, permisos, sesion
from app.src.infrastructure.security.cifrado_secretos import CifradoSecretos
from app.src.main import validacion_request_handler


def token_prueba(codigo_usuario="CESAR", **claims):
    def b64(valor):
        return base64.urlsafe_b64encode(json.dumps(valor).encode()).decode().rstrip("=")
    return b64({"alg": "HS256"}) + "." + b64({
        "sub": "www.sysco.com", "codemp": "001", "codusu": codigo_usuario,
        "tipousuario": "001", "exp": time.time() + 3600, **claims,
    }) + ".firma-prueba"


class AdaptadorPrueba:
    llamadas = []

    def __init__(self, base_url, api_key, provider_id=None):
        self.api_key, self.pid = api_key, provider_id

    def generar_texto(self, mensajes, modelo_id, temperatura=0.0, max_tokens=None):
        self.llamadas.append((self.pid, modelo_id, self.api_key))
        return "respuesta de prueba"

    def generar_json(self, mensajes, modelo_id, esquema=None, temperatura=0.0, max_tokens=None):
        return self.generar_texto(mensajes, modelo_id, temperatura, max_tokens)


class ApiInferenciaTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.repo = SqliteConfiguracionInferenciaRepository(Path(self.tmp.name) / "inferencia.db")
        self.cifrado = CifradoSecretos(Fernet.generate_key().decode())
        self.servicio = ConfiguracionInferenciaService(
            self.repo, self.cifrado, CatalogoSeleccionInferenciaAdapter(deps.catalogo_externo),
        )
        self.app = FastAPI()
        self.app.state.servicio_inferencia = self.servicio
        self.app.include_router(inferencia.router)
        self.app.include_router(modelos.router)
        self.app.add_exception_handler(RequestValidationError, validacion_request_handler)

        @self.app.post("/generar", dependencies=[Depends(sesion.requerir_sesion_emapa), Depends(deps.usar_config_llm)])
        async def generar(datos: dict, router=Depends(deps.get_llm_router)):
            texto = await run_in_threadpool(
                router.generar_texto, [MensajeLLM("user", "prueba")], datos.get("modelo", "auto"),
            )
            return {"texto": texto, "version": router.version_configuracion}

        self.client = TestClient(self.app)
        self.admin = {"Authorization": "Bearer " + token_prueba("JUANPI")}
        self.analista = {"Authorization": "Bearer " + token_prueba()}
        sesion._cache.clear()
        async def aceptar(token, eps):
            return True
        self.patches = [
            patch.object(sesion, "_sysco_acepta", new=aceptar),
            patch.object(permisos.settings, "yumi_inferencia_administradores", "001:JUANPI"),
            patch.object(permisos.settings, "emapa_verificar_sesion", True),
            patch.object(deps, "OpenAiCompatProviderAdapter", AdaptadorPrueba),
        ]
        for parche in self.patches:
            parche.start()
        AdaptadorPrueba.llamadas = []

    def tearDown(self):
        for parche in reversed(self.patches):
            parche.stop()
        sesion._cache.clear()
        self.client.close()
        self.repo.cerrar_conexion()
        self.tmp.cleanup()

    def publicar(self, **cambios):
        datos = {
            "proveedor": "openrouter", "modelo": "modelo-uno",
            "api_key": "api-key-administrada", "version_esperada": 0,
        }
        return self.client.put("/admin/inferencia", headers=self.admin, json=datos | cambios)

    def test_sesion_informa_permiso_sin_exponer_token(self):
        r = self.client.get("/sesion/me", headers=self.admin)
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.json(), {
            "usuario_id": "JUANPI", "empresa_id": "001", "permisos": ["administrar_inferencia"],
        })
        self.assertEqual(r.headers["cache-control"], "no-store")

    def test_cesar_con_mismo_tipo_de_usuario_no_administra_pero_puede_generar(self):
        self.assertEqual(self.publicar().status_code, 200)
        r = self.client.get("/sesion/me", headers=self.analista)
        self.assertEqual(r.json(), {"usuario_id": "CESAR", "empresa_id": "001", "permisos": []})
        self.assertEqual(self.client.get("/admin/inferencia", headers=self.analista).status_code, 403)
        self.assertEqual(self.client.get("/inferencia/configuracion", headers=self.analista).status_code, 200)
        self.assertEqual(self.client.post("/generar", headers=self.analista, json={}).status_code, 200)

    def test_juanpi_en_otra_empresa_no_recibe_permiso(self):
        headers = {"Authorization": token_prueba("JUANPI", codemp="002")}
        r = self.client.get("/sesion/me", headers=headers)
        self.assertEqual(r.json(), {"usuario_id": "JUANPI", "empresa_id": "002", "permisos": []})
        self.assertEqual(self.client.get("/admin/inferencia", headers=headers).status_code, 403)
        self.assertEqual(self.client.put("/admin/inferencia", headers=headers, json={
            "proveedor": "proxy", "version_esperada": 0,
        }).status_code, 403)

    def test_identidad_incompleta_no_utiliza_sub_jti_ni_nombre_como_fallback(self):
        for claims in (
            {"codemp": None}, {"codusu": None}, {"codemp": ""}, {"codusu": ""},
            {"codemp": 1}, {"codusu": 123},
            {"codemp": None, "codusu": None, "sub": "JUANPI", "jti": "JUANPI", "usuario": "JUANPI"},
        ):
            with self.subTest(claims=claims):
                headers = {"Authorization": token_prueba("JUANPI", **claims)}
                r = self.client.get("/sesion/me", headers=headers)
                self.assertEqual(r.status_code, 200, r.text)
                self.assertEqual(r.json()["permisos"], [])
                self.assertEqual(self.client.get("/admin/inferencia", headers=headers).status_code, 403)

    def test_sin_validacion_sysco_no_se_concede_administracion(self):
        with patch.object(permisos.settings, "emapa_verificar_sesion", False):
            r = self.client.get("/sesion/me", headers=self.admin)
            self.assertEqual(r.json()["permisos"], [])
            self.assertEqual(self.client.get("/admin/inferencia", headers=self.admin).status_code, 403)

    def test_administracion_exige_sesion_y_permiso(self):
        self.assertEqual(self.client.get("/admin/inferencia").status_code, 401)
        r = self.client.put("/admin/inferencia", headers=self.analista, json={
            "proveedor": "proxy", "version_esperada": 0,
        })
        self.assertEqual(r.status_code, 403)
        self.assertIsNone(self.repo.obtener())

    def test_roles_y_headers_del_cliente_no_conceden_permiso(self):
        headers = {
            "Authorization": token_prueba(roles=["admin"], permisos=["administrar_inferencia"]),
            "X-Usuario": "JUANPI", "X-Empresa": "001", "X-Role": "admin",
        }
        self.assertEqual(self.client.get("/admin/inferencia", headers=headers).status_code, 403)
        with patch.object(permisos.settings, "yumi_inferencia_administradores", ""):
            self.assertEqual(self.client.get("/admin/inferencia", headers=self.admin).status_code, 403)

    def test_token_vencido_y_token_rechazado_no_acceden(self):
        headers = {"Authorization": token_prueba("JUANPI", exp=time.time() - 60)}
        self.assertEqual(self.client.get("/sesion/me", headers=headers).status_code, 401)
        async def rechazar(token, eps):
            return False
        sesion._cache.clear()
        with patch.object(sesion, "_sysco_acepta", new=rechazar):
            self.assertEqual(self.client.get("/admin/inferencia", headers=self.admin).status_code, 401)

    def test_primera_publicacion_consulta_y_guardado_cifrado(self):
        r = self.publicar()
        self.assertEqual(r.status_code, 200, r.text)
        self.assertEqual(r.json()["actualizado_por"], "001:JUANPI")
        self.assertEqual(r.json()["version"], 1)
        for ruta, headers in (("/admin/inferencia", self.admin), ("/inferencia/configuracion", self.analista)):
            consulta = self.client.get(ruta, headers=headers)
            self.assertEqual(consulta.status_code, 200, consulta.text)
            self.assertNotIn("api-key-administrada", consulta.text)
            self.assertNotIn("api_key_cifrada", consulta.text)
        fila = self.repo._conexion.execute("SELECT api_key_cifrada FROM configuracion_inferencia").fetchone()
        self.assertNotEqual(fila[0], "api-key-administrada")
        self.assertEqual(self.cifrado.descifrar(fila[0]), "api-key-administrada")

    def test_cliente_no_puede_suplantar_autor_y_error_no_devuelve_clave(self):
        r = self.publicar(actualizado_por="otro")
        self.assertEqual(r.status_code, 422)
        self.assertNotIn("api-key-administrada", r.text)
        r = self.client.put("/admin/inferencia", headers=self.admin, json={"api_key": "secreto-no-reflejar"})
        self.assertEqual(r.status_code, 422)
        self.assertNotIn("secreto-no-reflejar", r.text)

    def test_version_obsoleta_devuelve_conflicto(self):
        self.assertEqual(self.publicar().status_code, 200)
        self.assertEqual(self.publicar(modelo="modelo-dos").status_code, 409)
        self.assertEqual(self.repo.obtener().modelo, "modelo-uno")

    def test_falta_configuracion_no_se_resuelve_con_headers_ni_env(self):
        self.assertEqual(self.client.get("/inferencia/configuracion", headers=self.analista).status_code, 404)
        with patch.object(deps.settings, "openrouter_api_key", "key-entorno-no-usar"):
            r = self.client.post("/generar", headers={
                **self.analista, "X-LLM-Provider": "openrouter", "X-LLM-Api-Key": "key-cliente",
            }, json={"modelo": "modelo-cliente"})
        self.assertEqual(r.status_code, 503)
        self.assertEqual(AdaptadorPrueba.llamadas, [])

    def test_todas_las_sesiones_usan_la_seleccion_y_credencial_centrales(self):
        self.assertEqual(self.publicar().status_code, 200)
        with patch.object(deps.settings, "openrouter_api_key", "key-entorno-no-usar"):
            for usuario in ("analista", "otra-sesion"):
                r = self.client.post("/generar", headers={
                    "Authorization": token_prueba(usuario),
                    "X-LLM-Provider": "groq", "X-LLM-Api-Key": "key-cliente-no-usar",
                }, json={"modelo": "modelo-cliente-no-usar"})
                self.assertEqual(r.status_code, 200, r.text)
        self.assertEqual(AdaptadorPrueba.llamadas, [
            ("openrouter", "modelo-uno", "api-key-administrada"),
            ("openrouter", "modelo-uno", "api-key-administrada"),
        ])
        self.assertEqual(self.publicar(modelo="modelo-dos", api_key=None, version_esperada=1).status_code, 200)
        self.client.post("/generar", headers=self.analista, json={"modelo": "modelo-uno"})
        self.assertEqual(AdaptadorPrueba.llamadas[-1][1], "modelo-dos")

    def test_cambiar_a_proxy_reutiliza_combo_y_no_clave_del_cliente(self):
        self.publicar()
        self.assertEqual(self.publicar(proveedor="proxy", modelo=None, api_key=None, version_esperada=1).status_code, 200)
        with patch.object(deps.settings, "openrouter_api_key", "key-combo-proxy"):
            r = self.client.post("/generar", headers={
                **self.analista, "X-LLM-Provider": "groq", "X-LLM-Api-Key": "key-cliente",
            }, json={"modelo": "modelo-antiguo"})
        self.assertEqual(r.status_code, 200, r.text)
        self.assertEqual(AdaptadorPrueba.llamadas[-1][0], deps.PROVEEDORES_EXTERNOS[0])
        self.assertEqual(AdaptadorPrueba.llamadas[-1][1], deps.catalogo_externo()["openrouter"].modelos[0])
        self.assertEqual(AdaptadorPrueba.llamadas[-1][2], "key-combo-proxy")

    def test_proveedor_distinto_requiere_nueva_credencial(self):
        self.publicar()
        r = self.publicar(proveedor="groq", modelo="modelo-groq", api_key=None, version_esperada=1)
        self.assertEqual(r.status_code, 422)
        self.assertEqual(self.repo.obtener().proveedor, "openrouter")

    def test_sin_clave_de_cifrado_proxy_funciona_pero_externo_no_se_publica(self):
        self.app.state.servicio_inferencia = ConfiguracionInferenciaService(
            self.repo, CifradoSecretos(""), CatalogoSeleccionInferenciaAdapter(deps.catalogo_externo),
        )
        self.assertEqual(self.publicar().status_code, 503)
        self.assertEqual(self.publicar(proveedor="proxy", modelo=None, api_key=None).status_code, 200)

    def test_clave_de_cifrado_equivocada_impide_generar_sin_fallback(self):
        self.publicar()
        self.app.state.servicio_inferencia = ConfiguracionInferenciaService(
            self.repo, CifradoSecretos(Fernet.generate_key().decode()),
            CatalogoSeleccionInferenciaAdapter(deps.catalogo_externo),
        )
        r = self.client.post("/generar", headers=self.analista, json={})
        self.assertEqual(r.status_code, 503)
        self.assertEqual(AdaptadorPrueba.llamadas, [])

    def test_todas_las_operaciones_del_modal_exigen_permiso(self):
        for metodo, ruta in (
            ("GET", "/modelos"), ("GET", "/modelos/proveedores"),
            ("GET", "/modelos/local/estado"), ("GET", "/modelos/cargados"),
            ("GET", "/modelos/proveedor/openrouter"), ("POST", "/modelos/proveedor/openrouter"),
            ("GET", "/modelos/creditos"), ("POST", "/modelos/cargar"), ("POST", "/modelos/descargar"),
        ):
            with self.subTest(ruta=ruta, metodo=metodo):
                r = self.client.request(metodo, ruta, headers=self.analista, json={})
                self.assertEqual(r.status_code, 403, r.text)

    def test_descubrimiento_no_toma_key_de_entorno_y_borrador_no_se_guarda(self):
        with patch.object(modelos, "descubrir_modelos_gratuitos", return_value=[]) as descubrir:
            self.client.get("/modelos/proveedor/openrouter", headers=self.admin)
            descubrir.assert_not_called()
            r = self.client.post("/modelos/proveedor/openrouter", headers=self.admin, json={"api_key": "key-borrador"})
            self.assertEqual(r.status_code, 200, r.text)
            self.assertEqual(descubrir.call_args.args[2], "key-borrador")
        self.assertIsNone(self.repo.obtener())
        self.publicar()
        with patch.object(modelos, "descubrir_modelos_gratuitos", return_value=[]) as descubrir:
            self.client.get("/modelos/proveedor/openrouter", headers=self.admin)
            self.assertEqual(descubrir.call_args.args[2], "api-key-administrada")

    def test_descubrimiento_usa_una_sola_copia_de_la_seleccion(self):
        self.publicar()
        with patch.object(self.repo, "obtener", wraps=self.repo.obtener) as obtener, \
                patch.object(modelos, "descubrir_modelos_gratuitos", return_value=[]) as descubrir:
            r = self.client.get("/modelos/proveedor/openrouter", headers=self.admin)
        self.assertEqual(r.status_code, 200, r.text)
        self.assertEqual(obtener.call_count, 1)
        self.assertEqual(descubrir.call_args.args[2], "api-key-administrada")

    def test_creditos_usa_clave_y_modelo_centrales_ignorando_headers_y_query(self):
        self.publicar()
        def responder(url, **kwargs):
            if url.endswith("/credits"):
                self.assertEqual(kwargs["headers"]["Authorization"], "Bearer api-key-administrada")
                return httpx.Response(200, json={"data": {"total_credits": 10, "total_usage": 2}})
            return httpx.Response(200, json={"data": [{
                "id": "modelo-uno", "pricing": {"prompt": "0.000001", "completion": "0.000002"},
            }]})
        with patch.object(modelos.httpx, "get", side_effect=responder):
            r = self.client.get("/modelos/creditos?modelo=modelo-antiguo", headers={
                **self.admin, "X-LLM-Api-Key": "key-cliente-no-usar",
            })
        self.assertEqual(r.status_code, 200, r.text)
        self.assertEqual(r.json()["modelo"], "modelo-uno")

    def test_descubrir_otros_proveedores_no_depende_del_cifrado_activo(self):
        self.publicar()
        self.app.state.servicio_inferencia = ConfiguracionInferenciaService(
            self.repo, CifradoSecretos(""), CatalogoSeleccionInferenciaAdapter(deps.catalogo_externo),
        )
        with patch.object(modelos, "_listar_modelos_ollama", return_value=[]):
            for proveedor in ("proxy", "local", "groq"):
                with self.subTest(proveedor=proveedor):
                    r = self.client.get("/modelos/proveedor/" + proveedor, headers=self.admin)
                    self.assertEqual(r.status_code, 200, r.text)
        r = self.client.get("/modelos/proveedor/openrouter", headers=self.admin)
        self.assertEqual(r.status_code, 503)

    def test_error_de_descubrimiento_no_devuelve_secretos_de_terceros(self):
        with patch.object(modelos, "descubrir_modelos_gratuitos", side_effect=RuntimeError("secreto-borrador")):
            r = self.client.post("/modelos/proveedor/openrouter", headers=self.admin, json={"api_key": "secreto-borrador"})
        self.assertEqual(r.status_code, 200, r.text)
        self.assertNotIn("secreto-borrador", r.text)


if __name__ == "__main__":
    unittest.main()
