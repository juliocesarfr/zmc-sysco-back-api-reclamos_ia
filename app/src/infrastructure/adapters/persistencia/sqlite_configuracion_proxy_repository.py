"""Selección atómica del combo activo sobre la base compartida."""

import sqlite3
from datetime import datetime

from app.src.core.model.configuracion_proxy import ConfiguracionProxy, ConflictoConfiguracionProxy
from app.src.infrastructure.adapters.persistencia.sqlite_inferencia_db import SqliteInferenciaDb


class SqliteConfiguracionProxyRepository:
    def __init__(self, base: SqliteInferenciaDb):
        self._db = base

    def obtener(self) -> ConfiguracionProxy | None:
        with self._db.lectura() as conexion:
            self._exigir_transaccion(conexion)
            fila = conexion.execute(
                "SELECT * FROM configuracion_proxy WHERE id = 1",
            ).fetchone()
        if fila is None:
            return None
        try:
            return ConfiguracionProxy(
                combo_activo_id=fila["combo_activo_id"], revision=fila["revision"],
                actualizado_por=fila["actualizado_por"],
                actualizado_en=(
                    datetime.fromisoformat(fila["actualizado_en"])
                    if fila["actualizado_en"] is not None else None
                ),
            )
        except (TypeError, ValueError):
            raise ValueError("No se pudo leer la selección guardada del Proxy.") from None

    def guardar(self, configuracion: ConfiguracionProxy, *, revision_esperada: int) -> None:
        if type(revision_esperada) is not int or revision_esperada < 0:
            raise ValueError("La revisión esperada del Proxy no es válida.")
        if configuracion.revision != revision_esperada + 1:
            raise ValueError("La revisión nueva del Proxy debe incrementar en uno.")
        with self._db.lectura() as conexion:
            self._exigir_transaccion(conexion)
            fila = conexion.execute(
                "SELECT revision FROM configuracion_proxy WHERE id = 1",
            ).fetchone()
            if (fila["revision"] if fila else 0) != revision_esperada:
                raise ConflictoConfiguracionProxy(
                    "El combo activo cambió. Consulta la configuración vigente.",
                )
            combo = conexion.execute("""
                SELECT combo_id FROM proxy_combo_items
                WHERE combo_id = ? GROUP BY combo_id
                HAVING min(posicion) = 0 AND max(posicion) = count(*) - 1
            """, (configuracion.combo_activo_id,)).fetchone()
            if combo is None:
                raise ValueError("El combo seleccionado debe existir y tener modelos ordenados.")
            try:
                conexion.execute("""
                    INSERT INTO configuracion_proxy (
                        id, combo_activo_id, revision, actualizado_por, actualizado_en
                    ) VALUES (1, ?, ?, ?, ?)
                    ON CONFLICT(id) DO UPDATE SET
                        combo_activo_id = excluded.combo_activo_id,
                        revision = excluded.revision,
                        actualizado_por = excluded.actualizado_por,
                        actualizado_en = excluded.actualizado_en
                """, (
                    configuracion.combo_activo_id, configuracion.revision,
                    configuracion.actualizado_por, configuracion.actualizado_en.isoformat(),
                ))
            except sqlite3.IntegrityError:
                raise ValueError("No se pudo activar el combo seleccionado.") from None

    @staticmethod
    def _exigir_transaccion(conexion: sqlite3.Connection) -> None:
        if not conexion.in_transaction:
            raise RuntimeError("La selección del Proxy requiere una transacción exterior.")
