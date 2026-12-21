"""Base de datos SQLite del estado de sincronización e historial de actividad."""

from __future__ import annotations

import sqlite3
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Optional

from .constants import STATE_DB_FILE


@dataclass
class FileRecord:
    """Registro de un archivo o carpeta sincronizado."""

    drive_id: str
    parent_id: str
    rel_path: str
    name: str
    mime_type: str
    md5_checksum: str
    remote_mtime: float
    local_mtime: float
    local_size: int
    is_folder: bool
    is_shortcut: bool
    last_synced_at: float


@dataclass
class ActivityEntry:
    """Entrada del historial de sincronización para mostrar en la interfaz."""

    id: int
    timestamp: float
    action: str       # download, upload, delete_local, delete_remote, rename, conflict, error, info
    rel_path: str
    detail: str
    status: str       # ok, warning, error


SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS metadata (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS files (
    drive_id TEXT PRIMARY KEY,
    parent_id TEXT NOT NULL DEFAULT '',
    rel_path TEXT NOT NULL UNIQUE,
    name TEXT NOT NULL,
    mime_type TEXT NOT NULL DEFAULT '',
    md5_checksum TEXT NOT NULL DEFAULT '',
    remote_mtime REAL NOT NULL DEFAULT 0,
    local_mtime REAL NOT NULL DEFAULT 0,
    local_size INTEGER NOT NULL DEFAULT 0,
    is_folder INTEGER NOT NULL DEFAULT 0,
    is_shortcut INTEGER NOT NULL DEFAULT 0,
    last_synced_at REAL NOT NULL DEFAULT 0
);

CREATE INDEX IF NOT EXISTS idx_files_rel_path ON files(rel_path);
CREATE INDEX IF NOT EXISTS idx_files_parent_id ON files(parent_id);

CREATE TABLE IF NOT EXISTS activity (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    timestamp REAL NOT NULL,
    action TEXT NOT NULL,
    rel_path TEXT NOT NULL,
    detail TEXT NOT NULL DEFAULT '',
    status TEXT NOT NULL DEFAULT 'ok'
);

CREATE INDEX IF NOT EXISTS idx_activity_ts ON activity(timestamp DESC);
"""


class StateDB:
    """Almacén SQLite thread-safe para la línea base de sincronización."""

    def __init__(self, db_path: Path | None = None) -> None:
        self.db_path = db_path or STATE_DB_FILE
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._conn = sqlite3.connect(
            str(self.db_path),
            check_same_thread=False,
            isolation_level=None,
        )
        self._conn.row_factory = sqlite3.Row
        with self._lock:
            self._conn.execute("PRAGMA journal_mode=WAL;")
            self._conn.execute("PRAGMA synchronous=NORMAL;")
            self._conn.executescript(SCHEMA_SQL)

    def close(self) -> None:
        with self._lock:
            self._conn.close()

    # --- Metadata ---

    def get_meta(self, key: str, default: str = "") -> str:
        with self._lock:
            row = self._conn.execute(
                "SELECT value FROM metadata WHERE key = ?", (key,)
            ).fetchone()
            return str(row["value"]) if row else default

    def set_meta(self, key: str, value: str) -> None:
        with self._lock:
            self._conn.execute(
                "INSERT INTO metadata(key, value) VALUES(?, ?) "
                "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
                (key, str(value)),
            )

    def delete_meta(self, key: str) -> None:
        with self._lock:
            self._conn.execute("DELETE FROM metadata WHERE key = ?", (key,))

    # --- Files ---

    @staticmethod
    def _row_to_record(row: sqlite3.Row) -> FileRecord:
        return FileRecord(
            drive_id=row["drive_id"],
            parent_id=row["parent_id"],
            rel_path=row["rel_path"],
            name=row["name"],
            mime_type=row["mime_type"],
            md5_checksum=row["md5_checksum"],
            remote_mtime=float(row["remote_mtime"]),
            local_mtime=float(row["local_mtime"]),
            local_size=int(row["local_size"]),
            is_folder=bool(row["is_folder"]),
            is_shortcut=bool(row["is_shortcut"]),
            last_synced_at=float(row["last_synced_at"]),
        )

    def upsert_file(self, record: FileRecord) -> None:
        with self._lock:
            # Si otro drive_id obsoleto tenía exactamente el mismo rel_path, lo limpiamos
            self._conn.execute(
                "DELETE FROM files WHERE rel_path = ? AND drive_id != ?",
                (record.rel_path, record.drive_id),
            )
            self._conn.execute(
                """
                INSERT INTO files (
                    drive_id, parent_id, rel_path, name, mime_type,
                    md5_checksum, remote_mtime, local_mtime, local_size,
                    is_folder, is_shortcut, last_synced_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(drive_id) DO UPDATE SET
                    parent_id = excluded.parent_id,
                    rel_path = excluded.rel_path,
                    name = excluded.name,
                    mime_type = excluded.mime_type,
                    md5_checksum = excluded.md5_checksum,
                    remote_mtime = excluded.remote_mtime,
                    local_mtime = excluded.local_mtime,
                    local_size = excluded.local_size,
                    is_folder = excluded.is_folder,
                    is_shortcut = excluded.is_shortcut,
                    last_synced_at = excluded.last_synced_at
                """,
                (
                    record.drive_id,
                    record.parent_id,
                    record.rel_path,
                    record.name,
                    record.mime_type,
                    record.md5_checksum,
                    record.remote_mtime,
                    record.local_mtime,
                    record.local_size,
                    1 if record.is_folder else 0,
                    1 if record.is_shortcut else 0,
                    record.last_synced_at or time.time(),
                ),
            )

    def get_by_id(self, drive_id: str) -> Optional[FileRecord]:
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM files WHERE drive_id = ?", (drive_id,)
            ).fetchone()
            return self._row_to_record(row) if row else None

    def get_by_path(self, rel_path: str) -> Optional[FileRecord]:
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM files WHERE rel_path = ?", (rel_path,)
            ).fetchone()
            return self._row_to_record(row) if row else None

    def get_all_files(self) -> list[FileRecord]:
        with self._lock:
            rows = self._conn.execute("SELECT * FROM files ORDER BY rel_path").fetchall()
            return [self._row_to_record(r) for r in rows]

    def get_descendants(self, folder_rel_path: str) -> list[FileRecord]:
        prefix = folder_rel_path.rstrip("/") + "/%"
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM files WHERE rel_path LIKE ? ORDER BY rel_path",
                (prefix,),
            ).fetchall()
            return [self._row_to_record(r) for r in rows]

    def update_subtree_prefix(self, old_prefix: str, new_prefix: str) -> None:
        """Actualiza rel_path de todos los descendientes cuando una carpeta cambia de ruta."""
        old_base = old_prefix.rstrip("/") + "/"
        new_base = new_prefix.rstrip("/") + "/"
        with self._lock:
            rows = self._conn.execute(
                "SELECT drive_id, rel_path FROM files WHERE rel_path LIKE ?",
                (old_base + "%",),
            ).fetchall()
            for row in rows:
                updated_path = new_base + row["rel_path"][len(old_base):]
                self._conn.execute(
                    "UPDATE files SET rel_path = ? WHERE drive_id = ?",
                    (updated_path, row["drive_id"]),
                )

    def delete_by_id(self, drive_id: str) -> None:
        with self._lock:
            self._conn.execute("DELETE FROM files WHERE drive_id = ?", (drive_id,))

    def delete_by_path_and_descendants(self, rel_path: str) -> None:
        prefix = rel_path.rstrip("/") + "/%"
        with self._lock:
            self._conn.execute(
                "DELETE FROM files WHERE rel_path = ? OR rel_path LIKE ?",
                (rel_path, prefix),
            )

    def clear_all_files(self) -> None:
        with self._lock:
            self._conn.execute("DELETE FROM files")
            self._conn.execute("DELETE FROM metadata WHERE key = 'start_page_token'")

    def count_files(self) -> tuple[int, int]:
        """Retorna (total_archivos, total_carpetas)."""
        with self._lock:
            row = self._conn.execute(
                "SELECT "
                "SUM(CASE WHEN is_folder = 0 THEN 1 ELSE 0 END) AS files, "
                "SUM(CASE WHEN is_folder = 1 THEN 1 ELSE 0 END) AS folders "
                "FROM files"
            ).fetchone()
            return (int(row["files"] or 0), int(row["folders"] or 0))

    # --- Activity log ---

    def add_activity(
        self,
        action: str,
        rel_path: str,
        detail: str = "",
        status: str = "ok",
    ) -> ActivityEntry:
        now = time.time()
        with self._lock:
            cur = self._conn.execute(
                "INSERT INTO activity(timestamp, action, rel_path, detail, status) "
                "VALUES (?, ?, ?, ?, ?)",
                (now, action, rel_path, detail, status),
            )
            entry_id = int(cur.lastrowid or 0)
            # Mantenemos máximo 1000 entradas recientes para no inflar la BD
            self._conn.execute(
                "DELETE FROM activity WHERE id NOT IN "
                "(SELECT id FROM activity ORDER BY id DESC LIMIT 1000)"
            )
            return ActivityEntry(
                id=entry_id,
                timestamp=now,
                action=action,
                rel_path=rel_path,
                detail=detail,
                status=status,
            )

    def get_recent_activity(self, limit: int = 100) -> list[ActivityEntry]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM activity ORDER BY id DESC LIMIT ?", (limit,)
            ).fetchall()
            return [
                ActivityEntry(
                    id=int(r["id"]),
                    timestamp=float(r["timestamp"]),
                    action=r["action"],
                    rel_path=r["rel_path"],
                    detail=r["detail"],
                    status=r["status"],
                )
                for r in rows
            ]
