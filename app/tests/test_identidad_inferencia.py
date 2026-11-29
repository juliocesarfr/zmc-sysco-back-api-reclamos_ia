"""Identidad SYSCO y autorización exacta empresa:codusu, sin red."""

import unittest
from unittest.mock import patch

from pydantic import ValidationError

from app.src.infrastructure.api_rest.permisos import resolver_permisos_inferencia
from app.src.infrastructure.api_rest.sesion import identidad_del_token_verificado
from app.src.infrastructure.config.settings import Settings, settings
from app.tests.test_api_inferencia import token_prueba


class IdentidadInferenciaTests(unittest.TestCase):
    def test_sub_compartido_no_identifica_la_cuenta(self):
        for usuario in ("JUANPI", "CESAR"):
            with self.subTest(usuario=usuario):
                self.assertEqual(
                    identidad_del_token_verificado(token_prueba(usuario)),
                    ("001", usuario),
                )

    def test_identidad_conserva_ceros_y_mayusculas(self):
        self.assertEqual(
            identidad_del_token_verificado(token_prueba(" JUANPI ", codemp=" 001 ")),
            ("001", "JUANPI"),
        )
        self.assertEqual(
            identidad_del_token_verificado(token_prueba("juanpi", codemp="01")),
            ("01", "juanpi"),
        )

    def test_no_se_aceptan_codigos_ambiguos_ni_fallback_de_identidad(self):
        self.assertEqual(
            identidad_del_token_verificado(token_prueba(codemp=None, codusu=None, sub="JUANPI", jti="JUANPI")),
            (None, None),
        )
        self.assertEqual(identidad_del_token_verificado("no-es-jwt"), (None, None))
        self.assertEqual(
            identidad_del_token_verificado(token_prueba("JUANPI:otro")),
            ("001", None),
        )

    def test_solo_coincide_la_cuenta_exacta_autorizada(self):
        with patch.object(settings, "emapa_verificar_sesion", True), \
                patch.object(settings, "yumi_inferencia_administradores", "001:JUANPI"):
            self.assertEqual(resolver_permisos_inferencia("001", "JUANPI"), {"administrar_inferencia"})
            for empresa, usuario in (
                ("001", "CESAR"), ("002", "JUANPI"), ("001", "juanpi"),
                ("01", "JUANPI"), (None, "JUANPI"), ("001", None),
            ):
                with self.subTest(empresa=empresa, usuario=usuario):
                    self.assertEqual(resolver_permisos_inferencia(empresa, usuario), frozenset())

    def test_lista_vacia_deniega_y_valor_predeterminado_no_autoriza_cuentas(self):
        self.assertEqual(Settings.model_fields["yumi_inferencia_administradores"].default, "")
        with patch.object(settings, "emapa_verificar_sesion", True), \
                patch.object(settings, "yumi_inferencia_administradores", ""):
            self.assertEqual(resolver_permisos_inferencia("001", "JUANPI"), frozenset())

    def test_no_se_autoriza_si_sysco_no_valida_el_token(self):
        with patch.object(settings, "emapa_verificar_sesion", False), \
                patch.object(settings, "yumi_inferencia_administradores", "001:JUANPI"):
            self.assertEqual(resolver_permisos_inferencia("001", "JUANPI"), frozenset())

    def test_configuracion_normaliza_formato_sin_cambiar_codigos(self):
        config = Settings(
            _env_file=None,
            yumi_inferencia_administradores=" 001 : JUANPI , 002:CESAR,001:JUANPI ",
        )
        self.assertEqual(config.yumi_inferencia_administradores, "001:JUANPI,002:CESAR")

    def test_configuracion_invalida_falla_en_vez_de_ampliar_permisos(self):
        for valor in ("JUANPI", "001:", ":JUANPI", "001:JUANPI:otro", "001:JUANPI,"):
            with self.subTest(valor=valor), self.assertRaises(ValidationError):
                Settings(_env_file=None, yumi_inferencia_administradores=valor)


if __name__ == "__main__":
    unittest.main()
