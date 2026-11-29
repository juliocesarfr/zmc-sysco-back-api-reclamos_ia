"""Contrato de validación independiente del catálogo y de los protocolos HTTP."""

from collections.abc import Mapping
from typing import Protocol

from app.src.core.model.validacion_credencial import ResultadoValidacionCredencial


class PuertoValidacionCredencial(Protocol):
    def normalizar_parametros(
        self, *, proveedor: str, parametros_proveedor: Mapping[str, str],
    ) -> Mapping[str, str]:
        """Comprueba las opciones NO secretas admitidas por la integración.

        Sin red: rechaza proveedores desconocidos, campos no admitidos y datos
        obligatorios ausentes con ValueError, sin incluir sus valores. Puede
        completar opciones predeterminadas no secretas, pero nunca recuperar
        claves ni identificadores de cuenta desde variables de entorno.
        La credencial se entrega exclusivamente a validar mediante api_key.
        """
        ...

    def validar(
        self, *, proveedor: str, api_key: str,
        parametros_proveedor: Mapping[str, str],
    ) -> ResultadoValidacionCredencial:
        """Ejecuta la estrategia correspondiente al proveedor y tipo de token.

        No necesita un modelo ni consulta el catálogo para inferir validez.
        No guarda ni activa configuraciones, ni genera inferencias de pago
        automáticamente. Si no hay una comprobación apropiada, o falla por
        red/límites/disponibilidad, devuelve NO_COMPROBADA; no RECHAZADA.
        Distingue autenticación de acceso al servicio según lo comprobado.
        Los mensajes son seguros; las respuestas crudas y credenciales nunca
        se devuelven ni se incluyen en excepciones. Los detalles de diagnóstico
        corresponden a infraestructura con redacción de secretos.
        """
        ...
