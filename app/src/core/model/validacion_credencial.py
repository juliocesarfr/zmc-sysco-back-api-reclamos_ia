"""Resultado de comprobar una credencial con un proveedor de inferencia.

No contiene claves, respuestas HTTP ni detalles originales del proveedor.
Describe una comprobación puntual; no forma parte de la configuración
publicada ni garantiza que una credencial siga siendo válida en el futuro.
"""

from dataclasses import dataclass
from enum import Enum


class EstadoValidacionCredencial(str, Enum):
    """Distingue un rechazo confirmado de una comprobación inconclusa."""

    VALIDA = "valida"
    RECHAZADA = "rechazada"
    PERMISOS_INSUFICIENTES = "permisos_insuficientes"
    NO_COMPROBADA = "no_comprobada"


class AlcanceValidacionCredencial(str, Enum):
    """Qué se intentó comprobar; solo VALIDA confirma ese alcance.

    AUTENTICACION comprueba que el proveedor reconoce la credencial.
    ACCESO_SERVICIO comprueba además el acceso al servicio y recurso
    configurados. Ninguno garantiza saldo o acceso a cualquier modelo.
    """

    AUTENTICACION = "autenticacion"
    ACCESO_SERVICIO = "acceso_servicio"


@dataclass(frozen=True)
class ResultadoValidacionCredencial:
    """Resultado común a las distintas estrategias de validación.

    mensaje es un texto seguro preparado por la integración, nunca el cuerpo
    crudo de una respuesta externa. Los detalles técnicos se registran fuera
    del dominio, con la redacción de secretos correspondiente.

    NO_COMPROBADA también representa proveedores sin un mecanismo apropiado
    de verificación. La política para publicar una configuración corresponde
    a aplicación, no se deduce de este objeto ni de un listado de modelos.
    """

    proveedor: str
    estado: EstadoValidacionCredencial
    alcance: AlcanceValidacionCredencial
    mensaje: str

    def __post_init__(self) -> None:
        if not isinstance(self.proveedor, str) or not self.proveedor.strip():
            raise ValueError("El proveedor de la validación es obligatorio.")
        object.__setattr__(self, "proveedor", self.proveedor.strip().lower())
        if not isinstance(self.estado, EstadoValidacionCredencial):
            raise ValueError("El estado de validación debe ser un EstadoValidacionCredencial.")
        if not isinstance(self.alcance, AlcanceValidacionCredencial):
            raise ValueError("El alcance de validación debe ser un AlcanceValidacionCredencial.")
        if not isinstance(self.mensaje, str) or not self.mensaje.strip():
            raise ValueError("El mensaje de validación debe ser un texto no vacío.")
        object.__setattr__(self, "mensaje", self.mensaje.strip())

    @property
    def es_valida(self) -> bool:
        """La comprobación fue satisfactoria para el alcance indicado."""
        return self.estado is EstadoValidacionCredencial.VALIDA
