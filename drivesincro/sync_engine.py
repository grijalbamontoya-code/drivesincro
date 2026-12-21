"""Motor principal de sincronización bidireccional entre disco local y Google Drive."""

from __future__ import annotations

import datetime as dt
import hashlib
import logging
import os
import queue
import shutil
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Optional

from .auth import AuthError
from .config import AppConfig
from .constants import (
    CONFLICT_KEEP_BOTH,
    CONFLICT_PREFER_LOCAL,
    CONFLICT_PREFER_REMOTE,
    DOCS_MODE_EXPORT,
    DOCS_MODE_SHORTCUT,
    DOCS_MODE_SKIP,
    FOLDER_MIME,
    SHORTCUT_MIME,
)
from .drive_api import AccountInfo, DriveAPIClient, DriveAPIError, DriveChange, DriveFile
from .google_docs import (
    get_export_info,
    get_shortcut_extension,
    is_google_workspace_mime,
    is_shortcut_filename,
    is_unsupported_google_mime,
    write_shortcut_file,
)
from .state import ActivityEntry, FileRecord, StateDB
from .trash import move_to_trash
from .watcher import LocalEvent, LocalWatcher, should_ignore_rel_path

logger = logging.getLogger(__name__)


@dataclass
class SyncStatusSnapshot:
    """Instantánea inmutable del estado de sincronización para la UI y CLI."""

    state: str = "idle"          # idle, syncing, paused, error, offline, unconfigured
    message: str = "Listo"
    current_file: str = ""
    files_count: int = 0
    folders_count: int = 0
    storage_used: int = 0
    storage_limit: int = 0
    account_email: str = ""
    last_sync_ts: float = 0.0
    error_message: str = ""


def compute_md5(path: Path) -> str:
    """Calcula hash MD5 en streaming (mismo algoritmo que md5Checksum de Google Drive)."""
    digest = hashlib.md5()
    with path.open("rb") as fh:
        while True:
            chunk = fh.read(1024 * 1024)
            if not chunk:
                break
            digest.update(chunk)
    return digest.hexdigest()


def sanitize_filename(name: str) -> str:
    """Limpia caracteres inválidos en Linux para nombres provenientes de Google Drive."""
    cleaned = name.replace("/", "_").replace("\x00", "").strip()
    if cleaned in ("", ".", ".."):
        cleaned = f"sin_nombre_{abs(hash(name)) % 10000}"
    return cleaned


def disambiguate_name(name: str, used_names: set[str], is_folder: bool) -> str:
    """Desambigua nombres duplicados dentro de una misma carpeta en Google Drive."""
    if name not in used_names:
        return name
    p = Path(name)
    stem = name if is_folder else p.stem
    suffix = "" if is_folder else p.suffix
    counter = 2
    while True:
        candidate = f"{stem} ({counter}){suffix}"
        if candidate not in used_names:
            return candidate
        counter += 1


def make_conflict_path(path: Path) -> Path:
    """Genera un nombre seguro para copia de conflicto sin sobrescribir datos."""
    stamp = dt.datetime.now().strftime("%Y-%m-%d %H-%M-%S")
    stem = path.stem
    suffix = path.suffix
    candidate = path.with_name(f"{stem} (conflicto {stamp}){suffix}")
    counter = 2
    while candidate.exists():
        candidate = path.with_name(f"{stem} (conflicto {stamp} #{counter}){suffix}")
        counter += 1
    return candidate


class SyncEngine:
    """Motor bidireccional en tiempo real: inotify local + Google Drive Changes API."""

    def __init__(
        self,
        config: AppConfig,
        api: DriveAPIClient,
        state: StateDB,
        *,
        on_status: Optional[Callable[[SyncStatusSnapshot], None]] = None,
        on_activity: Optional[Callable[[ActivityEntry], None]] = None,
        on_notify: Optional[Callable[[str, str, str], None]] = None,
        debounce_seconds: float = 1.5,
    ) -> None:
        self.config = config
        self.api = api
        self.state = state
        self.on_status = on_status
        self.on_activity = on_activity
        self.on_notify = on_notify
        self._debounce_seconds = debounce_seconds

        self._lock = threading.RLock()
        self._stop_event = threading.Event()
        self._pause_event = threading.Event()
        if config.paused:
            self._pause_event.set()

        self._cmd_queue: queue.Queue[tuple[str, object]] = queue.Queue()
        self._worker_thread: Optional[threading.Thread] = None
        self._poller_thread: Optional[threading.Thread] = None
        self._watcher: Optional[LocalWatcher] = None

        self._root_id: str = state.get_meta("root_id", "")
        self._account: Optional[AccountInfo] = None
        self._status = SyncStatusSnapshot(
            state="paused" if config.paused else "idle",
            message="Pausado" if config.paused else "Iniciando...",
            account_email=config.account_email,
        )

    # --- Propiedades y estado ---

    def get_status(self) -> SyncStatusSnapshot:
        with self._lock:
            files_c, folders_c = self.state.count_files()
            self._status.files_count = files_c
            self._status.folders_count = folders_c
            return SyncStatusSnapshot(**self._status.__dict__)

    def _emit_status(
        self,
        *,
        state: Optional[str] = None,
        message: Optional[str] = None,
        current_file: Optional[str] = None,
        error_message: Optional[str] = None,
        last_sync_ts: Optional[float] = None,
    ) -> None:
        with self._lock:
            if state is not None:
                self._status.state = state
            if message is not None:
                self._status.message = message
            if current_file is not None:
                self._status.current_file = current_file
            if error_message is not None:
                self._status.error_message = error_message
            if last_sync_ts is not None:
                self._status.last_sync_ts = last_sync_ts
            if self._account:
                self._status.account_email = self._account.email
                self._status.storage_used = self._account.storage_used
                self._status.storage_limit = self._account.storage_limit
            snap = self.get_status()

        if self.on_status:
            try:
                self.on_status(snap)
            except Exception:
                logger.exception("Error en callback on_status")

    def _record_activity(
        self,
        action: str,
        rel_path: str,
        detail: str = "",
        status: str = "ok",
    ) -> None:
        entry = self.state.add_activity(action, rel_path, detail, status)
        if self.on_activity:
            try:
                self.on_activity(entry)
            except Exception:
                logger.exception("Error en callback on_activity")

    def _notify(self, title: str, body: str, urgency: str = "normal") -> None:
        if not self.config.notifications or not self.on_notify:
            return
        try:
            self.on_notify(title, body, urgency)
        except Exception:
            logger.debug("No se pudo enviar notificación de escritorio.")

    # --- Ciclo de vida ---

    def start(self) -> None:
        if self._worker_thread and self._worker_thread.is_alive():
            return
        self._stop_event.clear()
        self.config.sync_path.mkdir(parents=True, exist_ok=True)

        self._watcher = LocalWatcher(
            sync_root=self.config.sync_path,
            ignore_patterns=self.config.ignore_patterns,
            on_event=self._enqueue_local_event,
            debounce_seconds=self._debounce_seconds,
        )
        self._watcher.start()

        self._worker_thread = threading.Thread(
            target=self._worker_loop, name="drivesincro-worker", daemon=True
        )
        self._worker_thread.start()

        self._poller_thread = threading.Thread(
            target=self._poller_loop, name="drivesincro-poller", daemon=True
        )
        self._poller_thread.start()

        if not self._pause_event.is_set():
            self.trigger_full_sync()
        else:
            self._emit_status(state="paused", message="Sincronización pausada")

    def stop(self) -> None:
        self._stop_event.set()
        if self._watcher:
            self._watcher.stop()
            self._watcher = None
        self._cmd_queue.put(("stop", None))
        if self._worker_thread:
            self._worker_thread.join(timeout=8)
            self._worker_thread = None
        if self._poller_thread:
            self._poller_thread.join(timeout=5)
            self._poller_thread = None

    def pause(self) -> None:
        self._pause_event.set()
        self.config.paused = True
        self.config.save()
        self._emit_status(state="paused", message="Sincronización pausada", current_file="")

    def resume(self) -> None:
        self._pause_event.clear()
        self.config.paused = False
        self.config.save()
        self._emit_status(state="syncing", message="Reanudando sincronización...")
        self.trigger_full_sync()

    def is_paused(self) -> bool:
        return self._pause_event.is_set()

    def trigger_full_sync(self) -> None:
        self._cmd_queue.put(("full_sync", None))

    def trigger_poll_now(self) -> None:
        self._cmd_queue.put(("poll", None))

    def reload_config(self, config: AppConfig) -> None:
        self.config = config
        if self._watcher:
            self._watcher.update_ignore_patterns(config.ignore_patterns)

    def _enqueue_local_event(self, event: LocalEvent) -> None:
        if not self._stop_event.is_set():
            self._cmd_queue.put(("local_event", event))

    def _suppress_local(self, rel_path: str, ttl: float = 4.0) -> None:
        if self._watcher:
            self._watcher.suppress(rel_path, ttl=ttl)

    # --- Loops en segundo plano ---

    def _poller_loop(self) -> None:
        while not self._stop_event.is_set():
            interval = max(5, int(self.config.poll_interval))
            if self._stop_event.wait(interval):
                break
            if not self._pause_event.is_set():
                self._cmd_queue.put(("poll", None))

    def _worker_loop(self) -> None:
        while not self._stop_event.is_set():
            try:
                cmd, payload = self._cmd_queue.get(timeout=1.0)
            except queue.Empty:
                continue

            if cmd == "stop":
                break
            if self._pause_event.is_set():
                continue

            try:
                if cmd == "full_sync":
                    self.full_reconcile()
                elif cmd == "poll":
                    self.poll_remote_changes()
                elif cmd == "local_event" and isinstance(payload, LocalEvent):
                    self.handle_local_event(payload)
            except AuthError as exc:
                logger.error("Error de autenticación: %s", exc)
                self._record_activity("error", "", str(exc), status="error")
                self._emit_status(
                    state="error",
                    message="Sesión expirada. Vuelve a iniciar sesión.",
                    current_file="",
                    error_message=str(exc),
                )
                self._notify("DriveSincro — Sesión expirada", str(exc), urgency="critical")
            except DriveAPIError as exc:
                logger.warning("Error de Google Drive API: %s", exc)
                is_net = "conexión" in str(exc).lower()
                self._emit_status(
                    state="offline" if is_net else "error",
                    message="Sin conexión con Google Drive" if is_net else "Error temporal de sincronización",
                    current_file="",
                    error_message=str(exc),
                )
            except Exception as exc:
                logger.exception("Error inesperado en sincronización: %s", exc)
                self._record_activity("error", "", str(exc), status="error")
                self._emit_status(
                    state="error",
                    message=f"Error: {exc}",
                    current_file="",
                    error_message=str(exc),
                )

    # --- Helpers de cuenta y rutas ---

    def _ensure_account_and_root(self) -> str:
        if not self._account or not self._root_id:
            info = self.api.get_about()
            self._account = info
            self._root_id = info.root_id
            self.state.set_meta("root_id", info.root_id)
            if info.email and info.email != self.config.account_email:
                self.config.account_email = info.email
                self.config.account_name = info.display_name
                self.config.save()
        return self._root_id

    def _refresh_quota_best_effort(self) -> None:
        try:
            self._account = self.api.get_about()
            self._root_id = self._account.root_id
            self.state.set_meta("root_id", self._root_id)
        except Exception:
            pass

    def _local_path(self, rel_path: str) -> Path:
        return self.config.sync_path / rel_path

    def _remote_local_name(self, df: DriveFile) -> Optional[str]:
        """Calcula el nombre de archivo local correspondiente a un objeto de Google Drive."""
        if df.mime_type == SHORTCUT_MIME:
            return None
        base = sanitize_filename(df.name)
        if df.is_folder:
            return base
        if is_google_workspace_mime(df.mime_type):
            if self.config.docs_mode == DOCS_MODE_SKIP:
                return None
            if self.config.docs_mode == DOCS_MODE_EXPORT:
                ext, export_mime = get_export_info(df.mime_type)
                if ext and export_mime:
                    return base if base.lower().endswith(ext) else f"{base}{ext}"
                # Si ese tipo (p. ej. Sites/Maps) no tiene export Office, creamos acceso directo
            ext = get_shortcut_extension(df.mime_type)
            return base if base.lower().endswith(ext) else f"{base}{ext}"
        if is_unsupported_google_mime(df.mime_type):
            return None
        return base

    def _is_remote_shortcut_item(self, df: DriveFile) -> bool:
        if not is_google_workspace_mime(df.mime_type):
            return False
        if self.config.docs_mode == DOCS_MODE_EXPORT:
            ext, export_mime = get_export_info(df.mime_type)
            return not (ext and export_mime)
        return self.config.docs_mode == DOCS_MODE_SHORTCUT

    def _build_remote_tree(self, items: list[DriveFile], root_id: str) -> dict[str, tuple[DriveFile, str]]:
        """Construye mapa drive_id -> (DriveFile, rel_path) para todos los ítems bajo Mi unidad."""
        by_id: dict[str, DriveFile] = {item.id: item for item in items if not item.trashed}
        children_by_parent: dict[str, list[DriveFile]] = {}
        for item in by_id.values():
            parent = item.parents[0] if item.parents else ""
            if parent:
                children_by_parent.setdefault(parent, []).append(item)

        resolved: dict[str, tuple[DriveFile, str]] = {}

        def walk(parent_id: str, prefix: str) -> None:
            children = children_by_parent.get(parent_id, [])
            # Orden determinístico para desambiguar nombres repetidos siempre igual
            children.sort(key=lambda x: (not x.is_folder, x.created_time or 0.0, x.id))
            used_names: set[str] = set()
            for child in children:
                raw_name = self._remote_local_name(child)
                if not raw_name:
                    continue
                # Si ya estaba mapeado en BD bajo el mismo padre, preservamos su nombre si está libre
                existing = self.state.get_by_id(child.id)
                preferred = raw_name
                if existing and existing.parent_id == parent_id:
                    prev_name = Path(existing.rel_path).name
                    if prev_name not in used_names:
                        preferred = prev_name
                final_name = disambiguate_name(preferred, used_names, child.is_folder)
                used_names.add(final_name)
                rel = f"{prefix}/{final_name}" if prefix else final_name
                resolved[child.id] = (child, rel)
                if child.is_folder:
                    walk(child.id, rel)

        walk(root_id, "")
        return resolved

    def _scan_local_tree(self) -> tuple[dict[str, Path], dict[str, Path]]:
        """Escanea la carpeta local retornando (carpetas, archivos) indexados por rel_path."""
        dirs: dict[str, Path] = {}
        files: dict[str, Path] = {}
        root = self.config.sync_path
        root.mkdir(parents=True, exist_ok=True)

        for current_root, dirnames, filenames in os.walk(root):
            cur_path = Path(current_root)
            rel_dir = cur_path.relative_to(root).as_posix()
            rel_prefix = "" if rel_dir == "." else rel_dir

            # Filtrar subdirectorios ignorados in-place para no descender en ellos
            kept_dirs: list[str] = []
            for d in sorted(dirnames):
                d_rel = f"{rel_prefix}/{d}" if rel_prefix else d
                if not should_ignore_rel_path(d_rel, self.config.ignore_patterns):
                    kept_dirs.append(d)
                    dirs[d_rel] = cur_path / d
            dirnames[:] = kept_dirs

            for f in sorted(filenames):
                f_rel = f"{rel_prefix}/{f}" if rel_prefix else f
                if not should_ignore_rel_path(f_rel, self.config.ignore_patterns):
                    p = cur_path / f
                    if p.is_file() and not p.is_symlink():
                        files[f_rel] = p

        return dirs, files

    # --- Operaciones atómicas de transferencia ---

    def _download_remote_file(self, df: DriveFile, rel_path: str) -> FileRecord:
        local_path = self._local_path(rel_path)
        self._emit_status(state="syncing", message=f"Descargando {rel_path}", current_file=rel_path)
        self._suppress_local(rel_path, ttl=5.0)
        local_path.parent.mkdir(parents=True, exist_ok=True)

        is_shortcut = self._is_remote_shortcut_item(df)
        if is_shortcut:
            write_shortcut_file(
                local_path,
                file_id=df.id,
                mime_type=df.mime_type,
                web_view_link=df.web_view_link,
                email=self.config.account_email,
            )
        elif is_google_workspace_mime(df.mime_type):
            _, export_mime = get_export_info(df.mime_type)
            self.api.export_google_doc(df.id, export_mime, local_path)
        else:
            self.api.download_file(df.id, local_path)

        # Ajustamos mtime local al de Google Drive para referencia precisa
        if df.modified_time > 0:
            try:
                os.utime(local_path, (df.modified_time, df.modified_time))
            except OSError:
                pass

        self._suppress_local(rel_path, ttl=4.0)
        st = local_path.stat()
        local_md5 = df.md5_checksum if (df.md5_checksum and not is_google_workspace_mime(df.mime_type)) else compute_md5(local_path)
        rec = FileRecord(
            drive_id=df.id,
            parent_id=df.parents[0] if df.parents else self._root_id,
            rel_path=rel_path,
            name=df.name,
            mime_type=df.mime_type,
            md5_checksum=local_md5,
            remote_mtime=df.modified_time,
            local_mtime=st.st_mtime,
            local_size=st.st_size,
            is_folder=False,
            is_shortcut=is_shortcut,
            last_synced_at=time.time(),
        )
        self.state.upsert_file(rec)
        self._record_activity("download", rel_path, "Descargado desde Google Drive")
        return rec

    def _ensure_remote_parent_id(self, rel_path: str) -> str:
        """Asegura que toda la jerarquía de carpetas padre exista en Google Drive."""
        root_id = self._ensure_account_and_root()
        parent_rel = Path(rel_path).parent.as_posix()
        if parent_rel in ("", "."):
            return root_id

        existing = self.state.get_by_path(parent_rel)
        if existing and existing.is_folder:
            return existing.drive_id

        grandparent_id = self._ensure_remote_parent_id(parent_rel)
        folder_name = Path(parent_rel).name
        created = self.api.create_folder(folder_name, grandparent_id)
        local_dir = self._local_path(parent_rel)
        mtime = local_dir.stat().st_mtime if local_dir.exists() else time.time()
        rec = FileRecord(
            drive_id=created.id,
            parent_id=grandparent_id,
            rel_path=parent_rel,
            name=created.name,
            mime_type=FOLDER_MIME,
            md5_checksum="",
            remote_mtime=created.modified_time,
            local_mtime=mtime,
            local_size=0,
            is_folder=True,
            is_shortcut=False,
            last_synced_at=time.time(),
        )
        self.state.upsert_file(rec)
        self._record_activity("upload", parent_rel, "Carpeta creada en Google Drive")
        return created.id

    def _upload_new_local_file(self, rel_path: str) -> Optional[FileRecord]:
        local_path = self._local_path(rel_path)
        if not local_path.is_file() or local_path.is_symlink():
            return None
        if is_shortcut_filename(local_path):
            # Los accesos directos .gdoc/.gsheet son generados desde la nube, no se suben como binarios
            return None

        self._emit_status(state="syncing", message=f"Subiendo {rel_path}", current_file=rel_path)
        parent_id = self._ensure_remote_parent_id(rel_path)
        uploaded = self.api.upload_new_file(local_path, local_path.name, parent_id)

        st = local_path.stat()
        local_md5 = uploaded.md5_checksum or compute_md5(local_path)
        rec = FileRecord(
            drive_id=uploaded.id,
            parent_id=parent_id,
            rel_path=rel_path,
            name=uploaded.name,
            mime_type=uploaded.mime_type,
            md5_checksum=local_md5,
            remote_mtime=uploaded.modified_time,
            local_mtime=st.st_mtime,
            local_size=st.st_size,
            is_folder=False,
            is_shortcut=False,
            last_synced_at=time.time(),
        )
        self.state.upsert_file(rec)
        self._record_activity("upload", rel_path, "Subido a Google Drive")
        return rec

    def _upload_updated_local_file(self, rel_path: str, existing: FileRecord) -> Optional[FileRecord]:
        local_path = self._local_path(rel_path)
        if not local_path.is_file() or local_path.is_symlink():
            return None
        if existing.is_shortcut:
            return existing

        local_md5 = compute_md5(local_path)
        if existing.md5_checksum and local_md5 == existing.md5_checksum:
            # Solo cambió el mtime sin cambiar contenido: actualizamos baseline local
            st = local_path.stat()
            existing.local_mtime = st.st_mtime
            existing.local_size = st.st_size
            existing.last_synced_at = time.time()
            self.state.upsert_file(existing)
            return existing

        self._emit_status(state="syncing", message=f"Actualizando {rel_path}", current_file=rel_path)
        upload_mime: Optional[str] = None
        if is_google_workspace_mime(existing.mime_type):
            _, export_mime = get_export_info(existing.mime_type)
            upload_mime = export_mime or None

        updated = self.api.update_file_content(existing.drive_id, local_path, mime_type=upload_mime)
        st = local_path.stat()
        rec = FileRecord(
            drive_id=existing.drive_id,
            parent_id=updated.parents[0] if updated.parents else existing.parent_id,
            rel_path=rel_path,
            name=updated.name,
            mime_type=updated.mime_type or existing.mime_type,
            md5_checksum=updated.md5_checksum or local_md5,
            remote_mtime=updated.modified_time,
            local_mtime=st.st_mtime,
            local_size=st.st_size,
            is_folder=False,
            is_shortcut=False,
            last_synced_at=time.time(),
        )
        self.state.upsert_file(rec)
        self._record_activity("upload", rel_path, "Actualizado en Google Drive")
        return rec

    def _has_local_changed(self, local_path: Path, db_rec: FileRecord) -> bool:
        if not local_path.is_file():
            return False
        if db_rec.is_shortcut:
            return False
        st = local_path.stat()
        if st.st_size == db_rec.local_size and abs(st.st_mtime - db_rec.local_mtime) <= 1.5:
            return False
        if db_rec.md5_checksum:
            return compute_md5(local_path) != db_rec.md5_checksum
        return True

    @staticmethod
    def _has_remote_changed(df: DriveFile, db_rec: FileRecord) -> bool:
        if df.is_folder:
            return False
        if df.md5_checksum and db_rec.md5_checksum and not is_google_workspace_mime(df.mime_type):
            return df.md5_checksum != db_rec.md5_checksum
        return abs(df.modified_time - db_rec.remote_mtime) > 1.5

    def _resolve_conflict(self, df: DriveFile, rel_path: str, db_rec: Optional[FileRecord]) -> None:
        """Resuelve conflictos simultáneos según la política configurada."""
        policy = self.config.conflict_policy
        local_path = self._local_path(rel_path)

        if policy == CONFLICT_PREFER_LOCAL and db_rec:
            self._upload_updated_local_file(rel_path, db_rec)
            self._record_activity("conflict", rel_path, "Conflicto resuelto manteniendo versión local", status="warning")
            return

        if policy == CONFLICT_PREFER_REMOTE:
            self._download_remote_file(df, rel_path)
            self._record_activity("conflict", rel_path, "Conflicto resuelto manteniendo versión de la nube", status="warning")
            return

        # Política por defecto (CONFLICT_KEEP_BOTH): jamás perder datos
        conflict_local = make_conflict_path(local_path)
        conflict_rel = conflict_local.relative_to(self.config.sync_path).as_posix()
        self._suppress_local(rel_path, ttl=5.0)
        self._suppress_local(conflict_rel, ttl=5.0)
        shutil.move(str(local_path), str(conflict_local))

        # Descargamos la versión de la nube en el nombre original y subimos la copia local
        self._download_remote_file(df, rel_path)
        self._upload_new_local_file(conflict_rel)
        detail = f"Conflicto detectado: se guardó copia local como '{conflict_local.name}'"
        self._record_activity("conflict", rel_path, detail, status="warning")
        self._notify("DriveSincro — Conflicto de archivo", f"{rel_path}: {detail}", urgency="normal")

    # --- 1. Reconciliación completa (arranque / sincronización inicial / reescaneo) ---

    def full_reconcile(self) -> None:
        with self._lock:
            self._emit_status(
                state="syncing",
                message="Analizando archivos en Google Drive y en el equipo...",
                current_file="",
                error_message="",
            )
            root_id = self._ensure_account_and_root()
            self._refresh_quota_best_effort()

            # Capturamos el token de cambios ANTES del escaneo para no perder cambios intermedios
            captured_token = self.api.get_start_page_token()

            remote_items = self.api.list_all_my_drive_items()
            remote_tree = self._build_remote_tree(remote_items, root_id)

            remote_folders_by_path: dict[str, DriveFile] = {}
            remote_files_by_path: dict[str, DriveFile] = {}
            for df, rel in remote_tree.values():
                if df.is_folder:
                    remote_folders_by_path[rel] = df
                else:
                    remote_files_by_path[rel] = df

            local_dirs, local_files = self._scan_local_tree()
            db_records = self.state.get_all_files()
            db_by_id = {r.drive_id: r for r in db_records}
            db_by_path = {r.rel_path: r for r in db_records}

            # --- Paso A: Reconciliar carpetas (de menor a mayor profundidad) ---
            all_dir_paths = sorted(
                set(remote_folders_by_path.keys())
                | set(local_dirs.keys())
                | {r.rel_path for r in db_records if r.is_folder},
                key=lambda p: (p.count("/"), p),
            )

            trashed_dir_prefixes: list[str] = []

            def is_under_trashed(path: str) -> bool:
                return any(path == pref or path.startswith(pref + "/") for pref in trashed_dir_prefixes)

            for rel in all_dir_paths:
                if self._stop_event.is_set() or self._pause_event.is_set():
                    return
                if is_under_trashed(rel):
                    continue

                rem = remote_folders_by_path.get(rel)
                loc = local_dirs.get(rel)
                db_rec = db_by_path.get(rel)

                if rem and loc:
                    # Existe en ambos lados: aseguramos registro en BD
                    self.state.upsert_file(
                        FileRecord(
                            drive_id=rem.id,
                            parent_id=rem.parents[0] if rem.parents else root_id,
                            rel_path=rel,
                            name=rem.name,
                            mime_type=FOLDER_MIME,
                            md5_checksum="",
                            remote_mtime=rem.modified_time,
                            local_mtime=loc.stat().st_mtime,
                            local_size=0,
                            is_folder=True,
                            is_shortcut=False,
                            last_synced_at=time.time(),
                        )
                    )
                elif rem and not loc:
                    if db_rec and db_rec.drive_id == rem.id:
                        # Estaba sincronizada y el usuario la borró localmente -> enviar a papelera en Drive
                        self.api.trash_file(rem.id)
                        self.state.delete_by_path_and_descendants(rel)
                        self._record_activity("delete_remote", rel, "Carpeta enviada a la papelera de Drive")
                        trashed_dir_prefixes.append(rel)
                    else:
                        # Nueva carpeta remota (o renombrada remotamente) -> crear localmente
                        target = self._local_path(rel)
                        self._suppress_local(rel, ttl=4.0)
                        target.mkdir(parents=True, exist_ok=True)
                        self.state.upsert_file(
                            FileRecord(
                                drive_id=rem.id,
                                parent_id=rem.parents[0] if rem.parents else root_id,
                                rel_path=rel,
                                name=rem.name,
                                mime_type=FOLDER_MIME,
                                md5_checksum="",
                                remote_mtime=rem.modified_time,
                                local_mtime=target.stat().st_mtime,
                                local_size=0,
                                is_folder=True,
                                is_shortcut=False,
                                last_synced_at=time.time(),
                            )
                        )
                        self._record_activity("download", rel, "Carpeta creada localmente")
                elif loc and not rem:
                    if db_rec:
                        # Existía en BD pero fue eliminada en Drive
                        # Verificamos si contiene archivos nuevos/modificados localmente antes de borrarla
                        has_local_edits = any(
                            f_rel.startswith(rel + "/")
                            and (
                                f_rel not in db_by_path
                                or self._has_local_changed(f_path, db_by_path[f_rel])
                            )
                            for f_rel, f_path in local_files.items()
                        )
                        if not has_local_edits:
                            self._suppress_local(rel, ttl=5.0)
                            move_to_trash(loc)
                            self.state.delete_by_path_and_descendants(rel)
                            self._record_activity("delete_local", rel, "Carpeta movida a la papelera local")
                            trashed_dir_prefixes.append(rel)
                        else:
                            # Conservamos ediciones locales recreando carpeta en Drive
                            self.state.delete_by_id(db_rec.drive_id)
                            self._ensure_remote_parent_id(rel + "/placeholder")
                    else:
                        # Nueva carpeta local -> crear en Google Drive
                        parent_id = self._ensure_remote_parent_id(rel)
                        created = self.api.create_folder(loc.name, parent_id)
                        self.state.upsert_file(
                            FileRecord(
                                drive_id=created.id,
                                parent_id=parent_id,
                                rel_path=rel,
                                name=created.name,
                                mime_type=FOLDER_MIME,
                                md5_checksum="",
                                remote_mtime=created.modified_time,
                                local_mtime=loc.stat().st_mtime,
                                local_size=0,
                                is_folder=True,
                                is_shortcut=False,
                                last_synced_at=time.time(),
                            )
                        )
                        self._record_activity("upload", rel, "Carpeta creada en Google Drive")
                elif db_rec and not rem and not loc:
                    self.state.delete_by_id(db_rec.drive_id)

            # --- Paso B: Reconciliar archivos ---
            # Refrescamos archivos locales por si una carpeta fue movida a la papelera
            _, local_files = self._scan_local_tree()
            all_file_paths = sorted(
                set(remote_files_by_path.keys())
                | set(local_files.keys())
                | {r.rel_path for r in db_records if not r.is_folder}
            )

            for rel in all_file_paths:
                if self._stop_event.is_set() or self._pause_event.is_set():
                    return
                if is_under_trashed(rel):
                    continue

                rem = remote_files_by_path.get(rel)
                loc = local_files.get(rel)
                db_rec = self.state.get_by_path(rel)
                if not db_rec and rem:
                    db_rec = db_by_id.get(rem.id)

                if rem and not loc:
                    if db_rec and db_rec.drive_id == rem.id and db_rec.rel_path == rel:
                        # Archivo eliminado localmente mientras la app no corría
                        if self._has_remote_changed(rem, db_rec):
                            # Si cambió en la nube, priorizamos no perder cambios remotos
                            self._download_remote_file(rem, rel)
                        else:
                            self.api.trash_file(rem.id)
                            self.state.delete_by_id(rem.id)
                            self._record_activity("delete_remote", rel, "Enviado a la papelera de Drive")
                    else:
                        # Nuevo archivo en la nube (o movido de ruta en la nube)
                        if db_rec and db_rec.rel_path != rel:
                            old_local = self._local_path(db_rec.rel_path)
                            if old_local.exists() and not self._has_local_changed(old_local, db_rec):
                                self._suppress_local(db_rec.rel_path, ttl=4.0)
                                self._suppress_local(rel, ttl=4.0)
                                target = self._local_path(rel)
                                target.parent.mkdir(parents=True, exist_ok=True)
                                shutil.move(str(old_local), str(target))
                                if not self._has_remote_changed(rem, db_rec):
                                    st = target.stat()
                                    db_rec.rel_path = rel
                                    db_rec.name = rem.name
                                    db_rec.parent_id = rem.parents[0] if rem.parents else root_id
                                    db_rec.local_mtime = st.st_mtime
                                    db_rec.last_synced_at = time.time()
                                    self.state.upsert_file(db_rec)
                                    self._record_activity("rename", rel, "Movido/renombrado desde Google Drive")
                                    continue
                        self._download_remote_file(rem, rel)

                elif loc and not rem:
                    if not loc.exists():
                        continue
                    if db_rec and db_rec.rel_path == rel:
                        # Eliminado en Drive mientras la app no estaba corriendo
                        if self._has_local_changed(loc, db_rec):
                            # Conservamos cambios locales subiendo como archivo nuevo
                            self.state.delete_by_id(db_rec.drive_id)
                            self._upload_new_local_file(rel)
                        else:
                            self._suppress_local(rel, ttl=4.0)
                            move_to_trash(loc)
                            self.state.delete_by_id(db_rec.drive_id)
                            self._record_activity("delete_local", rel, "Movido a la papelera local")
                    else:
                        # Archivo nuevo local -> subir a Drive
                        self._upload_new_local_file(rel)

                elif rem and loc:
                    if db_rec and db_rec.drive_id == rem.id:
                        rem_changed = self._has_remote_changed(rem, db_rec)
                        loc_changed = self._has_local_changed(loc, db_rec)
                        if rem_changed and loc_changed:
                            self._resolve_conflict(rem, rel, db_rec)
                        elif rem_changed:
                            self._download_remote_file(rem, rel)
                        elif loc_changed:
                            self._upload_updated_local_file(rel, db_rec)
                        else:
                            # Sin cambios, pero actualizamos rel_path si varió
                            if db_rec.rel_path != rel:
                                db_rec.rel_path = rel
                                self.state.upsert_file(db_rec)
                    else:
                        # Existe en ambos lados sin registro previo (p. ej. primera sincronización sobre carpeta ya existente)
                        is_shortcut = self._is_remote_shortcut_item(rem)
                        local_md5 = compute_md5(loc)
                        if not is_shortcut and rem.md5_checksum and local_md5 == rem.md5_checksum:
                            st = loc.stat()
                            self.state.upsert_file(
                                FileRecord(
                                    drive_id=rem.id,
                                    parent_id=rem.parents[0] if rem.parents else root_id,
                                    rel_path=rel,
                                    name=rem.name,
                                    mime_type=rem.mime_type,
                                    md5_checksum=rem.md5_checksum,
                                    remote_mtime=rem.modified_time,
                                    local_mtime=st.st_mtime,
                                    local_size=st.st_size,
                                    is_folder=False,
                                    is_shortcut=False,
                                    last_synced_at=time.time(),
                                )
                            )
                        elif is_shortcut and is_shortcut_filename(loc):
                            self._download_remote_file(rem, rel)
                        else:
                            self._resolve_conflict(rem, rel, None)

                elif db_rec and not rem and not loc:
                    self.state.delete_by_id(db_rec.drive_id)

            self.state.set_meta("start_page_token", captured_token)
            now = time.time()
            self._emit_status(
                state="idle",
                message="Todo sincronizado",
                current_file="",
                error_message="",
                last_sync_ts=now,
            )

    # --- 2. Sincronización incremental desde la nube (Changes API) ---

    def poll_remote_changes(self) -> None:
        with self._lock:
            token = self.state.get_meta("start_page_token", "")
            if not token:
                self.full_reconcile()
                return

            root_id = self._ensure_account_and_root()
            changes, new_token = self.api.list_changes(token)
            if not changes:
                if new_token and new_token != token:
                    self.state.set_meta("start_page_token", new_token)
                self._emit_status(state="idle", message="Todo sincronizado", current_file="", last_sync_ts=time.time())
                return

            self._emit_status(state="syncing", message="Aplicando cambios de Google Drive...")

            # Procesamos carpetas primero para que los padres existan antes que sus archivos
            folder_changes: list[DriveChange] = []
            other_changes: list[DriveChange] = []
            for ch in changes:
                if ch.file and ch.file.is_folder and not ch.removed and not ch.file.trashed:
                    folder_changes.append(ch)
                else:
                    other_changes.append(ch)

            for ch in folder_changes + other_changes:
                if self._stop_event.is_set() or self._pause_event.is_set():
                    return
                self._apply_single_remote_change(ch, root_id)

            if new_token:
                self.state.set_meta("start_page_token", new_token)
            self._refresh_quota_best_effort()
            self._emit_status(
                state="idle",
                message="Todo sincronizado",
                current_file="",
                error_message="",
                last_sync_ts=time.time(),
            )

    def _resolve_remote_parent_rel_path(self, parent_id: str, root_id: str) -> Optional[str]:
        """Resuelve la ruta relativa local de un parent_id de Drive, creándolo si falta."""
        if not parent_id:
            return None
        if parent_id == root_id:
            return ""
        rec = self.state.get_by_id(parent_id)
        if rec and rec.is_folder:
            return rec.rel_path

        # Consultamos en la API la cadena de padres por si la carpeta acaba de crearse
        df = self.api.get_file(parent_id)
        if not df or df.trashed or not df.is_folder:
            return None
        grandparent_id = df.parents[0] if df.parents else ""
        grand_rel = self._resolve_remote_parent_rel_path(grandparent_id, root_id)
        if grand_rel is None:
            return None

        folder_name = sanitize_filename(df.name)
        rel = f"{grand_rel}/{folder_name}" if grand_rel else folder_name
        local_dir = self._local_path(rel)
        self._suppress_local(rel, ttl=4.0)
        local_dir.mkdir(parents=True, exist_ok=True)
        self.state.upsert_file(
            FileRecord(
                drive_id=df.id,
                parent_id=grandparent_id,
                rel_path=rel,
                name=df.name,
                mime_type=FOLDER_MIME,
                md5_checksum="",
                remote_mtime=df.modified_time,
                local_mtime=local_dir.stat().st_mtime,
                local_size=0,
                is_folder=True,
                is_shortcut=False,
                last_synced_at=time.time(),
            )
        )
        return rel

    def _apply_single_remote_change(self, ch: DriveChange, root_id: str) -> None:
        existing = self.state.get_by_id(ch.file_id)

        # Caso 1: eliminado o enviado a la papelera en Google Drive
        if ch.removed or ch.file is None or ch.file.trashed:
            if not existing:
                return
            local_path = self._local_path(existing.rel_path)
            if existing.is_folder:
                if local_path.exists():
                    self._suppress_local(existing.rel_path, ttl=5.0)
                    move_to_trash(local_path)
                self.state.delete_by_path_and_descendants(existing.rel_path)
                self._record_activity("delete_local", existing.rel_path, "Carpeta eliminada en Drive → Papelera local")
            else:
                if local_path.exists():
                    if self._has_local_changed(local_path, existing):
                        # Si tenía cambios locales sin subir, los preservamos re-subiendo
                        self.state.delete_by_id(existing.drive_id)
                        self._upload_new_local_file(existing.rel_path)
                        return
                    self._suppress_local(existing.rel_path, ttl=4.0)
                    move_to_trash(local_path)
                self.state.delete_by_id(existing.drive_id)
                self._record_activity("delete_local", existing.rel_path, "Eliminado en Drive → Papelera local")
            return

        df = ch.file
        local_name = self._remote_local_name(df)
        if not local_name:
            return

        parent_id = df.parents[0] if df.parents else ""
        parent_rel = self._resolve_remote_parent_rel_path(parent_id, root_id)
        if parent_rel is None:
            # Fuera de Mi unidad (p. ej. compartido por otro usuario y no enlazado aquí)
            return

        target_rel = f"{parent_rel}/{local_name}" if parent_rel else local_name
        # Evitar colisión si otro drive_id ocupa target_rel
        occupant = self.state.get_by_path(target_rel)
        if occupant and occupant.drive_id != df.id:
            siblings = {
                Path(r.rel_path).name
                for r in self.state.get_all_files()
                if (Path(r.rel_path).parent.as_posix() if Path(r.rel_path).parent.as_posix() != "." else "") == parent_rel
                and r.drive_id != df.id
            }
            unique_name = disambiguate_name(local_name, siblings, df.is_folder)
            target_rel = f"{parent_rel}/{unique_name}" if parent_rel else unique_name

        # Caso 2: carpeta nueva o renombrada/movida
        if df.is_folder:
            target_path = self._local_path(target_rel)
            if existing and existing.rel_path != target_rel:
                old_path = self._local_path(existing.rel_path)
                if old_path.exists():
                    self._suppress_local(existing.rel_path, ttl=5.0)
                    self._suppress_local(target_rel, ttl=5.0)
                    target_path.parent.mkdir(parents=True, exist_ok=True)
                    shutil.move(str(old_path), str(target_path))
                else:
                    self._suppress_local(target_rel, ttl=4.0)
                    target_path.mkdir(parents=True, exist_ok=True)
                self.state.update_subtree_prefix(existing.rel_path, target_rel)
                self._record_activity("rename", target_rel, f"Carpeta movida desde '{existing.rel_path}'")
            elif not target_path.exists():
                self._suppress_local(target_rel, ttl=4.0)
                target_path.mkdir(parents=True, exist_ok=True)
                self._record_activity("download", target_rel, "Carpeta creada desde Google Drive")

            self.state.upsert_file(
                FileRecord(
                    drive_id=df.id,
                    parent_id=parent_id,
                    rel_path=target_rel,
                    name=df.name,
                    mime_type=FOLDER_MIME,
                    md5_checksum="",
                    remote_mtime=df.modified_time,
                    local_mtime=target_path.stat().st_mtime if target_path.exists() else time.time(),
                    local_size=0,
                    is_folder=True,
                    is_shortcut=False,
                    last_synced_at=time.time(),
                )
            )
            return

        # Caso 3: archivo existente renombrado/movido en la nube
        if existing and existing.rel_path != target_rel:
            old_path = self._local_path(existing.rel_path)
            new_path = self._local_path(target_rel)
            if old_path.exists():
                self._suppress_local(existing.rel_path, ttl=5.0)
                self._suppress_local(target_rel, ttl=5.0)
                new_path.parent.mkdir(parents=True, exist_ok=True)
                shutil.move(str(old_path), str(new_path))
                existing.rel_path = target_rel
                existing.parent_id = parent_id
                existing.name = df.name
                self.state.upsert_file(existing)
                self._record_activity("rename", target_rel, f"Renombrado/movido desde '{old_path.name}'")

        # Caso 4: contenido nuevo o actualizado en la nube
        target_path = self._local_path(target_rel)
        if existing:
            if not self._has_remote_changed(df, existing) and target_path.exists():
                return
            if target_path.exists() and self._has_local_changed(target_path, existing):
                self._resolve_conflict(df, target_rel, existing)
                return
            self._download_remote_file(df, target_rel)
        else:
            if target_path.exists():
                local_md5 = compute_md5(target_path)
                if df.md5_checksum and local_md5 == df.md5_checksum:
                    st = target_path.stat()
                    self.state.upsert_file(
                        FileRecord(
                            drive_id=df.id,
                            parent_id=parent_id,
                            rel_path=target_rel,
                            name=df.name,
                            mime_type=df.mime_type,
                            md5_checksum=df.md5_checksum,
                            remote_mtime=df.modified_time,
                            local_mtime=st.st_mtime,
                            local_size=st.st_size,
                            is_folder=False,
                            is_shortcut=False,
                            last_synced_at=time.time(),
                        )
                    )
                    return
                self._resolve_conflict(df, target_rel, None)
                return
            self._download_remote_file(df, target_rel)

    # --- 3. Eventos locales en tiempo real (inotify) ---

    def handle_local_event(self, event: LocalEvent) -> None:
        with self._lock:
            root_id = self._ensure_account_and_root()

            if event.kind == "upsert":
                local_path = self._local_path(event.rel_path)
                if not local_path.exists():
                    return

                if local_path.is_dir():
                    existing = self.state.get_by_path(event.rel_path)
                    if not existing:
                        parent_id = self._ensure_remote_parent_id(event.rel_path)
                        created = self.api.create_folder(local_path.name, parent_id)
                        self.state.upsert_file(
                            FileRecord(
                                drive_id=created.id,
                                parent_id=parent_id,
                                rel_path=event.rel_path,
                                name=created.name,
                                mime_type=FOLDER_MIME,
                                md5_checksum="",
                                remote_mtime=created.modified_time,
                                local_mtime=local_path.stat().st_mtime,
                                local_size=0,
                                is_folder=True,
                                is_shortcut=False,
                                last_synced_at=time.time(),
                            )
                        )
                        self._record_activity("upload", event.rel_path, "Carpeta creada en Google Drive")
                    # Si se copió una carpeta llena de archivos de golpe, escaneamos su interior
                    self._sync_new_local_subtree(local_path)
                else:
                    existing = self.state.get_by_path(event.rel_path)
                    if existing:
                        if self._has_local_changed(local_path, existing):
                            self._upload_updated_local_file(event.rel_path, existing)
                    else:
                        self._upload_new_local_file(event.rel_path)

            elif event.kind == "move":
                src_rec = self.state.get_by_path(event.src_rel_path)
                dest_path = self._local_path(event.rel_path)
                if not dest_path.exists():
                    return

                if src_rec:
                    self._emit_status(state="syncing", message=f"Moviendo {event.rel_path}", current_file=event.rel_path)
                    new_parent_id = self._ensure_remote_parent_id(event.rel_path)
                    old_parent_id = src_rec.parent_id or root_id
                    add_p = new_parent_id if new_parent_id != old_parent_id else None
                    rem_p = old_parent_id if new_parent_id != old_parent_id else None

                    # Para accesos directos .gdoc, quitamos la extensión al renombrar en Drive
                    new_remote_name = dest_path.name
                    if src_rec.is_shortcut:
                        ext = get_shortcut_extension(src_rec.mime_type)
                        if ext and new_remote_name.lower().endswith(ext):
                            new_remote_name = new_remote_name[: -len(ext)]

                    updated = self.api.update_file_metadata(
                        src_rec.drive_id,
                        name=new_remote_name,
                        add_parents=add_p,
                        remove_parents=rem_p,
                    )
                    old_rel = src_rec.rel_path
                    src_rec.rel_path = event.rel_path
                    src_rec.parent_id = new_parent_id
                    src_rec.name = updated.name
                    src_rec.remote_mtime = updated.modified_time
                    src_rec.local_mtime = dest_path.stat().st_mtime
                    src_rec.last_synced_at = time.time()
                    self.state.upsert_file(src_rec)
                    if src_rec.is_folder:
                        self.state.update_subtree_prefix(old_rel, event.rel_path)
                    self._record_activity("rename", event.rel_path, f"Renombrado/movido en Google Drive desde '{old_rel}'")
                else:
                    # El origen no estaba registrado: tratamos el destino como creación nueva
                    self.handle_local_event(
                        LocalEvent(kind="upsert", rel_path=event.rel_path, is_dir=dest_path.is_dir())
                    )

            elif event.kind == "delete":
                local_path = self._local_path(event.rel_path)
                if local_path.exists():
                    # Fue recreado antes de que expirara el debounce
                    return
                existing = self.state.get_by_path(event.rel_path)
                if existing:
                    self._emit_status(state="syncing", message=f"Eliminando {event.rel_path}", current_file=event.rel_path)
                    self.api.trash_file(existing.drive_id)
                    if existing.is_folder:
                        self.state.delete_by_path_and_descendants(existing.rel_path)
                    else:
                        self.state.delete_by_id(existing.drive_id)
                    self._record_activity("delete_remote", event.rel_path, "Enviado a la papelera de Google Drive")

            self._emit_status(
                state="idle",
                message="Todo sincronizado",
                current_file="",
                error_message="",
                last_sync_ts=time.time(),
            )

    def _sync_new_local_subtree(self, folder_path: Path) -> None:
        """Sube archivos y subcarpetas presentes dentro de una carpeta recién copiada."""
        root = self.config.sync_path
        for cur_root, dirnames, filenames in os.walk(folder_path):
            cur = Path(cur_root)
            rel_dir = cur.relative_to(root).as_posix()

            kept: list[str] = []
            for d in sorted(dirnames):
                d_rel = f"{rel_dir}/{d}"
                if should_ignore_rel_path(d_rel, self.config.ignore_patterns):
                    continue
                kept.append(d)
                if not self.state.get_by_path(d_rel):
                    self._ensure_remote_parent_id(d_rel + "/placeholder")
            dirnames[:] = kept

            for f in sorted(filenames):
                f_rel = f"{rel_dir}/{f}"
                if should_ignore_rel_path(f_rel, self.config.ignore_patterns):
                    continue
                if not self.state.get_by_path(f_rel):
                    self._upload_new_local_file(f_rel)
