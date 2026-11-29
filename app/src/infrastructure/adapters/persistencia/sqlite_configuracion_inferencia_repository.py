"""Selección global de inferencia, sin duplicar conexiones de proveedores."""

from datetime import datetime
from pathlib import Path

from app.src.application.ports.configuracion_inferencia_port import ConflictoConfiguracionInferencia
from app.src.application.services.llm.proxy_combo_service import ConfiguracionProxyNoDefinida
from app.src.core.model.configuracion_inferencia import ConfiguracionInferencia
from app.src.infrastructure.adapters.persistencia.sqlite_inferencia_db import SqliteInferenciaDb


class SqliteConfiguracionInferenciaRepository:
    def __init__(self, ruta: SqliteInferenciaDb | str | Path):
        self._propietario_base = not isinstance(ruta, SqliteInferenciaDb)
        self._db = SqliteInferenciaDb(ruta) if self._propietario_base else ruta
        self._conexion = self._db.conexion

    def obtener(self) -> ConfiguracionInferencia | None:
        with self._db.lectura() as conexion:
            fila = conexion.execute(
                "SELECT * FROM configuracion_inferencia WHERE id = 1",
            ).fetchone()
        if fila is None:
            return None
        return ConfiguracionInferencia(
            proveedor=fila["proveedor"], modelo=fila["modelo"],
            version=fila["version"], actualizado_por=fila["actualizado_por"],
            actualizado_en=datetime.fromisoformat(fila["actualizado_en"]),
        )

    def guardar(self, configuracion: ConfiguracionInferencia, *, version_esperada: int) -> None:
        if type(version_esperada) is not int or version_esperada < 0:
            raise ValueError("La revisión esperada debe ser un entero no negativo.")
        if configuracion.version != version_esperada + 1:
            raise ValueError("La nueva revisión de la selección debe incrementar en uno.")
        with self._db.transaccion() as conexion:
            fila = conexion.execute(
                "SELECT version FROM configuracion_inferencia WHERE id = 1",
            ).fetchone()
            if (fila["version"] if fila else 0) != version_esperada:
                raise ConflictoConfiguracionInferencia(
                    "La selección cambió. Consulta la revisión vigente antes de establecerla.",
                )
            if configuracion.requiere_api_key:
                proveedor = conexion.execute(
                    "SELECT 1 FROM configuraciones_proveedores WHERE proveedor_id = ?",
                    (configuracion.proveedor,),
                ).fetchone()
                if proveedor is None:
                    raise ValueError(
                        "Guarda la configuración del proveedor antes de establecerlo.",
                    )
            if configuracion.es_proxy:
                activo = conexion.execute("""
                    SELECT i.combo_id
                    FROM configuracion_proxy p
                    JOIN proxy_combo_items i ON i.combo_id = p.combo_activo_id
                    WHERE p.id = 1 GROUP BY i.combo_id
                    HAVING min(i.posicion) = 0 AND max(i.posicion) = count(*) - 1
                """).fetchone()
                if activo is None:
                    raise ConfiguracionProxyNoDefinida(
                        "Guarda y activa un combo antes de establecer Proxy.",
                    )
            conexion.execute("""
                INSERT INTO configuracion_inferencia
                    (id, proveedor, modelo, version, actualizado_por, actualizado_en)
                VALUES (1, ?, ?, ?, ?, ?)
                ON CONFLICT(id) DO UPDATE SET
                    proveedor = excluded.proveedor,
                    modelo = excluded.modelo,
                    version = excluded.version,
                    actualizado_por = excluded.actualizado_por,
                    actualizado_en = excluded.actualizado_en
            """, (
                configuracion.proveedor, configuracion.modelo, configuracion.version,
                configuracion.actualizado_por, configuracion.actualizado_en.isoformat(),
            ))

    def cerrar_conexion(self) -> None:
        if self._propietario_base:
            self._db.cerrar_conexion()
