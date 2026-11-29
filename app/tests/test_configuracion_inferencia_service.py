"""Casos de aplicación con puertos en memoria; no usan red, SQLite ni cifrado real."""

import unittest
from dataclasses import asdict, replace
from threading import Lock

from app.src.application.ports.configuracion_inferencia_port import ConflictoConfiguracionInferencia
from app.src.application.services.llm.configuracion_inferencia_service import (
    AdministracionInferenciaNoPermitida,
    ConfiguracionInferenciaNoDefinida,
    ConfiguracionInferenciaService,
)


class RepositorioMemoria:
    def __init__(self):
        self.actual = None
        self.lecturas = 0
        self.antes_de_guardar = None
        self._lock = Lock()

    def obtener(self):
        self.lecturas += 1
        return self.actual

    def guardar(self, configuracion, *, version_esperada):
        if self.antes_de_guardar:
            self.antes_de_guardar()
        with self._lock:
            if (self.actual.version if self.actual else 0) != version_esperada:
                raise ConflictoConfiguracionInferencia("Otra publicación ganó la carrera.")
            if configuracion.version != version_esperada + 1:
                raise ValueError("Versión nueva incorrecta.")
            self.actual = configuracion


class CifradoPrueba:
    """Doble de prueba: los valores se resuelven por diccionario, no es criptografía."""

    def __init__(self):
        self.secretos = {}
        self.cifrados = []
        self.descifrados = []

    def cifrar(self, secreto):
        token = f"cifrado-prueba-{len(self.cifrados) + 1}"
        self.secretos[token] = secreto
        self.cifrados.append(secreto)
        return token

    def descifrar(self, texto_cifrado):
        self.descifrados.append(texto_cifrado)
        return self.secretos[texto_cifrado]


class CatalogoPrueba:
    def __init__(self):
        self.consultas = []
        self.modelos = {
            "openrouter": {"modelo-or", "modelo-or-2"},
            "groq": {"modelo-groq"},
            "local": {"modelo-local"},
        }

    def validar_seleccion(self, proveedor, modelo):
        self.consultas.append((proveedor, modelo))
        if proveedor not in self.modelos or modelo not in self.modelos[proveedor]:
            raise ValueError("Proveedor o modelo no disponible.")


class ConfiguracionInferenciaServiceTests(unittest.TestCase):
    def setUp(self):
        self.repo = RepositorioMemoria()
        self.cifrado = CifradoPrueba()
        self.catalogo = CatalogoPrueba()
        self.servicio = ConfiguracionInferenciaService(self.repo, self.cifrado, self.catalogo)

    def publicar(self, **cambios):
        datos = {
            "proveedor": "openrouter",
            "modelo": "modelo-or",
            "api_key": "key-ficticia-uno",
            "version_esperada": 0,
            "actualizado_por": "admin-1",
            "permisos": frozenset({"administrar_inferencia"}),
        }
        return self.servicio.publicar(**(datos | cambios))

    def test_publicar_cifra_y_la_respuesta_no_contiene_credenciales(self):
        respuesta = self.publicar()
        self.assertEqual(self.repo.actual.version, 1)
        self.assertNotEqual(self.repo.actual.api_key_cifrada, "key-ficticia-uno")
        self.assertEqual(self.cifrado.cifrados, ["key-ficticia-uno"])
        self.assertEqual(self.cifrado.descifrados, [])
        self.assertEqual(respuesta.actualizado_por, "admin-1")
        self.assertEqual(respuesta.actualizado_en.utcoffset().total_seconds(), 0)
        self.assertTrue(respuesta.credencial_configurada)
        self.assertNotIn("api_key", asdict(respuesta))
        self.assertNotIn("api_key_cifrada", asdict(respuesta))

    def test_sin_permiso_se_rechaza_antes_de_leer_o_cifrar(self):
        with self.assertRaises(AdministracionInferenciaNoPermitida):
            self.publicar(permisos=frozenset())
        self.assertEqual(self.repo.lecturas, 0)
        self.assertEqual(self.catalogo.consultas, [])
        self.assertEqual(self.cifrado.cifrados, [])
        self.assertIsNone(self.repo.actual)

    def test_mismo_proveedor_conserva_clave_al_cambiar_modelo(self):
        self.publicar()
        cifrada = self.repo.actual.api_key_cifrada
        respuesta = self.publicar(modelo="modelo-or-2", api_key=None, version_esperada=1)
        self.assertEqual(respuesta.modelo, "modelo-or-2")
        self.assertEqual(respuesta.version, 2)
        self.assertEqual(self.repo.actual.api_key_cifrada, cifrada)
        self.assertEqual(len(self.cifrado.cifrados), 1)

    def test_otro_proveedor_no_hereda_la_clave_del_anterior(self):
        self.publicar()
        anterior = self.repo.actual
        with self.assertRaises(ValueError):
            self.publicar(proveedor="groq", modelo="modelo-groq", api_key=None, version_esperada=1)
        self.assertIs(self.repo.actual, anterior)
        self.publicar(proveedor="groq", modelo="modelo-groq", api_key="key-dos", version_esperada=1)
        self.assertEqual(self.servicio.obtener_para_inferencia().api_key, "key-dos")

    def test_proxy_se_publica_sin_intervenir_en_catalogo_ni_credenciales(self):
        respuesta = self.publicar(proveedor="proxy", modelo=None, api_key=None)
        efectiva = self.servicio.obtener_para_inferencia()
        self.assertFalse(respuesta.credencial_configurada)
        self.assertTrue(efectiva.configuracion.es_proxy)
        self.assertIsNone(efectiva.api_key)
        self.assertEqual(self.catalogo.consultas, [])
        self.assertEqual(self.cifrado.cifrados, [])
        self.assertEqual(self.cifrado.descifrados, [])

    def test_cambiar_a_proxy_elimina_la_credencial_de_la_seleccion_activa(self):
        self.publicar()
        self.publicar(proveedor="proxy", modelo=None, api_key=None, version_esperada=1)
        self.assertIsNone(self.repo.actual.api_key_cifrada)
        self.assertIsNone(self.servicio.obtener_para_inferencia().api_key)

    def test_local_utiliza_modelo_sin_cifrar_credenciales(self):
        self.publicar(proveedor="local", modelo="modelo-local", api_key=None)
        efectiva = self.servicio.obtener_para_inferencia()
        self.assertTrue(efectiva.configuracion.es_local)
        self.assertEqual(efectiva.configuracion.modelo, "modelo-local")
        self.assertIsNone(efectiva.api_key)
        self.assertEqual(self.cifrado.cifrados, [])

    def test_configuracion_invalida_no_se_publica(self):
        self.publicar()
        anterior = self.repo.actual
        for cambios in (
            {"proveedor": "inexistente"},
            {"modelo": "modelo-inexistente"},
            {"api_key": ""}, {"api_key": " "},
            {"proveedor": "proxy", "modelo": None},
            {"proveedor": "proxy", "modelo": "modelo-or", "api_key": None},
            {"proveedor": "local", "modelo": "modelo-local"},
            {"actualizado_por": ""},
        ):
            with self.subTest(cambios=cambios), self.assertRaises(ValueError):
                self.publicar(version_esperada=1, **cambios)
            self.assertIs(self.repo.actual, anterior)

    def test_no_hay_seleccion_implicita_si_la_base_esta_vacia(self):
        for operacion in (self.servicio.consultar, self.servicio.obtener_para_inferencia):
            with self.subTest(operacion=operacion.__name__), self.assertRaises(ConfiguracionInferenciaNoDefinida):
                operacion()
        self.assertEqual(self.cifrado.descifrados, [])

    def test_primera_publicacion_externa_exige_credencial(self):
        with self.assertRaises(ValueError):
            self.publicar(api_key=None)
        self.assertIsNone(self.repo.actual)

    def test_version_obsoleta_no_sobrescribe_otra_publicacion(self):
        self.publicar()
        anterior = self.repo.actual
        with self.assertRaises(ConflictoConfiguracionInferencia):
            self.publicar()
        self.assertIs(self.repo.actual, anterior)
        self.assertEqual(len(self.cifrado.cifrados), 1)

    def test_conflicto_entre_lectura_y_guardado_se_propaga(self):
        self.publicar()
        ganadora = replace(self.repo.actual, version=2, actualizado_por="admin-2")
        self.repo.antes_de_guardar = lambda: setattr(self.repo, "actual", ganadora)
        with self.assertRaises(ConflictoConfiguracionInferencia):
            self.publicar(modelo="modelo-or-2", api_key=None, version_esperada=1)
        self.assertIs(self.repo.actual, ganadora)

    def test_version_esperada_debe_ser_entero_no_negativo(self):
        for version in (-1, True, "0"):
            with self.subTest(version=version), self.assertRaises(ValueError):
                self.publicar(version_esperada=version)
        self.assertEqual(self.repo.lecturas, 0)

    def test_dos_sesiones_ven_el_cambio_sin_alterar_la_operacion_anterior(self):
        self.publicar()
        sesion_dos = ConfiguracionInferenciaService(self.repo, self.cifrado, self.catalogo)
        anterior = sesion_dos.obtener_para_inferencia()
        self.publicar(modelo="modelo-or-2", api_key="key-dos", version_esperada=1)
        nueva = sesion_dos.obtener_para_inferencia()
        self.assertEqual((anterior.configuracion.version, anterior.api_key), (1, "key-ficticia-uno"))
        self.assertEqual((nueva.configuracion.version, nueva.api_key), (2, "key-dos"))
        self.assertEqual(nueva.configuracion.modelo, "modelo-or-2")

    def test_consulta_publica_no_descifra_y_cada_operacion_lee_una_vez(self):
        self.publicar()
        lecturas = self.repo.lecturas
        self.servicio.consultar()
        self.assertEqual(self.repo.lecturas, lecturas + 1)
        self.assertEqual(self.cifrado.descifrados, [])
        efectiva = self.servicio.obtener_para_inferencia()
        self.assertEqual(self.repo.lecturas, lecturas + 2)
        self.assertNotIn(efectiva.api_key, repr(efectiva))

    def test_credencial_por_proveedor_lee_una_vez_y_no_descifra_para_otros(self):
        self.publicar()
        lecturas = self.repo.lecturas
        self.assertIsNone(self.servicio.obtener_credencial_proveedor("groq"))
        self.assertEqual(self.repo.lecturas, lecturas + 1)
        self.assertEqual(self.cifrado.descifrados, [])
        self.assertEqual(self.servicio.obtener_credencial_proveedor("openrouter"), "key-ficticia-uno")
        self.assertEqual(self.repo.lecturas, lecturas + 2)
        self.assertEqual(len(self.cifrado.descifrados), 1)

    def test_otro_proveedor_se_puede_consultar_aunque_falle_el_descifrado_activo(self):
        self.publicar()
        self.cifrado.secretos.clear()
        self.assertIsNone(self.servicio.obtener_credencial_proveedor("local"))
        self.assertIsNone(self.servicio.obtener_credencial_proveedor("proxy"))
        with self.assertRaises(KeyError):
            self.servicio.obtener_credencial_proveedor("openrouter")

    def test_un_error_de_descifrado_no_busca_otras_credenciales(self):
        self.publicar()
        self.cifrado.secretos.clear()
        with self.assertRaises(KeyError):
            self.servicio.obtener_para_inferencia()
        self.assertEqual(len(self.cifrado.descifrados), 1)


if __name__ == "__main__":
    unittest.main()
