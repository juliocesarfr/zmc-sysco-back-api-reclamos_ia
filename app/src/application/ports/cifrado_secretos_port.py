"""Protección de credenciales; la implementación criptográfica vive fuera."""

from typing import Protocol


class PuertoCifradoSecretos(Protocol):
    def cifrar(self, secreto: str) -> str:
        """Devuelve el texto cifrado que se puede persistir."""
        ...

    def descifrar(self, texto_cifrado: str) -> str:
        """Recupera el secreto; debe fallar si no puede verificar/descifrar."""
        ...
