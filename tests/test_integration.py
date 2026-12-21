"""Pruebas adicionales: eliminaciones offline, motor en tiempo real con inotify e IPC."""

from __future__ import annotations

import time
from pathlib import Path

from drivesincro.config import AppConfig
from drivesincro.ipc import IPCServer, SingleInstanceLock, send_ipc_command
from drivesincro.state import StateDB
from drivesincro.sync_engine import SyncEngine
from tests.test_sync_engine import FakeDriveAPI


def test_offline_deletions_and_modified_preservation(tmp_path: Path) -> None:
    api = FakeDriveAPI()
    f_del_local = api.seed_file("borrar_local.txt", b"aaa")
    f_del_remote = api.seed_file("borrar_remoto.txt", b"bbb")
    f_edit_local_del_remote = api.seed_file("editado_local.txt", b"ccc")

    sync_dir = tmp_path / "GoogleDrive"
    sync_dir.mkdir()
    cfg = AppConfig(sync_dir=str(sync_dir), notifications=False)
    db = StateDB(tmp_path / "state.db")
    engine = SyncEngine(config=cfg, api=api, state=db)  # type: ignore[arg-type]
    try:
        engine.full_reconcile()

        # Simulamos cambios ocurridos mientras la app estaba apagada:
        # 1) Borrado en local -> debe ir a papelera de Drive
        (sync_dir / "borrar_local.txt").unlink()
        # 2) Borrado en la nube -> debe desaparecer del disco local (va a Papelera)
        api.remote_trash(f_del_remote.id)
        # 3) Borrado en la nube PERO editado localmente -> debe preservar edición local subiéndolo
        api.remote_trash(f_edit_local_del_remote.id)
        (sync_dir / "editado_local.txt").write_bytes(b"ccc-editado-offline")

        engine.full_reconcile()

        assert api.files[f_del_local.id].trashed is True
        assert not (sync_dir / "borrar_remoto.txt").exists()
        assert (sync_dir / "editado_local.txt").read_bytes() == b"ccc-editado-offline"
        active_remote_names = {f.name for f in api.files.values() if not f.trashed}
        assert "editado_local.txt" in active_remote_names
    finally:
        db.close()


def test_live_engine_realtime_inotify_uploads_automatically(tmp_path: Path) -> None:
    api = FakeDriveAPI()
    sync_dir = tmp_path / "GoogleDrive"
    sync_dir.mkdir()
    cfg = AppConfig(sync_dir=str(sync_dir), poll_interval=60, notifications=False)
    db = StateDB(tmp_path / "state.db")
    engine = SyncEngine(config=cfg, api=api, state=db, debounce_seconds=0.2)  # type: ignore[arg-type]
    engine.start()
    try:
        # Esperamos reconciliación inicial
        time.sleep(0.4)
        live_file = sync_dir / "en_vivo.txt"
        live_file.write_text("subida automatica en tiempo real", encoding="utf-8")

        deadline = time.time() + 4.0
        found = False
        while time.time() < deadline:
            if any(f.name == "en_vivo.txt" and not f.trashed for f in api.files.values()):
                found = True
                break
            time.sleep(0.1)

        assert found, "El archivo creado localmente no se subió automáticamente vía inotify"
    finally:
        engine.stop()
        db.close()


def test_ipc_and_single_instance_lock(tmp_path: Path) -> None:
    lock1 = SingleInstanceLock(tmp_path / "app.lock")
    lock2 = SingleInstanceLock(tmp_path / "app.lock")
    assert lock1.acquire() is True
    assert lock2.acquire() is False
    lock1.release()
    assert lock2.acquire() is True
    lock2.release()

    sock_path = tmp_path / "ctl.sock"
    server = IPCServer(lambda cmd, _args: {"ok": True, "echo": cmd}, socket_path=sock_path)
    server.start()
    try:
        reply = send_ipc_command("status", socket_path=sock_path)
        assert reply == {"ok": True, "echo": "status"}
    finally:
        server.stop()
