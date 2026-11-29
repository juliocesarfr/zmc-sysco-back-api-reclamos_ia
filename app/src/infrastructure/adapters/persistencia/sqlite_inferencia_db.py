"""Conexión y migraciones comunes de inferencia.db.

Compartir esta instancia permite leer la selección y la conexión de un
proveedor en una misma transacción. No se crea ninguna conexión al importar:
la base se abre y migra únicamente al construir SqliteInferenciaDb.
"""

import sqlite3
import threading
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path


# Cada entrada corresponde a PRAGMA user_version = índice + 1. Las dos
# primeras reproducen los esquemas existentes; solo se aplican si faltan.
MIGRACIONES_INFERENCIA: tuple[tuple[str, ...], ...] = (
    (
        """
        CREATE TABLE configuracion_inferencia (
            id INTEGER PRIMARY KEY CHECK (id = 1),
            proveedor TEXT NOT NULL,
            modelo TEXT,
            api_key_cifrada TEXT,
            version INTEGER NOT NULL CHECK (version > 0),
            actualizado_por TEXT NOT NULL,
            actualizado_en TEXT NOT NULL
        )
        """,
    ),
    (
        "ALTER TABLE configuracion_inferencia ADD COLUMN "
        "parametros_proveedor TEXT NOT NULL DEFAULT '{}'",
    ),
    (
        """
        CREATE TABLE configuraciones_proveedores (
            proveedor_id TEXT PRIMARY KEY NOT NULL
                CHECK (
                    length(trim(proveedor_id)) > 0
                    AND proveedor_id = lower(trim(proveedor_id))
                    AND proveedor_id NOT IN ('proxy', 'local', 'ollama')
                ),
            api_key_cifrada TEXT NOT NULL
                CHECK (length(trim(api_key_cifrada)) > 0),
            parametros_proveedor TEXT NOT NULL DEFAULT '{}',
            version INTEGER NOT NULL
                CHECK (typeof(version) = 'integer' AND version > 0),
            actualizado_por TEXT NOT NULL
                CHECK (length(trim(actualizado_por)) > 0),
            actualizado_en TEXT NOT NULL
                CHECK (length(trim(actualizado_en)) > 0)
        )
        """,
        # Copiar antes de retirar las columnas originales. Se conserva el
        # cifrado tal cual: esta migración no necesita conocer la clave Fernet.
        # Si una fila externa no tiene credencial, el NOT NULL/CHECK aborta
        # y se revierte toda la migración, conservando la base original.
        """
        INSERT INTO configuraciones_proveedores (
            proveedor_id, api_key_cifrada, parametros_proveedor,
            version, actualizado_por, actualizado_en
        )
        SELECT lower(trim(proveedor)), api_key_cifrada, parametros_proveedor,
               version, actualizado_por, actualizado_en
        FROM configuracion_inferencia
        WHERE lower(trim(proveedor)) NOT IN ('proxy', 'local')
        """,
        """
        CREATE TABLE configuracion_inferencia_nueva (
            id INTEGER PRIMARY KEY CHECK (id = 1),
            proveedor TEXT NOT NULL
                CHECK (
                    length(trim(proveedor)) > 0
                    AND proveedor = lower(trim(proveedor))
                    AND proveedor <> 'ollama'
                ),
            modelo TEXT,
            version INTEGER NOT NULL
                CHECK (typeof(version) = 'integer' AND version > 0),
            actualizado_por TEXT NOT NULL
                CHECK (length(trim(actualizado_por)) > 0),
            actualizado_en TEXT NOT NULL
                CHECK (length(trim(actualizado_en)) > 0),
            CHECK (
                (proveedor = 'proxy' AND modelo IS NULL)
                OR (
                    proveedor <> 'proxy' AND modelo IS NOT NULL
                    AND length(trim(modelo)) > 0
                    AND modelo = trim(modelo) AND lower(modelo) <> 'auto'
                )
            )
        )
        """,
        """
        INSERT INTO configuracion_inferencia_nueva (
            id, proveedor, modelo, version, actualizado_por, actualizado_en
        )
        SELECT id, lower(trim(proveedor)), modelo, version,
               actualizado_por, actualizado_en
        FROM configuracion_inferencia
        """,
        "DROP TABLE configuracion_inferencia",
        "ALTER TABLE configuracion_inferencia_nueva RENAME TO configuracion_inferencia",
        # Proxy y Local son modos, no filas de configuraciones_proveedores.
        # Estas restricciones condicionales mantienen la referencia de los
        # proveedores externos sin inventar conexiones para esos dos modos.
        """
        CREATE TRIGGER seleccion_exige_proveedor_guardado_insert
        BEFORE INSERT ON configuracion_inferencia
        WHEN NEW.proveedor NOT IN ('proxy', 'local')
             AND NOT EXISTS (
                 SELECT 1 FROM configuraciones_proveedores
                 WHERE proveedor_id = NEW.proveedor
             )
        BEGIN
            SELECT RAISE(ABORT, 'El proveedor seleccionado no tiene configuración guardada.');
        END
        """,
        """
        CREATE TRIGGER seleccion_exige_proveedor_guardado_update
        BEFORE UPDATE OF proveedor ON configuracion_inferencia
        WHEN NEW.proveedor NOT IN ('proxy', 'local')
             AND NOT EXISTS (
                 SELECT 1 FROM configuraciones_proveedores
                 WHERE proveedor_id = NEW.proveedor
             )
        BEGIN
            SELECT RAISE(ABORT, 'El proveedor seleccionado no tiene configuración guardada.');
        END
        """,
        """
        CREATE TRIGGER impedir_borrar_proveedor_seleccionado
        BEFORE DELETE ON configuraciones_proveedores
        WHEN EXISTS (
            SELECT 1 FROM configuracion_inferencia WHERE proveedor = OLD.proveedor_id
        )
        BEGIN
            SELECT RAISE(ABORT, 'No se puede borrar el proveedor seleccionado para inferencia.');
        END
        """,
        """
        CREATE TRIGGER impedir_renombrar_proveedor_seleccionado
        BEFORE UPDATE OF proveedor_id ON configuraciones_proveedores
        WHEN NEW.proveedor_id <> OLD.proveedor_id
             AND EXISTS (
                 SELECT 1 FROM configuracion_inferencia
                 WHERE proveedor = OLD.proveedor_id
             )
        BEGIN
            SELECT RAISE(ABORT, 'No se puede renombrar el proveedor seleccionado para inferencia.');
        END
        """,
    ),
    (
        # Esquema 4: únicamente combos guardados y su selección activa.
        # No persiste catálogos, no copia credenciales y no crea combos a
        # partir de settings. La inicialización del combo anterior pertenece
        # a la integración de aplicación/infraestructura.
        """
        CREATE TABLE proxy_combos (
            id TEXT PRIMARY KEY NOT NULL
                CHECK (length(id) BETWEEN 1 AND 100 AND id = trim(id)),
            nombre TEXT NOT NULL
                CHECK (length(nombre) BETWEEN 1 AND 100 AND nombre = trim(nombre)),
            revision INTEGER NOT NULL
                CHECK (typeof(revision) = 'integer' AND revision > 0),
            creado_por TEXT NOT NULL
                CHECK (length(creado_por) BETWEEN 1 AND 200 AND creado_por = trim(creado_por)),
            creado_en TEXT NOT NULL CHECK (length(trim(creado_en)) > 0),
            actualizado_por TEXT NOT NULL
                CHECK (length(actualizado_por) BETWEEN 1 AND 200
                       AND actualizado_por = trim(actualizado_por)),
            actualizado_en TEXT NOT NULL CHECK (length(trim(actualizado_en)) > 0)
        )
        """,
        """
        CREATE TABLE proxy_combo_items (
            combo_id TEXT NOT NULL,
            posicion INTEGER NOT NULL
                CHECK (typeof(posicion) = 'integer' AND posicion >= 0),
            proveedor_id TEXT NOT NULL
                CHECK (
                    length(proveedor_id) BETWEEN 1 AND 100
                    AND proveedor_id = lower(trim(proveedor_id))
                    AND proveedor_id NOT IN ('proxy', 'local', 'ollama')
                ),
            modelo_id TEXT NOT NULL
                CHECK (
                    length(modelo_id) BETWEEN 1 AND 512
                    AND modelo_id = trim(modelo_id) AND lower(modelo_id) <> 'auto'
                ),
            nombre_modelo TEXT NOT NULL
                CHECK (length(nombre_modelo) BETWEEN 1 AND 512
                       AND nombre_modelo = trim(nombre_modelo)),
            PRIMARY KEY (combo_id, posicion),
            UNIQUE (combo_id, proveedor_id, modelo_id),
            FOREIGN KEY (combo_id) REFERENCES proxy_combos(id)
                ON UPDATE RESTRICT ON DELETE CASCADE,
            FOREIGN KEY (proveedor_id) REFERENCES configuraciones_proveedores(proveedor_id)
                ON UPDATE RESTRICT ON DELETE RESTRICT
        )
        """,
        """
        CREATE INDEX proxy_combo_items_por_proveedor ON proxy_combo_items(proveedor_id)
        """,
        """
        CREATE TABLE configuracion_proxy (
            id INTEGER PRIMARY KEY CHECK (id = 1),
            combo_activo_id TEXT,
            revision INTEGER NOT NULL
                CHECK (typeof(revision) = 'integer' AND revision >= 0),
            actualizado_por TEXT,
            actualizado_en TEXT,
            FOREIGN KEY (combo_activo_id) REFERENCES proxy_combos(id)
                ON UPDATE RESTRICT ON DELETE RESTRICT,
            CHECK (
                (revision = 0 AND combo_activo_id IS NULL
                 AND actualizado_por IS NULL AND actualizado_en IS NULL)
                OR (
                    revision > 0 AND combo_activo_id IS NOT NULL
                    AND actualizado_por IS NOT NULL
                    AND length(actualizado_por) BETWEEN 1 AND 200
                    AND actualizado_por = trim(actualizado_por)
                    AND actualizado_en IS NOT NULL AND length(trim(actualizado_en)) > 0
                )
            )
        )
        """,
        """
        CREATE TRIGGER proxy_impedir_editar_combo_activo
        BEFORE UPDATE ON proxy_combos
        WHEN EXISTS (
            SELECT 1 FROM configuracion_proxy WHERE combo_activo_id = OLD.id
        )
        BEGIN
            SELECT RAISE(ABORT, 'Activa otro combo antes de modificar el combo activo.');
        END
        """,
        """
        CREATE TRIGGER proxy_impedir_borrar_combo_activo
        BEFORE DELETE ON proxy_combos
        WHEN EXISTS (
            SELECT 1 FROM configuracion_proxy WHERE combo_activo_id = OLD.id
        )
        BEGIN
            SELECT RAISE(ABORT, 'Activa otro combo antes de eliminar el combo activo.');
        END
        """,
        """
        CREATE TRIGGER proxy_impedir_agregar_item_activo
        BEFORE INSERT ON proxy_combo_items
        WHEN EXISTS (
            SELECT 1 FROM configuracion_proxy WHERE combo_activo_id = NEW.combo_id
        )
        BEGIN
            SELECT RAISE(ABORT, 'Activa otro combo antes de agregar modelos al combo activo.');
        END
        """,
        """
        CREATE TRIGGER proxy_impedir_editar_item_activo
        BEFORE UPDATE ON proxy_combo_items
        WHEN EXISTS (
            SELECT 1 FROM configuracion_proxy
            WHERE combo_activo_id = OLD.combo_id OR combo_activo_id = NEW.combo_id
        )
        BEGIN
            SELECT RAISE(ABORT, 'Activa otro combo antes de modificar los modelos del combo activo.');
        END
        """,
        """
        CREATE TRIGGER proxy_impedir_borrar_item_activo
        BEFORE DELETE ON proxy_combo_items
        WHEN EXISTS (
            SELECT 1 FROM configuracion_proxy WHERE combo_activo_id = OLD.combo_id
        )
        BEGIN
            SELECT RAISE(ABORT, 'Activa otro combo antes de quitar modelos del combo activo.');
        END
        """,
        """
        CREATE TRIGGER proxy_validar_combo_activo_insert
        BEFORE INSERT ON configuracion_proxy
        WHEN NEW.combo_activo_id IS NOT NULL AND NOT EXISTS (
            SELECT combo_id FROM proxy_combo_items
            WHERE combo_id = NEW.combo_activo_id
            GROUP BY combo_id
            HAVING min(posicion) = 0 AND max(posicion) = count(*) - 1
        )
        BEGIN
            SELECT RAISE(ABORT, 'El combo activo debe tener modelos con posiciones consecutivas desde cero.');
        END
        """,
        """
        CREATE TRIGGER proxy_validar_combo_activo_update
        BEFORE UPDATE OF combo_activo_id ON configuracion_proxy
        WHEN NEW.combo_activo_id IS NOT NULL AND NOT EXISTS (
            SELECT combo_id FROM proxy_combo_items
            WHERE combo_id = NEW.combo_activo_id
            GROUP BY combo_id
            HAVING min(posicion) = 0 AND max(posicion) = count(*) - 1
        )
        BEGIN
            SELECT RAISE(ABORT, 'El combo activo debe tener modelos con posiciones consecutivas desde cero.');
        END
        """,
        """
        CREATE TRIGGER proxy_impedir_desactivar_combo_update
        BEFORE UPDATE ON configuracion_proxy
        WHEN OLD.combo_activo_id IS NOT NULL AND NEW.combo_activo_id IS NULL
        BEGIN
            SELECT RAISE(ABORT, 'El combo activo se reemplaza activando otro combo.');
        END
        """,
        """
        CREATE TRIGGER proxy_impedir_desactivar_combo_insert
        BEFORE INSERT ON configuracion_proxy
        WHEN NEW.combo_activo_id IS NULL AND EXISTS (
            SELECT 1 FROM configuracion_proxy WHERE combo_activo_id IS NOT NULL
        )
        BEGIN
            SELECT RAISE(ABORT, 'El combo activo se reemplaza activando otro combo.');
        END
        """,
        """
        CREATE TRIGGER proxy_impedir_borrar_configuracion
        BEFORE DELETE ON configuracion_proxy
        BEGIN
            SELECT RAISE(ABORT, 'La selección del combo activo no se elimina; activa otro combo.');
        END
        """,
    ),
)


class SqliteInferenciaDb:
    """Dueño de la conexión, bloqueo local y transacciones del archivo."""

    def __init__(self, ruta: str | Path):
        if str(ruta) != ":memory:":
            Path(ruta).parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._conexion = sqlite3.connect(str(ruta), timeout=10, check_same_thread=False)
        self._conexion.row_factory = sqlite3.Row
        try:
            self._conexion.execute("PRAGMA foreign_keys = ON")
            self._conexion.execute("PRAGMA journal_mode = WAL")
            self._migrar()
        except Exception:
            self._conexion.close()
            raise

    @property
    def conexion(self) -> sqlite3.Connection:
        """Conexión interna; sus consumidores deben usar los contextos de bloqueo."""
        return self._conexion

    @contextmanager
    def lectura(self) -> Iterator[sqlite3.Connection]:
        """Protege una lectura y admite una transacción exterior ya abierta."""
        with self._lock:
            yield self._conexion

    @contextmanager
    def transaccion(self, *, escritura: bool = True) -> Iterator[sqlite3.Connection]:
        with self._lock:
            self._conexion.execute("BEGIN IMMEDIATE" if escritura else "BEGIN")
            try:
                yield self._conexion
                self._conexion.commit()
            except Exception:
                self._conexion.rollback()
                raise

    def _migrar(self) -> None:
        # Leer la versión y aplicar todos los cambios bajo el mismo bloqueo
        # de escritura evita migraciones simultáneas entre procesos.
        with self.transaccion() as conexion:
            version = conexion.execute("PRAGMA user_version").fetchone()[0]
            if version > len(MIGRACIONES_INFERENCIA):
                raise RuntimeError(
                    "La base de inferencia requiere una versión más reciente del backend.",
                )
            for numero, sentencias in enumerate(MIGRACIONES_INFERENCIA, start=1):
                if numero <= version:
                    continue
                # execute no cierra implícitamente la transacción, a diferencia
                # de executescript. Un error revierte también las migraciones previas.
                for sentencia in sentencias:
                    conexion.execute(sentencia)
                conexion.execute(f"PRAGMA user_version = {numero}")

    def cerrar_conexion(self) -> None:
        with self._lock:
            self._conexion.close()
