"""Configuraciones independientes de proveedores en inferencia.db."""

import json
from datetime import datetime
from pathlib import Path

from app.src.core.model.configuracion_proveedor import (
    ConfiguracionProveedor, ConflictoConfiguracionProveedor,
)
from app.src.infrastructure.adapters.persistencia.sqlite_inferencia_db import SqliteInferenciaDb


class SqliteConfiguracionProveedorRepository:
    def __init__(self, base: SqliteInferenciaDb | str | Path):
        self._propietario_base = not isinstance(base, SqliteInferenciaDb)
        self._db = SqliteInferenciaDb(base) if self._propietario_base else base
        self._conexion = self._db.conexion

    def obtener(self, proveedor_id: str) -> ConfiguracionProveedor | None:
        if not isinstance(proveedor_id, str) or not proveedor_id.strip():
            raise ValueError("El identificador del proveedor es obligatorio.")
        with self._db.lectura() as conexion:
            fila = conexion.execute(
                "SELECT * FROM configuraciones_proveedores WHERE proveedor_id = ?",
                (proveedor_id.strip().lower(),),
            ).fetchone()
        return self._desde_fila(fila) if fila is not None else None

    def listar(self) -> list[ConfiguracionProveedor]:
        """Uso interno: el servicio debe convertir los resultados a una vista sin claves."""
        with self._db.lectura() as conexion:
            filas = conexion.execute(
                "SELECT * FROM configuraciones_proveedores ORDER BY proveedor_id",
            ).fetchall()
        return [self._desde_fila(fila) for fila in filas]

    def guardar(
        self, configuracion: ConfiguracionProveedor, *, version_esperada: int,
    ) -> None:
        if type(version_esperada) is not int or version_esperada < 0:
            raise ValueError("La revisión esperada debe ser un entero no negativo.")
        if configuracion.version != version_esperada + 1:
            raise ValueError("La nueva revisión del proveedor debe incrementar en uno.")
        with self._db.transaccion() as conexion:
            actual = conexion.execute(
                "SELECT version FROM configuraciones_proveedores WHERE proveedor_id = ?",
                (configuracion.proveedor_id,),
            ).fetchone()
            if (actual["version"] if actual else 0) != version_esperada:
                raise ConflictoConfiguracionProveedor(
                    "La configuración del proveedor cambió. Consulta la revisión vigente.",
                )
            conexion.execute("""
                INSERT INTO configuraciones_proveedores (
                    proveedor_id, api_key_cifrada, parametros_proveedor,
                    version, actualizado_por, actualizado_en
                ) VALUES (?, ?, ?, ?, ?, ?)
                ON CONFLICT(proveedor_id) DO UPDATE SET
                    api_key_cifrada = excluded.api_key_cifrada,
                    parametros_proveedor = excluded.parametros_proveedor,
                    version = excluded.version,
                    actualizado_por = excluded.actualizado_por,
                    actualizado_en = excluded.actualizado_en
            """, (
                configuracion.proveedor_id, configuracion.api_key_cifrada,
                json.dumps(dict(configuracion.parametros_proveedor), ensure_ascii=False),
                configuracion.version, configuracion.actualizado_por,
                configuracion.actualizado_en.isoformat(),
            ))

    @staticmethod
    def _desde_fila(fila) -> ConfiguracionProveedor:
        try:
            return ConfiguracionProveedor(
                proveedor_id=fila["proveedor_id"],
                api_key_cifrada=fila["api_key_cifrada"],
                parametros_proveedor=json.loads(fila["parametros_proveedor"]),
                version=fila["version"],
                actualizado_por=fila["actualizado_por"],
                actualizado_en=datetime.fromisoformat(fila["actualizado_en"]),
            )
        except (TypeError, ValueError):
            raise ValueError(
                "No se pudo leer la configuración guardada del proveedor.",
            ) from None

    def cerrar_conexion(self) -> None:
        # Cuando varios repositorios comparten la base, el cierre corresponde
        # al dueño de SqliteInferenciaDb y no a cada repositorio por separado.
        if self._propietario_base:
            self._db.cerrar_conexion()
