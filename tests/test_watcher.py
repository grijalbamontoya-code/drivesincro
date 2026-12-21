"""Pruebas del monitor inotify (LocalWatcher) y pruebas smoke de la UI GTK3."""

from __future__ import annotations

import threading
import time
from pathlib import Path

from drivesincro.constants import DEFAULT_IGNORE_PATTERNS
from drivesincro.watcher import LocalEvent, LocalWatcher, should_ignore_rel_path


def test_ignore_patterns() -> None:
    assert should_ignore_rel_path(".~lock.archivo.docx#", DEFAULT_IGNORE_PATTERNS) is True
    assert should_ignore_rel_path("carpeta/prueba.tmp", DEFAULT_IGNORE_PATTERNS) is True
    assert should_ignore_rel_path("carpeta/documento.docx", DEFAULT_IGNORE_PATTERNS) is False


def test_watcher_realtime_create_atomic_save_and_suppression(tmp_path: Path) -> None:
    events: list[LocalEvent] = []
    ev_ready = threading.Event()

    def on_ev(ev: LocalEvent) -> None:
        events.append(ev)
        ev_ready.set()

    watcher = LocalWatcher(
        sync_root=tmp_path,
        ignore_patterns=DEFAULT_IGNORE_PATTERNS,
        on_event=on_ev,
        debounce_seconds=0.25,
    )
    watcher.start()
    try:
        # 1. Creación real
        f1 = tmp_path / "nuevo.txt"
        f1.write_text("hola inotify", encoding="utf-8")
        assert ev_ready.wait(timeout=3.0)
        assert any(e.kind == "upsert" and e.rel_path == "nuevo.txt" for e in events)

        # 2. Guardado atómico (temp ignorado -> archivo final)
        events.clear()
        ev_ready.clear()
        tmp_file = tmp_path / "guardar.tmp"
        tmp_file.write_text("contenido atomico", encoding="utf-8")
        final_file = tmp_path / "final.txt"
        tmp_file.rename(final_file)
        assert ev_ready.wait(timeout=3.0)
        assert any(e.kind == "upsert" and e.rel_path == "final.txt" for e in events)

        # 3. Supresión de eco (cuando el motor descarga de Drive no debe re-disparar subida)
        events.clear()
        watcher.suppress("descargado.txt", ttl=2.0)
        (tmp_path / "descargado.txt").write_text("desde la nube", encoding="utf-8")
        time.sleep(0.5)
        assert not any(e.rel_path == "descargado.txt" for e in events)
    finally:
        watcher.stop()
