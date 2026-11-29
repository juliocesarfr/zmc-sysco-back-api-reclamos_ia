"""Traslado único del combo anterior, sin consultas externas ni claves de entorno."""

import logging
from collections.abc import Sequence
from datetime import datetime, timezone
from uuid import uuid4

from app.src.core.model.configuracion_proxy import ConfiguracionProxy
from app.src.core.model.proxy_combo import ComboProxy, ModeloComboProxy
from app.src.infrastructure.adapters.persistencia.sqlite_configuracion_inferencia_repository import SqliteConfiguracionInferenciaRepository
from app.src.infrastructure.adapters.persistencia.sqlite_configuracion_proveedor_repository import SqliteConfiguracionProveedorRepository
from app.src.infrastructure.adapters.persistencia.sqlite_configuracion_proxy_repository import SqliteConfiguracionProxyRepository
from app.src.infrastructure.adapters.persistencia.sqlite_proxy_combo_repository import SqliteProxyComboRepository
from app.src.infrastructure.adapters.persistencia.sqlite_inferencia_db import SqliteInferenciaDb


def inicializar_proxy(
    base: SqliteInferenciaDb,
    combos: SqliteProxyComboRepository,
    seleccion: SqliteConfiguracionProxyRepository,
    inferencia: SqliteConfiguracionInferenciaRepository,
    proveedores: SqliteConfiguracionProveedorRepository,
    candidatos: Sequence[tuple[str, str]],
) -> None:
    """Importa solo si ya se utilizaba Proxy y aún no se inicializó su selección.

    La fila inicial de revisión cero también marca la inicialización sin combo.
    No importa todo el catálogo ni sustituye las conexiones administradas.
    """
    with base.transaccion() as conexion:
        if seleccion.obtener() is not None:
            return
        actual = inferencia.obtener()
        items = []
        if actual is not None and actual.es_proxy and not combos.listar():
            for pid, modelo in candidatos:
                try:
                    if proveedores.obtener(pid) is None:
                        continue
                    item = ModeloComboProxy(
                        proveedor_id=pid, modelo_id=modelo, nombre_modelo=modelo,
                        posicion=len(items),
                    )
                except ValueError:
                    logging.getLogger("persistencia.proxy").warning(
                        "Se omite %s del combo inicial: revisa su configuración anterior.", pid,
                    )
                    continue
                items.append(item)
        if items:
            ahora = datetime.now(timezone.utc)
            autor = "sistema:migracion_proxy"
            combo = ComboProxy(
                id=str(uuid4()), nombre="Inicial", revision=1,
                creado_por=autor, creado_en=ahora,
                actualizado_por=autor, actualizado_en=ahora, items=tuple(items),
            )
            combos.guardar(combo, revision_esperada=0)
            seleccion.guardar(ConfiguracionProxy(
                combo_activo_id=combo.id, revision=1,
                actualizado_por=autor, actualizado_en=ahora,
            ), revision_esperada=0)
        else:
            conexion.execute("""
                INSERT INTO configuracion_proxy
                    (id, combo_activo_id, revision, actualizado_por, actualizado_en)
                VALUES (1, NULL, 0, NULL, NULL)
            """)
