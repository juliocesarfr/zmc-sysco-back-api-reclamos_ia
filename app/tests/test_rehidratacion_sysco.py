import json
import tempfile
import unittest
from pathlib import Path
from datetime import datetime
from unittest.mock import AsyncMock, patch

from fastapi import HTTPException

from app.src.core.model.caso import LlaveCaso
from app.src.infrastructure.adapters.persistencia.sqlite_caso_repository import SqliteCasoRepository
from app.src.infrastructure.config import registro_eps
from app.src.infrastructure.config.registro_eps import Eps, RegistroEps, eps_ctx
from app.src.application.services.informe.informe_service import (
    InformeExistenteNoUtilizable,
    rehidratar_informe_desde_sysco,
)
from app.src.application.services.informe.render import construir_texto_informe
from app.src.application.services.informe.informe_store import informe_store
from app.src.application.services.investigacion.investigacion_service import (
    analizar_medios_en_paralelo,
)
from app.src.core.model.informe_atencion import BloqueMedio, InformeAtencion
from app.src.infrastructure.api_rest.reclamos import iniciar_investigacion
from app.src.infrastructure.api_rest.schemas.investigacion import (
    BuscarReclamoRequest,
    IniciarInvestigacionRequest,
)


class RouterFalso:
    def __init__(self, respuesta: dict | None = None):
        self.respuesta = respuesta
        self.llamadas = 0

    def generar_json(self, mensajes, modelo_id, esquema=None, temperatura=0.0):
        self.llamadas += 1
        if self.respuesta is None:
            raise AssertionError("El LLM no debía ser invocado")
        return json.dumps(self.respuesta, ensure_ascii=False)


def nuevo_informe() -> InformeAtencion:
    informe = InformeAtencion(
        numero="251819-2026-EMAPA-SM",
        fecha=datetime(2026, 9, 19),
        asunto="RESULTADOS",
        reclamo="251819",
        suministro="2056",
    )
    informe.medios_probatorios = [
        {"id": "tarjeta_lectura", "nombre": "Tarjeta de Lectura"},
    ]
    return informe


def con_inspecciones(detalle: dict) -> dict:
    return {
        "data": {
            **detalle,
            "inspeccion_interna": [{"nroinspeccion": 11102}],
            "inspeccion_externa": [{"nroinspeccion": 11109}],
        }
    }


class RehidratacionSyscoTests(unittest.TestCase):
    def test_pendiente_con_inspecciones_no_invoca_llm(self):
        informe = nuevo_informe()
        router = RouterFalso()

        resumenes = rehidratar_informe_desde_sysco(
            informe,
            con_inspecciones({"datos_atencion": {"considerando": "PENDIENTE"}}),
            router,
        )

        self.assertIsNone(resumenes)
        self.assertEqual(0, router.llamadas)
        self.assertIsNone(informe.conclusion)

    def test_pendiente_sin_inspecciones_devuelve_conflicto(self):
        with self.assertRaises(HTTPException) as contexto:
            rehidratar_informe_desde_sysco(
                nuevo_informe(),
                {"data": {"datos_atencion": {"considerando": "PENDIENTE"}}},
                RouterFalso(),
            )

        self.assertEqual(409, contexto.exception.status_code)
        self.assertIn("interna, externa", contexto.exception.detail)

    def test_formato_generado_se_extrae_sin_llm(self):
        texto = """1. Tarjeta de Lecturas: Las lecturas fueron verificadas.

2. De acuerdo con el artículo 88, la facturación es correcta.

En consecuencia, el consumo corresponde a lecturas reales, por lo tanto se declara INFUNDADO."""
        informe = nuevo_informe()
        router = RouterFalso()

        resumenes = rehidratar_informe_desde_sysco(
            informe,
            con_inspecciones({"datos_atencion": {"considerando": texto}}),
            router,
        )

        self.assertEqual(
            {"tarjeta_lectura": "Las lecturas fueron verificadas."},
            resumenes,
        )
        self.assertEqual(0, router.llamadas)
        self.assertEqual("INFUNDADO", informe.veredicto)
        self.assertEqual("completada", informe.estado_evaluacion)
        self.assertEqual("historica_sysco", informe.origen_decision)
        self.assertEqual(
            "De acuerdo con el artículo 88, la facturación es correcta.",
            informe.fundamentacion_normativa,
        )
        self.assertEqual(texto, construir_texto_informe(informe))

    def test_texto_manual_usa_llm_y_recupera_pasos_posteriores(self):
        conclusion = (
            "POR LO TANTO, SE DECLARA INFUNDADO EL RECLAMO Y SE MANTIENE "
            "EL MONTO FACTURADO."
        )
        texto = (
            "SE VERIFICARON LAS INSTALACIONES Y LAS LECTURAS.\n"
            "DE ACUERDO CON EL REGLAMENTO, EL CONSUMO ES REAL.\n"
            f"{conclusion}\n"
            "EL PROCEDIMIENTO CONTINÚA CONFORME A LEY."
        )
        informe = nuevo_informe()
        router = RouterFalso({
            "fundamentacion": "DE ACUERDO CON EL REGLAMENTO, EL CONSUMO ES REAL.",
            "conclusion": conclusion,
            "veredicto": "INFUNDADO",
        })
        datos = con_inspecciones({
            "datos_atencion": {
                "considerando": texto,
                "propuestaeps": "MANTENER EL MONTO FACTURADO",
            },
            "datos_resolucion": {"resuelve": "SE RESUELVE DECLARAR INFUNDADO"},
        })

        resumenes = rehidratar_informe_desde_sysco(informe, datos, router)

        self.assertEqual({}, resumenes)
        self.assertEqual(1, router.llamadas)
        self.assertEqual("INFUNDADO", informe.veredicto)
        self.assertEqual(conclusion, informe.conclusion)
        self.assertEqual("MANTENER EL MONTO FACTURADO", informe.propuesta_conciliacion.propuesta_empresa)
        self.assertEqual("", informe.propuesta_conciliacion.propuesta_reclamante)
        self.assertEqual("SE RESUELVE DECLARAR INFUNDADO", informe.resolucion)

    def test_ultimo_medio_no_se_confunde_con_fundamentacion(self):
        texto = """INFORME N.º 251819-2026-EMAPA-SM

A         : Jefatura
ASUNTO    : RESULTADOS
REF.      : RECLAMO 251819
FECHA     : 19 de septiembre del 2026

Mediante el presente, me dirijo a Usted, para informarle el resultado:

1. Tarjeta de Lecturas: No se encontraron anomalías.

En consecuencia, la facturación es correcta y se declara INFUNDADO."""
        informe = nuevo_informe()

        resumenes = rehidratar_informe_desde_sysco(
            informe,
            con_inspecciones({"datos_atencion": {"considerando": texto}}),
            RouterFalso(),
        )

        self.assertEqual(
            {"tarjeta_lectura": "No se encontraron anomalías."},
            resumenes,
        )
        self.assertIsNone(informe.fundamentacion_normativa)

    def test_rechaza_veredicto_inventado_por_llm(self):
        texto = "EL CONSUMO FUE VERIFICADO, SIN DECLARACIÓN EXPRESA."
        router = RouterFalso({
            "fundamentacion": None,
            "conclusion": texto,
            "veredicto": "INFUNDADO",
        })

        informe = nuevo_informe()
        with self.assertRaises(InformeExistenteNoUtilizable):
            rehidratar_informe_desde_sysco(
                informe,
                con_inspecciones({"datos_atencion": {"considerando": texto}}),
                router,
            )

        self.assertIsNone(informe.conclusion)
        self.assertIsNone(informe.veredicto)
        self.assertIsNone(informe.informe_texto_original)


class RecalculoMediosTests(unittest.IsolatedAsyncioTestCase):
    async def test_recalcula_datos_sin_generar_otro_resumen(self):
        codreclamo = "test-rehidratacion-medios"
        informe_store.eliminar(LlaveCaso("016", "001", codreclamo))
        informe_store.crear_metadata(LlaveCaso("016", "001", codreclamo), "2056")

        class AnalistaFalso:
            def __init__(self, *args, **kwargs):
                pass

            def analizar(self, **kwargs):
                raise AssertionError("No debía regenerarse el resumen con LLM")

            def preprocesar(self, *args, **kwargs):
                return {"categoria": "DOMESTICO"}, [], [(2026, 7)]

        request = BuscarReclamoRequest(
            codsuc="001",
            codreclamo=codreclamo,
            codcliente="2056",
            clasificacion="A1. CONSUMO MEDIDO",
        )
        try:
            with (
                patch(
                    "app.src.application.services.investigacion.investigacion_service."
                    "asegurar_token_emapa",
                    new=AsyncMock(),
                ),
                patch(
                    "app.src.application.services.investigacion.investigacion_service."
                    "PasoAnalisisMedio",
                    AnalistaFalso,
                ),
            ):
                analizados, omitidos = await analizar_medios_en_paralelo(
                    request,
                    [("record_facturacion", "Récord de Facturación")],
                    api=object(),
                    llm_router=object(),
                    resumenes_existentes={
                        "record_facturacion": "Resumen conservado del informe."
                    },
                )

            informe = informe_store.obtener(LlaveCaso("016", "001", codreclamo))
            self.assertEqual(["record_facturacion"], analizados)
            self.assertEqual([], omitidos)
            self.assertEqual("Resumen conservado del informe.", informe.bloques[0].resumen)
            self.assertEqual({"categoria": "DOMESTICO"}, informe.bloques[0].entidad)
            self.assertEqual([(2026, 7)], informe.ventana_meses)
        finally:
            informe_store.eliminar(LlaveCaso("016", "001", codreclamo))


class ReaperturaModalTests(unittest.IsolatedAsyncioTestCase):
    async def test_informe_en_memoria_se_devuelve_sin_rehidratar(self):
        codreclamo = "test-reapertura-modal"
        informe_store.eliminar(LlaveCaso("016", "001", codreclamo))
        informe = informe_store.crear_metadata(
            LlaveCaso("016", "001", codreclamo),
            "2056",
            sesion_id="modal-1",
        )
        informe.medios_probatorios = [
            {"id": "tarjeta_lectura", "nombre": "Tarjeta de Lectura"},
        ]
        informe.veredicto = "INFUNDADO"
        informe.conclusion = "En consecuencia, se declara INFUNDADO."
        informe.agregar_bloque(BloqueMedio(
            medio_id="tarjeta_lectura",
            medio_nombre="Tarjeta de Lectura",
            entidad={"dato": "conservado"},
            resumen="Resumen conservado en memoria.",
        ))
        request = IniciarInvestigacionRequest(
            codreclamo=codreclamo,
            codcliente="2056",
            sesion_id="modal-1",
            datos={
                "data": {
                    "codreclamo": "001",
                    "codcliente": 2056,
                    "codsuc": "001",
                    "datos_atencion": {"considerando": "PENDIENTE"},
                    "inspeccion_interna": [{"nroinspeccion": 11102}],
                    "inspeccion_externa": [{"nroinspeccion": 11109}],
                }
            },
        )

        try:
            with patch(
                "app.src.infrastructure.api_rest.reclamos."
                "rehidratar_informe_desde_sysco",
            ) as rehidratar:
                response = await iniciar_investigacion(
                    request,
                    token="token-prueba",
                    llm_router=RouterFalso(),
                )

            rehidratar.assert_not_called()
            self.assertEqual("existente", response.estado)
            self.assertEqual("INFUNDADO", response.veredicto)
            tarjeta = next(
                medio
                for medio in response.analisis_medios
                if medio.medio_id == "tarjeta_lectura"
            )
            self.assertEqual("ok", tarjeta.fase)
            self.assertEqual(
                "Resumen conservado en memoria.",
                tarjeta.resumen,
            )
            self.assertEqual(
                {"dato": "conservado"},
                tarjeta.datos,
            )
        finally:
            informe_store.eliminar(LlaveCaso("016", "001", codreclamo))


class InformeExistenteSinConclusionTests(unittest.IsolatedAsyncioTestCase):
    def _request(self, codreclamo: str, considerando: str) -> IniciarInvestigacionRequest:
        return IniciarInvestigacionRequest(
            codreclamo=codreclamo,
            codcliente="2056",
            sesion_id="sin-conclusion-1",
            datos={
                "data": {
                    "codreclamo": "001",
                    "codcliente": 2056,
                    "codsuc": "001",
                    "datos_atencion": {"considerando": considerando},
                    "inspeccion_interna": [{"nroinspeccion": 11102}],
                    "inspeccion_externa": [{"nroinspeccion": 11109}],
                }
            },
        )

    async def test_informe_manual_sin_conclusion_se_abre_como_caso_nuevo(self):
        codreclamo = "test-manual-sin-conclusion"
        llave = LlaveCaso("016", "001", codreclamo)
        informe_store.eliminar(llave)
        texto = "SE VERIFICO QUE TIENE UNA UNIDADES DE USO DOMESTICO"
        router = RouterFalso({"fundamentacion": None, "conclusion": "", "veredicto": None})
        try:
            with patch(
                "app.src.infrastructure.api_rest.reclamos.analizar_medios_en_paralelo",
                new=AsyncMock(),
            ) as analizar:
                response = await iniciar_investigacion(
                    self._request(codreclamo, texto),
                    token="token-prueba",
                    llm_router=router,
                )

            analizar.assert_not_called()
            self.assertEqual("creado", response.estado)
            self.assertEqual(1, router.llamadas)
            informe = informe_store.obtener(llave)
            self.assertIsNotNone(informe)
            self.assertIsNone(informe.conclusion)
            self.assertIsNone(informe.veredicto)
            self.assertEqual([], informe.bloques)
        finally:
            informe_store.eliminar(llave)

    async def test_informe_valido_sigue_rehidratando(self):
        codreclamo = "test-manual-con-conclusion"
        llave = LlaveCaso("016", "001", codreclamo)
        informe_store.eliminar(llave)
        texto = "EL CONSUMO ES CORRECTO, POR LO TANTO SE DECLARA INFUNDADO."
        router = RouterFalso({
            "fundamentacion": None,
            "conclusion": texto,
            "veredicto": "INFUNDADO",
        })
        try:
            with patch(
                "app.src.infrastructure.api_rest.reclamos.analizar_medios_en_paralelo",
                new=AsyncMock(),
            ) as analizar:
                response = await iniciar_investigacion(
                    self._request(codreclamo, texto),
                    token="token-prueba",
                    llm_router=router,
                )

            analizar.assert_called_once()
            self.assertEqual("INFUNDADO", response.veredicto)
            self.assertEqual("INFUNDADO", informe_store.obtener(llave).veredicto)
        finally:
            informe_store.eliminar(llave)

    async def test_fallo_del_proveedor_sigue_fallando_sin_informe_fantasma(self):
        codreclamo = "test-proveedor-caido"
        llave = LlaveCaso("016", "001", codreclamo)
        informe_store.eliminar(llave)

        class RouterCaido:
            def generar_json(self, *args, **kwargs):
                raise ConnectionError("proveedor caído")

        try:
            with self.assertRaises(ConnectionError):
                await iniciar_investigacion(
                    self._request(codreclamo, "TEXTO MANUAL CUALQUIERA"),
                    token="token-prueba",
                    llm_router=RouterCaido(),
                )
            self.assertIsNone(informe_store.obtener(llave))
        finally:
            informe_store.eliminar(llave)


class DosEpsMismoCodreclamoTests(unittest.IsolatedAsyncioTestCase):
    """El codreclamo se repite entre EPS: iniciar en una no toca el caso de la otra."""

    EMAPA = Eps(codigo="016", nombre="EMAPA", dominios=("comercial.emapa.test",),
                sysco_api_base_url="https://sysco.emapa.test/backend")
    EMAQ = Eps(codigo="020", nombre="EMAQ", dominios=("comercial.emaq.test",),
               sysco_api_base_url="https://sysco.emaq.test/backend")

    def setUp(self):
        registro_eps.reiniciar_registro(RegistroEps([self.EMAPA, self.EMAQ]))
        self.directorio = tempfile.TemporaryDirectory()
        self.repositorio = SqliteCasoRepository(Path(self.directorio.name) / "casos.db")
        informe_store.configurar_persistencia(self.repositorio)

    def tearDown(self):
        for eps_codigo in ("016", "020"):
            informe_store.eliminar(LlaveCaso(eps_codigo, "001", "691"), descartar=True)
        informe_store.configurar_persistencia(None)
        self.repositorio.cerrar_conexion()
        self.directorio.cleanup()
        registro_eps.reiniciar_registro(None)
        eps_ctx.set(None)

    def _request(self, considerando: str) -> IniciarInvestigacionRequest:
        return IniciarInvestigacionRequest(
            codreclamo="691",
            codcliente="1939",
            sesion_id="sesion-propia",
            datos={
                "data": {
                    "codreclamo": "001",
                    "codcliente": 1939,
                    "codsuc": "001",
                    "datos_atencion": {"considerando": considerando},
                    "inspeccion_interna": [{"nroinspeccion": 1}],
                    "inspeccion_externa": [{"nroinspeccion": 2}],
                }
            },
        )

    def _abrir_caso_ajeno(self, eps_codigo: str) -> InformeAtencion:
        informe = informe_store.crear_metadata(
            LlaveCaso(eps_codigo, "001", "691"), "9999", sesion_id="sesion-ajena",
        )
        informe.conclusion = f"Conclusión de la EPS {eps_codigo}."
        informe.veredicto = "FUNDADO"
        informe_store.persistir_cambios()
        return informe

    def _abiertos_en_sqlite(self) -> dict[str, InformeAtencion]:
        return {informe.eps_codigo: informe for informe in self.repositorio.cargar_abiertos()}

    async def _iniciar_sin_conclusion(self, eps: Eps):
        eps_ctx.set(eps)
        router = RouterFalso({"fundamentacion": None, "conclusion": "", "veredicto": None})
        with patch(
            "app.src.infrastructure.api_rest.reclamos.analizar_medios_en_paralelo",
            new=AsyncMock(),
        ) as analizar:
            response = await iniciar_investigacion(
                self._request("SE VERIFICO QUE TIENE UNA UNIDADES DE USO DOMESTICO"),
                token="token-prueba",
                llm_router=router,
            )
        analizar.assert_not_called()
        return response

    async def _verificar_sentido(self, eps_propia: Eps, eps_ajena: Eps):
        ajeno = self._abrir_caso_ajeno(eps_ajena.codigo)
        huella_ajena = informe_store._huella(ajeno)

        response = await self._iniciar_sin_conclusion(eps_propia)

        self.assertEqual("creado", response.estado)
        propio = informe_store.obtener(LlaveCaso(eps_propia.codigo, "001", "691"))
        self.assertIsNotNone(propio)
        self.assertIsNot(propio, ajeno)
        self.assertIsNone(propio.conclusion)
        self.assertEqual("sesion-propia", propio.sesion_id)
        self.assertIs(ajeno, informe_store.obtener(LlaveCaso(eps_ajena.codigo, "001", "691")))
        self.assertEqual(huella_ajena, informe_store._huella(ajeno))
        self.assertEqual("sesion-ajena", ajeno.sesion_id)
        self.assertEqual(
            f"Conclusión de la EPS {eps_ajena.codigo}.",
            self._abiertos_en_sqlite()[eps_ajena.codigo].conclusion,
        )
        self.assertIsNone(self._abiertos_en_sqlite()[eps_propia.codigo].conclusion)

    async def test_emapa_sin_conclusion_no_toca_el_caso_abierto_de_emaq(self):
        await self._verificar_sentido(self.EMAPA, self.EMAQ)

    async def test_emaq_sin_conclusion_no_toca_el_caso_abierto_de_emapa(self):
        await self._verificar_sentido(self.EMAQ, self.EMAPA)

    async def test_fallo_del_proveedor_no_borra_el_caso_de_la_otra_eps(self):
        ajeno = self._abrir_caso_ajeno("020")
        eps_ctx.set(self.EMAPA)

        class RouterCaido:
            def generar_json(self, *args, **kwargs):
                raise ConnectionError("proveedor caído")

        with self.assertRaises(ConnectionError):
            await iniciar_investigacion(
                self._request("TEXTO MANUAL"), token="token-prueba", llm_router=RouterCaido(),
            )

        self.assertIsNone(informe_store.obtener(LlaveCaso("016", "001", "691")))
        self.assertIs(ajeno, informe_store.obtener(LlaveCaso("020", "001", "691")))
        self.assertEqual(["020"], list(self._abiertos_en_sqlite()))


if __name__ == "__main__":
    unittest.main()
