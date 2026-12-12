"""Separación de los casos por EPS y sucursal: la llave es (eps, codsuc, codreclamo)."""

import asyncio
import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from fastapi.testclient import TestClient

from app.src.application.services.informe.informe_store import (
    CasoAmbiguoError, InformeAtencionStore, informe_store,
)
from app.src.core.model.caso import LlaveCaso
from app.src.infrastructure.adapters.emapa_http_adapter import emapa_token_ctx
from app.src.infrastructure.adapters.persistencia import sqlite_caso_repository as modulo_repositorio
from app.src.infrastructure.adapters.persistencia.sqlite_caso_repository import SqliteCasoRepository
from app.src.infrastructure.api_rest import sesion
from app.src.infrastructure.api_rest.deps import asegurar_token_emapa
from app.src.infrastructure.config import registro_eps
from app.src.infrastructure.config.registro_eps import Eps, RegistroEps, eps_ctx
from app.tests.test_evidencias import informe_ejemplo, jwt_prueba
from app.tests.test_memoria_caso import _bloque, _informe_completo, _problema

EMAPA = Eps(codigo="016", nombre="EMAPA", dominios=("comercial.emapa.test",),
            sysco_api_base_url="https://sysco.emapa.test/backend")
OTRA = Eps(codigo="020", nombre="Otra EPS", dominios=("comercial.otra.test",),
           sysco_api_base_url="https://sysco.otra.test/backend")


def llave(codreclamo="123", codsuc="001", eps_codigo="016") -> LlaveCaso:
    return LlaveCaso(eps_codigo, codsuc, codreclamo)


class _ConRegistro(unittest.TestCase):
    def setUp(self):
        eps_ctx.set(None)
        emapa_token_ctx.set(None)

    def tearDown(self):
        registro_eps.reiniciar_registro(None)
        eps_ctx.set(None)
        emapa_token_ctx.set(None)

    def usar_registro(self, *entidades: Eps):
        registro_eps.reiniciar_registro(RegistroEps(list(entidades)))


class AlmacenEnMemoriaTest(unittest.TestCase):
    def setUp(self):
        registro_eps.reiniciar_registro(RegistroEps([EMAPA, OTRA]))
        self.addCleanup(registro_eps.reiniciar_registro, None)
        self.almacen = InformeAtencionStore()

    def test_dos_eps_con_el_mismo_codreclamo_no_se_pisan(self):
        self.almacen.crear_metadata(llave(eps_codigo="016"), "A")
        self.almacen.crear_metadata(llave(eps_codigo="020"), "B")
        self.assertEqual(self.almacen.obtener(llave(eps_codigo="016")).suministro, "A")
        self.assertEqual(self.almacen.obtener(llave(eps_codigo="020")).suministro, "B")
        self.almacen.eliminar(llave(eps_codigo="016"))
        self.assertIsNone(self.almacen.obtener(llave(eps_codigo="016")))
        self.assertIsNotNone(self.almacen.obtener(llave(eps_codigo="020")))

    def test_dos_sucursales_de_la_misma_eps_no_se_pisan(self):
        informe_a = self.almacen.crear_metadata(llave(codsuc="001"), "A")
        informe_b = self.almacen.crear_metadata(llave(codsuc="002"), "B")
        self.assertEqual((informe_a.codsuc, informe_b.codsuc), ("001", "002"))
        self.almacen.registrar_bloque(llave(codsuc="001"), _bloque("saldo_detalle", _problema("Mora")))
        self.assertEqual(len(self.almacen.obtener(llave(codsuc="001")).bloques), 1)
        self.assertEqual(self.almacen.obtener(llave(codsuc="002")).bloques, [])

    def test_sin_codsuc_con_un_solo_caso_se_usa_ese(self):
        self.almacen.crear_metadata(llave(codsuc="002"), "B")
        self.assertEqual(self.almacen.resolver_llave("016", "123"), llave(codsuc="002"))

    def test_sin_codsuc_con_dos_casos_pide_la_sucursal(self):
        self.almacen.crear_metadata(llave(codsuc="001"), "A")
        self.almacen.crear_metadata(llave(codsuc="002"), "B")
        with self.assertRaises(CasoAmbiguoError) as capturado:
            self.almacen.resolver_llave("016", "123")
        self.assertEqual(capturado.exception.status_code, 409)
        self.assertIn("Indica la sucursal", capturado.exception.detail)
        self.assertEqual(self.almacen.resolver_llave("016", "123", "002"), llave(codsuc="002"))

    def test_sin_codsuc_los_casos_de_otra_eps_no_cuentan(self):
        self.almacen.crear_metadata(llave(codsuc="001", eps_codigo="016"), "A")
        self.almacen.crear_metadata(llave(codsuc="002", eps_codigo="020"), "B")
        self.assertEqual(self.almacen.resolver_llave("016", "123"), llave(codsuc="001"))

    def test_sin_caso_la_llave_no_existe_en_el_almacen(self):
        self.assertIsNone(self.almacen.obtener(self.almacen.resolver_llave("016", "999")))

    def test_los_listados_se_filtran_por_eps(self):
        self.almacen.crear_metadata(llave("1", eps_codigo="016"), "A")
        self.almacen.crear_metadata(llave("2", eps_codigo="020"), "B")
        self.assertEqual([m["codreclamo"] for m in self.almacen.listar_metadatos("016")], ["1"])
        self.assertEqual([m["codsuc"] for m in self.almacen.listar_metadatos("020")], ["001"])


class TokenGuardadoTest(_ConRegistro):
    def test_el_token_de_otra_eps_no_se_reutiliza(self):
        self.usar_registro(EMAPA, OTRA)
        almacen = InformeAtencionStore()
        almacen.guardar_token(llave(eps_codigo="016"), "token-de-emapa")
        with patch("app.src.infrastructure.api_rest.deps.informe_store", almacen):
            eps_ctx.set(OTRA)
            asyncio.run(asegurar_token_emapa(llave(eps_codigo="016")))
        self.assertIsNone(emapa_token_ctx.get())

    def test_el_token_de_la_misma_eps_se_recupera_y_fija_la_eps(self):
        self.usar_registro(EMAPA, OTRA)
        almacen = InformeAtencionStore()
        almacen.guardar_token(llave(eps_codigo="020"), "token-de-otra")
        with patch("app.src.infrastructure.api_rest.deps.informe_store", almacen):
            eps_ctx.set(OTRA)
            resultado = asyncio.run(self._recuperar())
        self.assertEqual(resultado, ("token-de-otra", "020"))

    @staticmethod
    async def _recuperar():
        await asegurar_token_emapa(llave(eps_codigo="020"))
        return emapa_token_ctx.get(), eps_ctx.get().codigo


class _ConBase(unittest.TestCase):
    def setUp(self):
        self.directorio = tempfile.TemporaryDirectory()
        self.ruta = Path(self.directorio.name) / "yumi.db"
        self.repo = SqliteCasoRepository(self.ruta)

    def tearDown(self):
        self.repo.cerrar_conexion()
        self.directorio.cleanup()

    def consulta(self, sql, *parametros):
        con = sqlite3.connect(self.ruta)
        try:
            return con.execute(sql, parametros).fetchall()
        finally:
            con.close()


class SqliteSeparadoTest(_ConBase):
    def test_mismo_codreclamo_en_dos_eps_y_dos_sucursales_conviven_abiertos(self):
        for eps_codigo, codsuc in (("016", "001"), ("016", "002"), ("020", "001")):
            self.repo.guardar(_informe_completo("123", codsuc, eps_codigo))
        self.assertEqual(self.consulta("SELECT COUNT(*) FROM casos WHERE estado = 'en_atencion'"), [(3,)])
        self.repo.guardar(_informe_completo("123", "001", "016"))
        self.assertEqual(self.consulta("SELECT COUNT(*) FROM casos"), [(3,)])
        self.assertEqual({i.llave for i in self.repo.cargar_abiertos()},
                         {llave("123", "001"), llave("123", "002"), llave("123", "001", "020")})

    def test_cerrar_solo_toca_el_caso_de_su_llave(self):
        self.repo.guardar(_informe_completo("123", "001", "016"))
        self.repo.guardar(_informe_completo("123", "001", "020"))
        self.repo.cerrar(llave("123", "001", "016"))
        self.assertEqual(self.consulta("SELECT eps_codigo, estado FROM casos ORDER BY eps_codigo"),
                         [("016", "finalizado"), ("020", "en_atencion")])

    def test_finalizados_estadisticas_y_recuperacion_se_filtran_por_eps(self):
        self.repo.guardar(_informe_completo("123", "001", "016"))
        self.repo.guardar(_informe_completo("123", "001", "020"))
        self.repo.cerrar(llave("123", "001", "016"))
        self.repo.cerrar(llave("123", "001", "020"))
        pagina = self.repo.listar_finalizados(eps_codigo="020", usuario=None, codigo=None, offset=0, limite=50)
        self.assertEqual((pagina.total, [c.codsuc for c in pagina.reclamos]), (1, ["001"]))
        caso_020 = pagina.reclamos[0].caso_id
        self.assertIsNotNone(self.repo.recuperar_finalizado(caso_020, "123", "020"))
        self.assertIsNone(self.repo.recuperar_finalizado(caso_020, "123", "016"))
        datos = self.repo.consultar_atenciones("2000-01-01 00:00:00", "2100-01-01 00:00:00", "mes", "016")
        self.assertEqual(datos.totales.atenciones_finalizadas, 1)
        self.assertEqual(self.repo.consultar_atenciones(
            "2000-01-01 00:00:00", "2100-01-01 00:00:00", "mes", "099").totales.atenciones_finalizadas, 0)


class MigracionTest(unittest.TestCase):
    def crear_base_anterior(self, ruta: Path) -> None:
        """Base en la versión 4 (índice único solo por codreclamo) con un caso abierto y uno finalizado."""
        con = sqlite3.connect(ruta)
        for migracion in modulo_repositorio.MIGRACIONES[:4]:
            con.executescript(migracion)
        con.executescript("PRAGMA user_version = 4;")
        con.executescript(
            "INSERT INTO casos (codreclamo, suministro, estado, datos_reclamo) VALUES ('77', 's', 'en_atencion', '{}');"
            "INSERT INTO casos (codreclamo, suministro, estado) VALUES ('78', 's', 'finalizado');"
        )
        con.close()

    def test_migra_sin_perder_datos_y_cambia_el_indice(self):
        with tempfile.TemporaryDirectory() as directorio:
            ruta = Path(directorio) / "vieja.db"
            self.crear_base_anterior(ruta)
            repo = SqliteCasoRepository(ruta)
            try:
                con = sqlite3.connect(ruta)
                filas = con.execute("SELECT codreclamo, eps_codigo, codsuc, estado FROM casos ORDER BY codreclamo").fetchall()
                indice = con.execute("SELECT sql FROM sqlite_master WHERE name = 'ux_caso_abierto'").fetchone()[0]
                version = con.execute("PRAGMA user_version").fetchone()[0]
                con.close()
                self.assertEqual(filas, [("77", "016", "001", "en_atencion"), ("78", "016", "001", "finalizado")])
                self.assertIn("(eps_codigo, codsuc, codreclamo)", indice)
                self.assertIn("WHERE estado = 'en_atencion'", indice)
                self.assertEqual(version, len(modulo_repositorio.MIGRACIONES))
                self.assertEqual([i.llave for i in repo.cargar_abiertos()], [llave("77")])
            finally:
                repo.cerrar_conexion()
            SqliteCasoRepository(ruta).cerrar_conexion()  # reabrir no repite la migración ni falla
            con = sqlite3.connect(ruta)
            self.assertEqual(con.execute("SELECT COUNT(*) FROM casos").fetchone()[0], 2)
            con.close()

    def test_la_eps_heredada_se_toma_del_registro(self):
        with tempfile.TemporaryDirectory() as directorio:
            ruta = Path(directorio) / "vieja.db"
            self.crear_base_anterior(ruta)
            SqliteCasoRepository(ruta, eps_heredada="020").cerrar_conexion()
            con = sqlite3.connect(ruta)
            self.assertEqual({fila[0] for fila in con.execute("SELECT eps_codigo FROM casos")}, {"020"})
            con.close()


async def _sysco_acepta(token, eps):
    return True


class EndpointsPorEpsTest(_ConRegistro):
    @classmethod
    def setUpClass(cls):
        from app.src.main import app
        cls.cliente = TestClient(app)

    def setUp(self):
        super().setUp()
        self.usar_registro(EMAPA, OTRA)
        sesion._cache.clear()
        self._sysco = patch.object(sesion, "_sysco_acepta", new=_sysco_acepta)
        self._sysco.start()
        self.claves = []
        self.cabecera_emapa = {"Authorization": f"Bearer {jwt_prueba()}", "Origin": "https://comercial.emapa.test"}
        self.cabecera_otra = {"Authorization": f"Bearer {jwt_prueba()}", "Origin": "https://comercial.otra.test"}

    def tearDown(self):
        self._sysco.stop()
        for clave in self.claves:
            informe_store._data.pop(clave, None)
        sesion._cache.clear()
        super().tearDown()

    def poner(self, codreclamo="990001", codsuc="001", eps_codigo="016"):
        informe = informe_ejemplo(codreclamo)
        informe.eps_codigo, informe.codsuc = eps_codigo, codsuc
        informe_store._data[informe.llave] = informe
        self.claves.append(informe.llave)
        return informe

    def test_un_caso_de_otra_eps_responde_404(self):
        self.poner(eps_codigo="016")
        self.assertEqual(self.cliente.get("/reclamos/990001/informe", headers=self.cabecera_emapa).status_code, 200)
        self.assertEqual(self.cliente.get("/reclamos/990001/informe", headers=self.cabecera_otra).status_code, 404)
        self.assertEqual(self.cliente.get("/reclamos/990001/evidencias", headers=self.cabecera_otra).status_code, 404)

    def test_no_se_modifica_un_caso_de_otra_eps(self):
        informe = self.poner(eps_codigo="016")
        respuesta = self.cliente.patch(
            "/investigacion/conclusion", headers=self.cabecera_otra,
            json={"codreclamo": "990001", "conclusion": "intruso"},
        )
        self.assertEqual(respuesta.status_code, 404)
        self.assertNotEqual(informe.conclusion, "intruso")
        respuesta = self.cliente.patch(
            "/investigacion/conclusion", headers=self.cabecera_emapa,
            json={"codreclamo": "990001", "conclusion": "legítimo"},
        )
        self.assertEqual(respuesta.status_code, 200, respuesta.text)
        self.assertEqual(informe.conclusion, "legítimo")

    def test_dos_sucursales_sin_codsuc_da_409_y_con_codsuc_funciona(self):
        self.poner(codsuc="001")
        informe_dos = self.poner(codsuc="002")
        r = self.cliente.get("/reclamos/990001/informe", headers=self.cabecera_emapa)
        self.assertEqual(r.status_code, 409)
        self.assertIn("sucursal", r.json()["detail"])
        r = self.cliente.get("/reclamos/990001/informe", params={"codsuc": "002"}, headers=self.cabecera_emapa)
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.json()["informe"]["codsuc"], "002")
        r = self.cliente.patch("/investigacion/conclusion", headers=self.cabecera_emapa,
                               json={"codreclamo": "990001", "conclusion": "x"})
        self.assertEqual(r.status_code, 409)
        r = self.cliente.patch("/investigacion/conclusion", headers=self.cabecera_emapa,
                               json={"codreclamo": "990001", "codsuc": "002", "conclusion": "dos"})
        self.assertEqual(r.status_code, 200)
        self.assertEqual(informe_dos.conclusion, "dos")

    def test_en_memoria_lista_solo_los_casos_de_la_eps(self):
        self.poner("990001", eps_codigo="016")
        self.poner("990002", eps_codigo="020")
        r = self.cliente.get("/reclamos/en-memoria", headers=self.cabecera_otra)
        codigos = [(c["codreclamo"], c["codsuc"]) for c in r.json()["reclamos"] if c["codreclamo"].startswith("99000")]
        self.assertEqual(codigos, [("990002", "001")])

    def test_delete_no_borra_el_caso_de_otra_eps(self):
        informe = self.poner(eps_codigo="016")
        r = self.cliente.delete("/reclamos/990001", headers=self.cabecera_otra)
        self.assertEqual(r.json()["eliminado"], False)
        self.assertIn(informe.llave, informe_store._data)


if __name__ == "__main__":
    unittest.main()
