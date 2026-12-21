"""Pruebas smoke de widgets GTK3 (SetupWizard, MainWindow, TrayController) bajo Xvfb."""

from __future__ import annotations

import os
from pathlib import Path

import pytest

pytestmark = pytest.mark.skipif(
    not os.environ.get("DISPLAY"),
    reason="Requiere DISPLAY (ejecutar con xvfb-run pytest)",
)


def test_gtk_wizard_and_main_window_instantiate(tmp_path: Path) -> None:
    import gi

    gi.require_version("Gtk", "3.0")
    from gi.repository import Gtk

    from drivesincro.auth import OAuthManager
    from drivesincro.config import AppConfig
    from drivesincro.state import StateDB
    from drivesincro.sync_engine import SyncStatusSnapshot
    from drivesincro.ui.main_window import MainWindow
    from drivesincro.ui.tray import TrayController
    from drivesincro.ui.wizard import SetupWizard

    cfg = AppConfig(sync_dir=str(tmp_path / "GoogleDrive"))
    auth = OAuthManager(
        credentials_path=tmp_path / "missing_creds.json",
        token_path=tmp_path / "missing_token.json",
    )
    db = StateDB(tmp_path / "state.db")
    try:
        wizard = SetupWizard(cfg, auth, on_completed=lambda _c: None)
        wizard.show_all()
        while Gtk.events_pending():
            Gtk.main_iteration()
        wizard.destroy()

        win = MainWindow(
            cfg,
            db,
            on_open_folder=lambda: None,
            on_sync_now=lambda: None,
            on_rescan_all=lambda: None,
            on_toggle_pause=lambda: None,
            on_save_config=lambda _c: None,
            on_sign_out=lambda: None,
        )
        win.update_status(
            SyncStatusSnapshot(
                state="idle",
                message="Todo sincronizado",
                files_count=12,
                folders_count=3,
                storage_used=2 * 1024**3,
                storage_limit=15 * 1024**3,
                account_email="prueba@gmail.com",
            )
        )
        win.show_all()
        while Gtk.events_pending():
            Gtk.main_iteration()
        win.destroy()

        tray = TrayController(
            on_open_folder=lambda: None,
            on_open_web=lambda: None,
            on_sync_now=lambda: None,
            on_toggle_pause=lambda: None,
            on_show_window=lambda: None,
            on_quit=lambda: None,
        )
        tray.update_status(SyncStatusSnapshot(state="syncing", message="Sincronizando..."))
    finally:
        db.close()
