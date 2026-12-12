"""GET /reclamos/{codreclamo}/atencion: abrir un reclamo en una sola petición."""

import unittest
from unittest.mock import patch

from fastapi.testclient import TestClient

from app.src.application.services.informe.informe_store import ReclamoEnAtencionError, informe_store
from app.src.core.model.caso import LlaveCaso
from app.src.infrastructure.adapters.http_client import EmapaSinDatosError
from app.src.infrastructure.api_rest import reclamos as rutas
from app.src.infrastructure.api_rest import sesion
from app.tests.test_evidencias import informe_ejemplo, jwt_prueba


async def _sysco_acepta(token, eps):
    return True


class TestAbrirAtencion(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from app.src.main import app
        cls.client = TestClient(app)
        cls.auth = {"Authorization": f"Bearer {jwt_prueba()}"}

    def setUp(self):
        sesion._cache.clear()
        self._sysco = patch.object(sesion, "_sysco_acepta", new=_sysco_acepta)
        self._sysco.start()

    def tearDown(self):
        self._sysco.stop()
        for cod in ("900010", "900011"):
            informe_store._data.pop(LlaveCaso("016", "001", cod), None)

    def test_existente_no_consulta_sysco(self):
        informe_store._data[LlaveCaso("016", "001", "900010")] = informe_ejemplo("900010")
        with patch.object(rutas, "crear_adaptador_emapa") as fabrica:
            buscar = fabrica.return_value.buscar_reclamo
            r = self.client.get("/reclamos/900010/atencion", headers=self.auth)
        self.assertEqual(r.status_code, 200, r.text)
        data = r.json()
        self.assertEqual(data["estado"], "existente")
        self.assertIsNone(data["datos"])
        self.assertEqual(data["codreclamo"], "900010")
        self.assertEqual(data["veredicto"], "INFUNDADO")
        # Trae las evidencias: el front no necesita pedirlas aparte.
        self.assertEqual(data["evidencias"]["indicadores"]["veces_promedio"], 1.26)
        buscar.assert_not_called()

    def test_crea_desde_sysco_si_no_existe(self):
        datos = {"data": {"codreclamo": "900011"}}

        def crear(datos_, codreclamo, codsuc, codcliente, token, sesion_id, creado_por):
            self.assertEqual((codreclamo, codsuc, codcliente, sesion_id, creado_por), ("900011", "001", "7053", "tab-1", "ana"))
            inf = informe_ejemplo("900011")
            informe_store._data[inf.llave] = inf
            return inf

        with patch.object(rutas, "crear_adaptador_emapa") as fabrica, \
                patch.object(rutas, "crear_informe_desde_datos", side_effect=crear):
            buscar = fabrica.return_value.buscar_reclamo
            buscar.return_value = datos
            r = self.client.get(
                "/reclamos/900011/atencion",
                params={"codcliente": "7053", "sesion_id": "tab-1", "creado_por": "ana"},
                headers=self.auth,
            )
        self.assertEqual(r.status_code, 200, r.text)
        data = r.json()
        self.assertEqual(data["estado"], "creado")
        self.assertEqual(data["datos"], datos)
        self.assertIn("evidencias", data)
        buscar.assert_called_once_with("001", "001", "900011", "7053")

    def test_sin_cliente_y_sin_atencion_da_404(self):
        r = self.client.get("/reclamos/900011/atencion", headers=self.auth)
        self.assertEqual(r.status_code, 404)
        self.assertIn("código de cliente", r.json()["detail"])

    def test_no_existe_en_sysco_da_404(self):
        with patch.object(rutas, "crear_adaptador_emapa") as fabrica:
            fabrica.return_value.buscar_reclamo.side_effect = EmapaSinDatosError("x")
            r = self.client.get("/reclamos/900011/atencion", params={"codcliente": "7053"}, headers=self.auth)
        self.assertEqual(r.status_code, 404)
        self.assertNotIn(LlaveCaso("016", "001", "900011"), informe_store._data)

    def test_otra_sesion_da_409(self):
        with patch.object(rutas, "crear_adaptador_emapa") as fabrica, \
                patch.object(rutas, "crear_informe_desde_datos", side_effect=ReclamoEnAtencionError("900011")):
            fabrica.return_value.buscar_reclamo.return_value = {"data": {}}
            r = self.client.get("/reclamos/900011/atencion", params={"codcliente": "7053"}, headers=self.auth)
        self.assertEqual(r.status_code, 409)

    def test_exige_sesion(self):
        self.assertEqual(self.client.get("/reclamos/900010/atencion").status_code, 401)


if __name__ == "__main__":
    unittest.main()
