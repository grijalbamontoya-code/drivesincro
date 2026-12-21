"""Monitor en tiempo real del sistema de archivos (inotify via watchdog) con debounce."""

from __future__ import annotations

import fnmatch
import logging
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Iterable, Optional

from watchdog.events import FileSystemEvent, FileSystemEventHandler
from watchdog.observers import Observer

from .constants import DEBOUNCE_SECONDS

logger = logging.getLogger(__name__)


@dataclass
class LocalEvent:
    """Evento normalizado proveniente del disco local."""

    kind: str  # "upsert", "delete", "move"
    rel_path: str
    is_dir: bool = False
    src_rel_path: str = ""
    timestamp: float = 0.0


def should_ignore_rel_path(rel_path: str, ignore_patterns: Iterable[str]) -> bool:
    """Determina si una ruta relativa coincide con los patrones ignorados."""
    if not rel_path or rel_path == ".":
        return True
    parts = Path(rel_path).parts
    for part in parts:
        if not part:
            continue
        for pattern in ignore_patterns:
            if fnmatch.fnmatch(part, pattern):
                return True
    return False


class LocalWatcher:
    """Observa cambios locales de forma recursiva con supresión de eco y debounce."""

    def __init__(
        self,
        sync_root: Path,
        ignore_patterns: list[str],
        on_event: Callable[[LocalEvent], None],
        debounce_seconds: float = DEBOUNCE_SECONDS,
    ) -> None:
        self.sync_root = sync_root.resolve()
        self.ignore_patterns = list(ignore_patterns)
        self.on_event = on_event
        self.debounce_seconds = debounce_seconds

        self._observer: Optional[Observer] = None
        self._lock = threading.RLock()
        self._suppressed: dict[str, float] = {}
        self._pending: dict[str, LocalEvent] = {}
        self._timers: dict[str, threading.Timer] = {}
        self._running = False

    def update_ignore_patterns(self, patterns: list[str]) -> None:
        with self._lock:
            self.ignore_patterns = list(patterns)

    def suppress(self, rel_path: str, ttl: float = 4.0) -> None:
        """Suprime temporalmente eventos locales causados por el propio motor de sincronización."""
        norm = rel_path.strip("/")
        if not norm:
            return
        with self._lock:
            self._suppressed[norm] = time.monotonic() + ttl

    def _is_suppressed(self, rel_path: str) -> bool:
        now = time.monotonic()
        with self._lock:
            # Limpieza perezosa de entradas expiradas
            expired = [k for k, exp in self._suppressed.items() if exp < now]
            for k in expired:
                del self._suppressed[k]
            if rel_path in self._suppressed:
                return True
            # También verificamos si un ancestro directo está suprimido por un movimiento de carpeta
            parts = rel_path.split("/")
            for i in range(1, len(parts)):
                ancestor = "/".join(parts[:i])
                if ancestor in self._suppressed:
                    return True
            return False

    def _to_rel_path(self, abs_path: str) -> Optional[str]:
        try:
            rel = Path(abs_path).resolve().relative_to(self.sync_root)
            s = rel.as_posix()
            return None if s in ("", ".") else s
        except ValueError:
            return None

    def _to_rel_path_raw(self, abs_path: str) -> Optional[str]:
        """Versión sin resolve() para archivos ya borrados o movidos."""
        try:
            p = Path(abs_path)
            rel = p.relative_to(self.sync_root)
            s = rel.as_posix()
            return None if s in ("", ".") else s
        except ValueError:
            return self._to_rel_path(abs_path)

    def _schedule(self, event: LocalEvent) -> None:
        with self._lock:
            if not self._running:
                return
            key = event.rel_path

            # Si llega un 'move' inmediato, cancelamos temporizador previo en origen y destino
            if event.kind == "move":
                for k in (event.src_rel_path, event.rel_path):
                    timer = self._timers.pop(k, None)
                    if timer:
                        timer.cancel()
                    self._pending.pop(k, None)
                self._pending[key] = event
            else:
                prev_timer = self._timers.pop(key, None)
                if prev_timer:
                    prev_timer.cancel()
                self._pending[key] = event

            timer = threading.Timer(self.debounce_seconds, self._flush_key, args=(key,))
            timer.daemon = True
            self._timers[key] = timer
            timer.start()

    def _flush_key(self, key: str) -> None:
        with self._lock:
            self._timers.pop(key, None)
            event = self._pending.pop(key, None)
        if event is None:
            return
        try:
            self.on_event(event)
        except Exception as exc:
            logger.exception("Error procesando evento local %s: %s", event, exc)

    def start(self) -> None:
        with self._lock:
            if self._running:
                return
            self.sync_root.mkdir(parents=True, exist_ok=True)
            self._running = True
            handler = _WatchdogBridge(self)
            observer = Observer()
            observer.schedule(handler, str(self.sync_root), recursive=True)
            observer.daemon = True
            observer.start()
            self._observer = observer
            logger.info("Monitor local (inotify) iniciado en %s", self.sync_root)

    def stop(self) -> None:
        with self._lock:
            self._running = False
            for timer in self._timers.values():
                timer.cancel()
            self._timers.clear()
            self._pending.clear()
            observer = self._observer
            self._observer = None
        if observer:
            observer.stop()
            observer.join(timeout=5)
            logger.info("Monitor local detenido.")

    def _handle_fs_event(self, event: FileSystemEvent) -> None:
        event_type = event.event_type
        is_dir = bool(event.is_directory)

        if event_type == "moved":
            src_rel = self._to_rel_path_raw(getattr(event, "src_path", ""))
            dest_rel = self._to_rel_path_raw(getattr(event, "dest_path", ""))
            src_ignored = (src_rel is None) or should_ignore_rel_path(src_rel, self.ignore_patterns)
            dest_ignored = (dest_rel is None) or should_ignore_rel_path(dest_rel, self.ignore_patterns)

            if src_ignored and dest_ignored:
                return
            if src_ignored and not dest_ignored and dest_rel:
                # Guardado atómico típico de editores (archivo temporal -> archivo final)
                if not self._is_suppressed(dest_rel):
                    self._schedule(
                        LocalEvent(kind="upsert", rel_path=dest_rel, is_dir=is_dir, timestamp=time.time())
                    )
                return
            if not src_ignored and dest_ignored and src_rel:
                if not self._is_suppressed(src_rel):
                    self._schedule(
                        LocalEvent(kind="delete", rel_path=src_rel, is_dir=is_dir, timestamp=time.time())
                    )
                return
            if src_rel and dest_rel:
                if self._is_suppressed(src_rel) or self._is_suppressed(dest_rel):
                    return
                self._schedule(
                    LocalEvent(
                        kind="move",
                        rel_path=dest_rel,
                        src_rel_path=src_rel,
                        is_dir=is_dir,
                        timestamp=time.time(),
                    )
                )
            return

        rel = self._to_rel_path_raw(event.src_path)
        if not rel or should_ignore_rel_path(rel, self.ignore_patterns):
            return
        if self._is_suppressed(rel):
            return

        if event_type in ("created", "modified"):
            # Ignoramos 'modified' en directorios porque solo indica cambio de mtime de carpeta
            if is_dir and event_type == "modified":
                return
            self._schedule(
                LocalEvent(kind="upsert", rel_path=rel, is_dir=is_dir, timestamp=time.time())
            )
        elif event_type == "deleted":
            self._schedule(
                LocalEvent(kind="delete", rel_path=rel, is_dir=is_dir, timestamp=time.time())
            )


class _WatchdogBridge(FileSystemEventHandler):
    def __init__(self, parent: LocalWatcher) -> None:
        super().__init__()
        self._parent = parent

    def on_any_event(self, event: FileSystemEvent) -> None:
        if event.event_type in ("created", "modified", "deleted", "moved"):
            self._parent._handle_fs_event(event)
