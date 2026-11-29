"""Las claves se recuperan solo con la misma clave de cifrado estable."""

import unittest

from cryptography.fernet import Fernet

from app.src.infrastructure.security.cifrado_secretos import CifradoSecretos, CifradoSecretosNoDisponible


class CifradoInferenciaTests(unittest.TestCase):
    def test_cifrado_autenticado_y_reinicio_con_misma_clave(self):
        clave = Fernet.generate_key().decode()
        uno = CifradoSecretos(clave)
        token = uno.cifrar("api-key-ficticia")
        self.assertNotIn("api-key-ficticia", token)
        self.assertNotEqual(token, uno.cifrar("api-key-ficticia"))
        self.assertEqual(CifradoSecretos(clave).descifrar(token), "api-key-ficticia")

    def test_clave_distinta_o_token_alterado_se_rechazan(self):
        uno = CifradoSecretos(Fernet.generate_key().decode())
        otro = CifradoSecretos(Fernet.generate_key().decode())
        token = uno.cifrar("api-key-ficticia")
        for servicio, valor in ((otro, token), (uno, token[:-8] + "xxxxxxxx"), (uno, "ilegible")):
            with self.subTest(valor=valor), self.assertRaises(CifradoSecretosNoDisponible):
                servicio.descifrar(valor)

    def test_sin_clave_no_existe_fallback(self):
        servicio = CifradoSecretos("")
        for operacion in (servicio.cifrar, servicio.descifrar):
            with self.subTest(operacion=operacion.__name__), self.assertRaises(CifradoSecretosNoDisponible):
                operacion("clave-ficticia")

    def test_configuracion_de_cifrado_invalida_se_rechaza(self):
        with self.assertRaises(CifradoSecretosNoDisponible):
            CifradoSecretos("no-es-una-clave-fernet")


if __name__ == "__main__":
    unittest.main()
