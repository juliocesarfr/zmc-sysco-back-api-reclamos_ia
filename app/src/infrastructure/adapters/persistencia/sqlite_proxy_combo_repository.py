"""Combos SQLite que participan en la transacción del servicio de aplicación."""

import sqlite3
from datetime import datetime

from app.src.core.model.proxy_combo import (
    ComboProxy, ComboProxyActivoNoEditable, ConflictoComboProxy, ModeloComboProxy,
)
from app.src.infrastructure.adapters.persistencia.sqlite_inferencia_db import SqliteInferenciaDb


class SqliteProxyComboRepository:
    def __init__(self, base: SqliteInferenciaDb):
        self._db = base

    def obtener(self, combo_id: str) -> ComboProxy | None:
        with self._db.lectura() as conexion:
            self._exigir_transaccion(conexion)
            fila = conexion.execute(
                "SELECT * FROM proxy_combos WHERE id = ?", (combo_id,),
            ).fetchone()
            if fila is None:
                return None
            items = conexion.execute(
                "SELECT * FROM proxy_combo_items WHERE combo_id = ? ORDER BY posicion",
                (combo_id,),
            ).fetchall()
            return self._desde_filas(fila, items)

    def listar(self) -> list[ComboProxy]:
        with self._db.lectura() as conexion:
            self._exigir_transaccion(conexion)
            filas = conexion.execute(
                "SELECT * FROM proxy_combos ORDER BY creado_en, id",
            ).fetchall()
            tarjetas = conexion.execute(
                "SELECT * FROM proxy_combo_items ORDER BY combo_id, posicion",
            ).fetchall()
            por_combo: dict[str, list[sqlite3.Row]] = {}
            for item in tarjetas:
                por_combo.setdefault(item["combo_id"], []).append(item)
            return [self._desde_filas(fila, por_combo.get(fila["id"], [])) for fila in filas]

    def guardar(self, combo: ComboProxy, *, revision_esperada: int) -> None:
        self._validar_revision(revision_esperada, permite_cero=True)
        if combo.revision != revision_esperada + 1:
            raise ValueError("La revisión nueva del combo debe incrementar en uno.")
        with self._db.lectura() as conexion:
            self._exigir_transaccion(conexion)
            actual = conexion.execute(
                "SELECT * FROM proxy_combos WHERE id = ?", (combo.id,),
            ).fetchone()
            if (actual["revision"] if actual else 0) != revision_esperada:
                raise ConflictoComboProxy("El combo cambió. Consulta su revisión vigente.")
            self._exigir_inactivo(conexion, combo.id)
            if actual is not None and (
                combo.creado_por != actual["creado_por"]
                or combo.creado_en != datetime.fromisoformat(actual["creado_en"])
            ):
                raise ValueError("La creación del combo no se modifica al actualizarlo.")
            try:
                if actual is None:
                    conexion.execute("""
                        INSERT INTO proxy_combos (
                            id, nombre, revision, creado_por, creado_en,
                            actualizado_por, actualizado_en
                        ) VALUES (?, ?, ?, ?, ?, ?, ?)
                    """, (
                        combo.id, combo.nombre, combo.revision,
                        combo.creado_por, combo.creado_en.isoformat(),
                        combo.actualizado_por, combo.actualizado_en.isoformat(),
                    ))
                else:
                    resultado = conexion.execute("""
                        UPDATE proxy_combos SET nombre = ?, revision = ?,
                            actualizado_por = ?, actualizado_en = ?
                        WHERE id = ? AND revision = ?
                    """, (
                        combo.nombre, combo.revision, combo.actualizado_por,
                        combo.actualizado_en.isoformat(), combo.id, revision_esperada,
                    ))
                    if resultado.rowcount != 1:
                        raise ConflictoComboProxy("El combo cambió. Consulta su revisión vigente.")
                    conexion.execute("DELETE FROM proxy_combo_items WHERE combo_id = ?", (combo.id,))
                conexion.executemany("""
                    INSERT INTO proxy_combo_items (
                        combo_id, posicion, proveedor_id, modelo_id, nombre_modelo
                    ) VALUES (?, ?, ?, ?, ?)
                """, [
                    (combo.id, item.posicion, item.proveedor_id, item.modelo_id, item.nombre_modelo)
                    for item in combo.items
                ])
            except sqlite3.IntegrityError:
                # La transacción exterior revierte también nombre y auditoría.
                raise ValueError(
                    "No se pudo guardar el combo. Revisa sus modelos y las conexiones de proveedores.",
                ) from None

    def eliminar(self, combo_id: str, *, revision_esperada: int) -> None:
        self._validar_revision(revision_esperada, permite_cero=False)
        with self._db.lectura() as conexion:
            self._exigir_transaccion(conexion)
            fila = conexion.execute(
                "SELECT revision FROM proxy_combos WHERE id = ?", (combo_id,),
            ).fetchone()
            if fila is None or fila["revision"] != revision_esperada:
                raise ConflictoComboProxy("El combo cambió. Consulta su revisión vigente.")
            self._exigir_inactivo(conexion, combo_id)
            resultado = conexion.execute(
                "DELETE FROM proxy_combos WHERE id = ? AND revision = ?",
                (combo_id, revision_esperada),
            )
            if resultado.rowcount != 1:
                raise ConflictoComboProxy("El combo cambió. Consulta su revisión vigente.")
            # Las tarjetas se eliminan por ON DELETE CASCADE.

    @staticmethod
    def _exigir_transaccion(conexion: sqlite3.Connection) -> None:
        if not conexion.in_transaction:
            raise RuntimeError("El repositorio de combos requiere una transacción exterior.")

    @staticmethod
    def _exigir_inactivo(conexion: sqlite3.Connection, combo_id: str) -> None:
        activo = conexion.execute(
            "SELECT 1 FROM configuracion_proxy WHERE combo_activo_id = ?", (combo_id,),
        ).fetchone()
        if activo is not None:
            raise ComboProxyActivoNoEditable(
                "Activa otro combo antes de modificar o eliminar el combo activo.",
            )

    @staticmethod
    def _validar_revision(revision: int, *, permite_cero: bool) -> None:
        if type(revision) is not int or revision < (0 if permite_cero else 1):
            raise ValueError("La revisión esperada del combo no es válida.")

    @staticmethod
    def _desde_filas(fila: sqlite3.Row, tarjetas: list[sqlite3.Row]) -> ComboProxy:
        try:
            return ComboProxy(
                id=fila["id"], nombre=fila["nombre"], revision=fila["revision"],
                creado_por=fila["creado_por"], creado_en=datetime.fromisoformat(fila["creado_en"]),
                actualizado_por=fila["actualizado_por"],
                actualizado_en=datetime.fromisoformat(fila["actualizado_en"]),
                items=tuple(
                    ModeloComboProxy(
                        proveedor_id=item["proveedor_id"], modelo_id=item["modelo_id"],
                        nombre_modelo=item["nombre_modelo"], posicion=item["posicion"],
                    )
                    for item in tarjetas
                ),
            )
        except (TypeError, ValueError):
            raise ValueError("No se pudo leer el combo guardado o el orden de sus modelos.") from None
