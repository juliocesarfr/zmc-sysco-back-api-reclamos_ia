"""Almacén del InformeAtencion, indexado por la llave del caso (EPS, sucursal, reclamo).

El informe se crea al buscar el reclamo (metadatos) y se va llenando con un
BloqueMedio por cada medio probatorio analizado.

La memoria del proceso sigue siendo la fuente de trabajo, pero si se configura
un repositorio (``configurar_persistencia``) cada cambio se sincroniza con él y,
al arrancar, se recuperan las atenciones que quedaron abiertas. Hay dos vías de
sincronización:

- los métodos de este store guardan al terminar su cambio;
- ``persistir_cambios`` guarda los informes que los pasos modificaron
  directamente; lo invoca el middleware al terminar cada petición HTTP.

Solo se escribe cuando la huella del informe cambió. Un fallo de la base de
datos se registra en el log pero no interrumpe la atención: el siguiente
intento vuelve a guardar el estado completo.
"""

import hashlib
import json
import logging
import threading
import shutil
from dataclasses import asdict
from pathlib import Path
from datetime import datetime
from typing import NamedTuple

from fastapi import HTTPException

from app.src.application.ports.caso_repository_port import PuertoRepositorioCasos
from app.src.application.services.informe.artefactos import (
    ORIGEN_ANALISTA, marcar_origen, tipo_resumen,
)
from app.src.application.services.informe.hechos import asegurar_ids_hechos, asignar_ids_bloque
from app.src.core.model.caso import LlaveCaso
from app.src.core.model.informe_atencion import InformeAtencion, BloqueMedio
from app.src.core.model.reclamo import Reclamo
from app.src.infrastructure.config.registro_eps import eps_del_caso
from app.src.application.services.informe.regimen_consumo import actualizar_regimen_consumo
from app.src.core.model.conciliacion import Conciliacion

logger = logging.getLogger("services.informe_store")

# Orden fijo de los bloques del informe: el mismo en que el asistente analizaba
# los medios uno tras otro (MEDIOS_PROBATORIOS del front) y, al final, el
# informe técnico operacional, que se sube después. Los medios se analizan en
# paralelo y terminan en cualquier orden; sin este orden fijo, la lista de
# hechos y de resúmenes que reciben la fundamentación y el dictamen cambiaría
# de una corrida a otra.
ORDEN_MEDIOS = (
    "inspeccion_externa", "inspeccion_interna", "record_facturacion",
    "tarjeta_lectura", "corte_reapertura", "saldo_detalle", "saldo_actual",
    "tecnico_operacional",
)


def ordenar_bloques(bloques: list[BloqueMedio]) -> list[BloqueMedio]:
    """Ordena por ORDEN_MEDIOS; un medio desconocido va al final, en el orden
    en que llegó (sort estable)."""
    posicion = {m: i for i, m in enumerate(ORDEN_MEDIOS)}
    return sorted(bloques, key=lambda b: posicion.get(b.medio_id, len(ORDEN_MEDIOS)))


ASUNTO_INFORME = "RESULTADOS DE LA EVALUACIÓN DE RECLAMO PRESENTADO"


class ReclamoEnAtencionError(Exception):
    """El reclamo ya tiene un informe en curso abierto por otra sesión
    (sesion_id distinto). Se lanza al buscar un reclamo que otra pestaña ya
    está atendiendo, para no pisar su avance."""

    def __init__(self, codreclamo: str):
        self.codreclamo = codreclamo
        super().__init__(
            f"El reclamo {codreclamo} ya se está atendiendo en otra ventana."
        )


class CasoAmbiguoError(HTTPException):
    """El reclamo existe en más de una sucursal de la EPS y la petición no dijo cuál."""

    def __init__(self, codreclamo: str, sucursales: list[str]):
        super().__init__(
            status_code=409,
            detail=(
                f"El reclamo {codreclamo} está en atención en más de una sucursal "
                f"({', '.join(sucursales)}). Indica la sucursal (codsuc)."
            ),
        )


class TokenGuardado(NamedTuple):
    eps_codigo: str
    token: str


class InformeAtencionStore:

    def __init__(self):
        self._data: dict[LlaveCaso, InformeAtencion] = {}
        # Token de EMAPA con el que se buscó cada reclamo. Se guarda al buscar
        # el reclamo y se reutiliza en los demás pasos (investigación) de ese
        # mismo caso, junto con la EPS a la que pertenece ese token.
        self._tokens: dict[LlaveCaso, TokenGuardado] = {}
        self._lock = threading.Lock()
        # Persistencia opcional (sin repositorio, el store funciona solo en
        # memoria, como en las pruebas). _huellas evita reescribir un informe
        # que no cambió desde la última vez que se guardó.
        self._repo: PuertoRepositorioCasos | None = None
        self._huellas: dict[LlaveCaso, str] = {}

    # ------------------------------------------------------------------ #
    # Persistencia
    # ------------------------------------------------------------------ #
    def configurar_persistencia(self, repo: PuertoRepositorioCasos | None) -> int:
        """Activa (o desactiva con None) la persistencia y carga en memoria
        las atenciones abiertas. Devuelve cuántas se recuperaron."""
        with self._lock:
            self._repo = repo
            self._huellas.clear()
            if repo is None:
                return 0
            recuperados = repo.cargar_abiertos()
            for informe in recuperados:
                actualizar_regimen_consumo(informe)
                self._data[informe.llave] = informe
                self._huellas[informe.llave] = self._huella(informe)
        logger.info("[INFORME_STORE] Persistencia activa; atenciones recuperadas=%d", len(recuperados))
        return len(recuperados)

    @staticmethod
    def _huella(informe: InformeAtencion) -> str:
        contenido = json.dumps(asdict(informe), ensure_ascii=False, sort_keys=True, default=str)
        return hashlib.sha256(contenido.encode("utf-8")).hexdigest()

    def _persistir_locked(self, informe: InformeAtencion) -> None:
        if self._repo is None:
            return
        asegurar_ids_hechos(informe)
        huella = self._huella(informe)
        if self._huellas.get(informe.llave) == huella:
            return
        try:
            self._repo.guardar(informe)
        except Exception:  # noqa: BLE001
            logger.exception("[INFORME_STORE] No se pudo persistir el reclamo %s", informe.reclamo)
            return
        self._huellas[informe.llave] = huella

    def persistir_cambios(self) -> None:
        """Guarda los informes que cambiaron desde la última sincronización."""
        if self._repo is None:
            return
        with self._lock:
            for informe in list(self._data.values()):
                self._persistir_locked(informe)

    def _nuevo_informe(
        self,
        llave: LlaveCaso,
        suministro: str,
        datos_reclamo: Reclamo | None = None,
        creado_por: str | None = None,
    ) -> InformeAtencion:
        eps = eps_del_caso(llave.eps_codigo)
        sufijo_sigla = f"-{eps.sigla_informe}" if eps.sigla_informe else ""
        return InformeAtencion(
            numero=f"{llave.codreclamo}-{datetime.now():%Y}{sufijo_sigla}",
            fecha=datetime.now(),
            asunto=ASUNTO_INFORME,
            reclamo=llave.codreclamo,
            eps_codigo=llave.eps_codigo,
            codsuc=llave.codsuc,
            suministro=suministro,
            destinatario=eps.cargo_destinatario or eps.destinatario,
            datos_reclamo=datos_reclamo,
            creado_por=creado_por,
        )

    def crear_metadata(
        self,
        llave: LlaveCaso,
        suministro: str,
        datos_reclamo: Reclamo | None = None,
        sesion_id: str | None = None,
        creado_por: str | None = None,
    ) -> InformeAtencion:
        """Crea el informe con solo sus metadatos, o si ya existe uno en
        curso para este reclamo:

        - Si lo abrió la MISMA sesión (mismo ``sesion_id``, o la existente
          todavía no tenía dueño registrado), se refresca la metadata sin
          perder el avance ya hecho (bloques, objetivos, conclusión). Esto
          es lo que pasa si el frontend recarga o vuelve a buscar el mismo
          reclamo en la misma pestaña.
        - Si lo abrió OTRA sesión (``sesion_id`` distinto), se rechaza con
          ``ReclamoEnAtencionError`` para no pisar el trabajo en curso de
          esa otra ventana.
        """
        with self._lock:
            existente = self._data.get(llave)
            if existente is not None:
                if existente.sesion_id and sesion_id and existente.sesion_id != sesion_id:
                    raise ReclamoEnAtencionError(llave.codreclamo)
                existente.suministro = suministro
                existente.datos_reclamo = datos_reclamo
                if sesion_id:
                    existente.sesion_id = sesion_id
                logger.info(
                    "[INFORME_STORE] Reclamo %s ya en curso; se refresca metadata "
                    "sin perder avance (bloques=%d)",
                    llave.codreclamo, len(existente.bloques),
                )
                self._persistir_locked(existente)
                return existente

            informe = self._nuevo_informe(
                llave, suministro, datos_reclamo, creado_por,
            )
            informe.sesion_id = sesion_id
            self._data[llave] = informe
            logger.info("[INFORME_STORE] Metadatos creados para reclamo %s", llave.codreclamo)
            self._persistir_locked(informe)
            return informe

    def obtener(self, llave: LlaveCaso) -> InformeAtencion | None:
        return self._data.get(llave)

    def buscar_llaves(self, eps_codigo: str, codreclamo: str) -> list[LlaveCaso]:
        """Casos abiertos de la EPS con ese reclamo, uno por sucursal."""
        with self._lock:
            return sorted(
                llave for llave in self._data
                if llave.eps_codigo == eps_codigo and llave.codreclamo == codreclamo
            )

    def resolver_llave(self, eps_codigo: str, codreclamo: str, codsuc: str | None = None) -> LlaveCaso:
        """Llave del caso de la petición. Con ``codsuc`` es directa; sin él se
        busca por (EPS, reclamo): uno solo se usa, varios piden indicar la
        sucursal y ninguno devuelve una llave sin sucursal que no existe, para
        que quien llame responda 404."""
        if codsuc:
            return LlaveCaso(eps_codigo, codsuc, codreclamo)
        logger.info(
            "[INFORME_STORE] Petición sin codsuc para el reclamo %s (EPS %s): se busca por EPS y reclamo; "
            "respaldo para el frontend anterior.", codreclamo, eps_codigo,
        )
        llaves = self.buscar_llaves(eps_codigo, codreclamo)
        if len(llaves) > 1:
            raise CasoAmbiguoError(codreclamo, [llave.codsuc for llave in llaves])
        return llaves[0] if llaves else LlaveCaso(eps_codigo, "", codreclamo)

    @staticmethod
    def _invalidar_decision_locked(informe: InformeAtencion, motivo: str) -> None:
        tenia_resultado = bool(
            informe.veredicto or informe.conclusion
            or informe.propuesta_conciliacion or informe.resolucion
        )
        if tenia_resultado:
            informe.historial_decisiones.append({
                "fecha": datetime.now().isoformat(),
                "veredicto": informe.veredicto,
                "conclusion": informe.conclusion,
                "estado_evaluacion": informe.estado_evaluacion,
                "origen_decision": informe.origen_decision,
                "propuesta_conciliacion": (
                    asdict(informe.propuesta_conciliacion)
                    if informe.propuesta_conciliacion else None
                ),
                "resolucion": informe.resolucion,
                "invalidada_por": motivo,
            })
        informe.veredicto = None
        informe.conclusion = None
        informe.propuesta_conciliacion = None
        informe.resolucion = None
        informe.estado_evaluacion = "pendiente"
        informe.motivos_evaluacion = []
        informe.mensaje_evaluacion = (
            "La evidencia cambió; se requiere una nueva evaluación."
            if tenia_resultado else None
        )
        informe.origen_decision = None
        informe.dictamen = None

    def invalidar_decision(self, llave: LlaveCaso, motivo: str) -> bool:
        with self._lock:
            informe = self._data.get(llave)
            if informe is None:
                return False
            self._invalidar_decision_locked(informe, motivo)
            self._persistir_locked(informe)
            return True

    def listar_metadatos(self, eps_codigo: str) -> list[dict]:
        """Metadatos mínimos de cada informe vivo en memoria de la EPS (codreclamo +
        codsuc + codcliente + sesion_id + veredicto). Sirve para que el frontend
        reconstruya la cola de reclamos desde el SERVIDOR —fuente de verdad
        compartida entre navegadores— y no solo desde su localStorage (que es
        por-navegador). Con codreclamo + codcliente basta para pintar la tarjeta
        de la cola; el detalle se pide al seleccionar."""
        with self._lock:
            return [
                {
                    "codreclamo": llave.codreclamo,
                    "codsuc": llave.codsuc,
                    "codcliente": (
                        informe.datos_reclamo.codcliente
                        if informe.datos_reclamo else None
                    ),
                    "sesion_id": informe.sesion_id,
                    "creado_por": informe.creado_por,
                    "veredicto": informe.veredicto,
                }
                for llave, informe in self._data.items()
                if llave.eps_codigo == eps_codigo
            ]

    def eliminar(self, llave: LlaveCaso, descartar: bool = False) -> bool:
        """Cierra la atención de un reclamo: quita su informe y token de la
        memoria del servidor. Se llama al terminar el flujo completo (tras
        guardar la resolución), para no acumular informes de reclamos ya
        resueltos indefinidamente. Devuelve True si había algo que borrar.

        En la base de datos la atención queda como ``finalizado`` (se conserva
        su historial); con ``descartar=True`` (un inicio que falló) se borra."""
        with self._lock:
            informe = self._data.pop(llave, None)
            existia = informe is not None
            self._tokens.pop(llave, None)
            self._huellas.pop(llave, None)
            if self._repo is not None:
                try:
                    if informe is not None and not descartar:
                        self._repo.guardar(informe)
                    self._repo.cerrar(llave, descartar=descartar)
                except Exception:  # noqa: BLE001
                    logger.exception("[INFORME_STORE] No se pudo cerrar el reclamo %s en la BD", llave.codreclamo)
        documento = informe.documento_tecnico_operacional if informe else None
        ruta = Path(documento["ruta"]) if documento and documento.get("ruta") else None
        if ruta and ruta.parent.exists():
            shutil.rmtree(ruta.parent)
        logger.info("[INFORME_STORE] Reclamo %s eliminado de memoria (existia=%s)", llave.codreclamo, existia)
        return existia

    def guardar_documento_tecnico_operacional(self, llave: LlaveCaso, documento: dict) -> None:
        with self._lock:
            informe = self._data.get(llave)
            if informe is None:
                raise KeyError(f"No hay un informe en curso para el reclamo {llave.codreclamo}.")
            informe.documento_tecnico_operacional = documento
            self._persistir_locked(informe)

    def obtener_documento_tecnico_operacional(self, llave: LlaveCaso) -> dict | None:
        informe = self._data.get(llave)
        return informe.documento_tecnico_operacional if informe else None

    def guardar_token(self, llave: LlaveCaso, token: str) -> None:
        """Asocia el token de EMAPA al caso (se fija al buscar el reclamo) y
        recuerda de qué EPS es."""
        with self._lock:
            self._tokens[llave] = TokenGuardado(llave.eps_codigo, token)
        logger.info("[INFORME_STORE] Token EMAPA guardado para reclamo %s", llave.codreclamo)

    def obtener_token(self, llave: LlaveCaso) -> TokenGuardado | None:
        """Token con el que se buscó el reclamo y su EPS, o None si no se guardó."""
        return self._tokens.get(llave)

    def actualizar_resumen(self, llave: LlaveCaso, medio_id: str, resumen: str) -> bool:
        """Edita a mano el resumen (texto narrativo) de un medio ya analizado,
        sin tocar los `problemas` estructurados de ese bloque. Invalida la
        decisión automática vigente y archiva sus documentos derivados.
        Devuelve False si no hay informe o no hay bloque para ese medio."""
        with self._lock:
            informe = self._data.get(llave)
            if informe is None:
                return False
            bloque = next((b for b in informe.bloques if b.medio_id == medio_id), None)
            if bloque is None:
                return False
            self._invalidar_decision_locked(informe, f"edición del resumen {medio_id}")
            bloque.resumen = resumen
            marcar_origen(informe, tipo_resumen(medio_id), ORIGEN_ANALISTA)
            self._persistir_locked(informe)
            logger.info(
                "[INFORME_STORE] Resumen editado a mano: reclamo=%s medio=%s",
                llave.codreclamo, medio_id,
            )
            return True

    def actualizar_conclusion(self, llave: LlaveCaso, texto: str) -> bool:
        """Edita a mano el párrafo de conclusión, sin tocar el veredicto ni
        regenerar nada. Devuelve False si no hay informe para ese reclamo."""
        with self._lock:
            informe = self._data.get(llave)
            if informe is None:
                return False
            informe.conclusion = texto
            marcar_origen(informe, "conclusion", ORIGEN_ANALISTA)
            self._persistir_locked(informe)
            logger.info("[INFORME_STORE] Conclusión editada a mano: reclamo=%s", llave.codreclamo)
            return True

    def actualizar_fundamentacion(self, llave: LlaveCaso, texto: str) -> bool:
        """Edita a mano el párrafo de fundamentación normativa, sin re-seleccionar
        problemas ni regenerar nada. Devuelve False si no hay informe."""
        with self._lock:
            informe = self._data.get(llave)
            if informe is None:
                return False
            self._invalidar_decision_locked(informe, "edición de la fundamentación")
            informe.fundamentacion_normativa = texto
            marcar_origen(informe, "fundamentacion", ORIGEN_ANALISTA)
            self._persistir_locked(informe)
            logger.info("[INFORME_STORE] Fundamentación editada a mano: reclamo=%s", llave.codreclamo)
            return True

    def actualizar_propuesta(self, llave: LlaveCaso, texto: str) -> bool:
        """Edita a mano el texto de la propuesta de conciliación (de la
        empresa). Devuelve False si no hay informe para ese reclamo."""
        with self._lock:
            informe = self._data.get(llave)
            if informe is None:
                return False
            if informe.propuesta_conciliacion is None:
                informe.propuesta_conciliacion = Conciliacion()
            informe.propuesta_conciliacion.propuesta_empresa = texto
            marcar_origen(informe, "conciliacion", ORIGEN_ANALISTA)
            self._persistir_locked(informe)
            logger.info("[INFORME_STORE] Propuesta editada a mano: reclamo=%s", llave.codreclamo)
            return True

    def actualizar_conciliacion(
        self,
        llave: LlaveCaso,
        propuesta_reclamante: str | None = None,
        puntos_acuerdo: str | None = None,
        puntos_desacuerdo: str | None = None,
        observaciones: str | None = None,
    ) -> Conciliacion | None:
        """Edita a mano los datos de la conciliación aportados por el
        reclamante/agente (no la propuesta de la empresa, que tiene su propio
        ``actualizar_propuesta``). Solo pisa los campos que vengan no-None.
        Devuelve la entidad actualizada, o None si no hay informe para ese reclamo."""
        with self._lock:
            informe = self._data.get(llave)
            if informe is None:
                return None
            if informe.propuesta_conciliacion is None:
                informe.propuesta_conciliacion = Conciliacion()
            conciliacion = informe.propuesta_conciliacion
            if propuesta_reclamante is not None:
                conciliacion.propuesta_reclamante = propuesta_reclamante
            if puntos_acuerdo is not None:
                conciliacion.puntos_acuerdo = puntos_acuerdo
            if puntos_desacuerdo is not None:
                conciliacion.puntos_desacuerdo = puntos_desacuerdo
            if observaciones is not None:
                conciliacion.observaciones = observaciones
            marcar_origen(informe, "conciliacion", ORIGEN_ANALISTA)
            self._persistir_locked(informe)
            logger.info("[INFORME_STORE] Datos de conciliación editados a mano: reclamo=%s", llave.codreclamo)
            return conciliacion

    def actualizar_resolucion(self, llave: LlaveCaso, texto: str) -> bool:
        """Edita a mano el texto de la resolución. Devuelve False si no hay
        informe para ese reclamo."""
        with self._lock:
            informe = self._data.get(llave)
            if informe is None:
                return False
            informe.resolucion = texto
            marcar_origen(informe, "resolucion", ORIGEN_ANALISTA)
            self._persistir_locked(informe)
            logger.info("[INFORME_STORE] Resolución editada a mano: reclamo=%s", llave.codreclamo)
            return True

    def registrar_bloque(
        self,
        llave: LlaveCaso,
        bloque: BloqueMedio,
        suministro: str | None = None,
        clasificacion: str | None = None,
        preservar_decision: bool = False,
        origen_resumen: str | None = None,
    ) -> InformeAtencion:
        """Agrega el bloque de un medio. Si el informe no existía (p.ej. no se
        pasó por la búsqueda del reclamo), lo crea al vuelo.

        ``origen_resumen`` marca de dónde viene el resumen cuando no lo generó
        Yumi (p.ej. ``"sysco"`` al rehidratar un informe histórico)."""
        with self._lock:
            informe = self._data.get(llave)
            if informe is None:
                logger.warning(
                    "[INFORME_STORE] Informe %s inexistente; creando al vuelo",
                    llave.codreclamo,
                )
                datos_reclamo = Reclamo(clasificacion_reclamo=clasificacion) if clasificacion else None
                informe = self._nuevo_informe(llave, suministro or llave.codreclamo, datos_reclamo)
                self._data[llave] = informe

            if not preservar_decision:
                self._invalidar_decision_locked(informe, f"nuevo análisis de {bloque.medio_id}")

            # `clasificacion` es de solo lectura (se deriva de datos_reclamo);
            # si aún no se conocía, se completa aquí sobre la misma entidad.
            if clasificacion and not informe.clasificacion:
                if informe.datos_reclamo is None:
                    informe.datos_reclamo = Reclamo(clasificacion_reclamo=clasificacion)
                else:
                    informe.datos_reclamo.clasificacion_reclamo = clasificacion

            # Reemplaza el bloque del mismo medio si ya se había analizado. Los
            # problemas que se repiten conservan su ID de hecho.
            anterior = next((b for b in informe.bloques if b.medio_id == bloque.medio_id), None)
            asignar_ids_bloque(informe, bloque, anterior)
            informe.bloques = ordenar_bloques([
                *(b for b in informe.bloques if b.medio_id != bloque.medio_id), bloque,
            ])
            actualizar_regimen_consumo(informe)
            if origen_resumen:
                marcar_origen(informe, tipo_resumen(bloque.medio_id), origen_resumen)
            self._persistir_locked(informe)
            logger.info(
                "[INFORME_STORE] Bloque '%s' registrado en reclamo %s (total=%d)",
                bloque.medio_id, llave.codreclamo, len(informe.bloques),
            )
            return informe


# Singleton de proceso.
informe_store = InformeAtencionStore()
