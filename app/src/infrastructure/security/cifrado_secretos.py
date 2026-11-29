"""Cifrado autenticado de API keys con una clave externa a SQLite."""

from cryptography.fernet import Fernet, InvalidToken


class CifradoSecretosNoDisponible(RuntimeError):
    """No existe una clave válida para proteger o recuperar credenciales."""


class CifradoSecretos:
    def __init__(self, clave: str):
        self._fernet = None
        if clave.strip():
            try:
                self._fernet = Fernet(clave.strip().encode("ascii"))
            except (ValueError, UnicodeError):
                raise CifradoSecretosNoDisponible(
                    "YUMI_INFERENCIA_CLAVE_CIFRADO no contiene una clave Fernet válida.",
                ) from None

    def _obtener_fernet(self) -> Fernet:
        if self._fernet is None:
            raise CifradoSecretosNoDisponible(
                "Configura YUMI_INFERENCIA_CLAVE_CIFRADO para utilizar proveedores con API key.",
            )
        return self._fernet

    def cifrar(self, secreto: str) -> str:
        return self._obtener_fernet().encrypt(secreto.encode("utf-8")).decode("ascii")

    def descifrar(self, texto_cifrado: str) -> str:
        fernet = self._obtener_fernet()
        try:
            return fernet.decrypt(texto_cifrado.encode("ascii")).decode("utf-8")
        except (InvalidToken, UnicodeError):
            raise CifradoSecretosNoDisponible(
                "No se pudo recuperar la credencial de inferencia con la clave configurada.",
            ) from None
