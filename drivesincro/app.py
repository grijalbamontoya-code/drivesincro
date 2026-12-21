"""Coordinador principal de la aplicación GTK3, bandeja, IPC y motor de sincronización."""

from __future__ import annotations

import logging
import signal
import subprocess
import webbrowser
from pathlib import Path
from typing import Any, Optional

import gi

gi.require_version("Gtk", "3.0")
from gi.repository import GLib, Gtk

from .auth import OAuthManager
from .config import AppConfig
from .drive_api import DriveAPIClient
from .ipc import IPCServer, SingleInstanceLock, send_ipc_command
from .state import ActivityEntry, StateDB
from .sync_engine import SyncEngine, SyncStatusSnapshot
from .ui.main_window import MainWindow
from .ui.notifications import send_notification
from .ui.tray import TrayController
from .ui.wizard import SetupWizard

logger = logging.getLogger(__name__)


def _find_icon_theme_dir() -> Optional[Path]:
    """Localiza iconos SVG locales (útil en desarrollo y en instalación /usr/share/icons)."""
    candidates = [
        Path("/usr/share/icons/hicolor/scalable/apps"),
        Path(__file__).resolve().parent.parent / "assets" / "icons",
    ]
    for path in candidates:
        if path.is_dir():
            return path
    return None


class DriveSincroApp:
    """Aplicación principal de escritorio de DriveSincro."""

    def __init__(self, start_minimized: bool = False, force_wizard: bool = False) -> None:
        self.start_minimized = start_minimized
        self.force_wizard = force_wizard

        self.config = AppConfig.load()
        self.auth = OAuthManager()
        self.state = StateDB()
        self.api = DriveAPIClient(self.auth)
        self.engine: Optional[SyncEngine] = None
        self.tray: Optional[TrayController] = None
        self.window: Optional[MainWindow] = None
        self.wizard: Optional[SetupWizard] = None
        self.ipc = IPCServer(self._handle_ipc)
        self._lock = SingleInstanceLock()

    def run(self) -> int:
        if not self._lock.acquire():
            # Ya existe una instancia corriendo: le pedimos mostrar la ventana
            if not self.start_minimized:
                send_ipc_command("show")
            logger.info("DriveSincro ya está en ejecución.")
            return 0

        icon_dir = _find_icon_theme_dir()
        if icon_dir:
            Gtk.IconTheme.get_default().append_search_path(str(icon_dir))

        self.tray = TrayController(
            on_open_folder=self.open_local_folder,
            on_open_web=lambda: webbrowser.open("https://drive.google.com"),
            on_sync_now=self.sync_now,
            on_toggle_pause=self.toggle_pause,
            on_show_window=self.show_window,
            on_quit=self.quit,
            icon_theme_dir=icon_dir,
        )

        self.ipc.start()
        GLib.unix_signal_add(GLib.PRIORITY_DEFAULT, signal.SIGINT, self._on_unix_signal)
        GLib.unix_signal_add(GLib.PRIORITY_DEFAULT, signal.SIGTERM, self._on_unix_signal)

        needs_wizard = (
            self.force_wizard
            or not self.config.setup_completed
            or not self.auth.has_credentials()
            or not self.auth.is_authenticated()
        )
        if needs_wizard:
            self._open_wizard()
        else:
            self._start_sync_session(show_window=not self.start_minimized)

        try:
            Gtk.main()
        finally:
            self._shutdown()
        return 0

    def _on_unix_signal(self) -> bool:
        self.quit()
        return False

    def _open_wizard(self) -> None:
        if self.tray:
            self.tray.update_status(
                SyncStatusSnapshot(state="unconfigured", message="Configuración pendiente")
            )
        self.wizard = SetupWizard(
            config=self.config,
            auth=self.auth,
            on_completed=self._on_wizard_completed,
        )
        self.wizard.show_all()

    def _on_wizard_completed(self, updated_config: AppConfig) -> None:
        self.config = updated_config
        self.wizard = None
        self._start_sync_session(show_window=True)
        send_notification(
            "DriveSincro conectado",
            f"Sincronizando Google Drive en {self.config.sync_path}",
        )

    def _start_sync_session(self, show_window: bool = False) -> None:
        if self.engine:
            self.engine.stop()

        self.engine = SyncEngine(
            config=self.config,
            api=self.api,
            state=self.state,
            on_status=lambda snap: GLib.idle_add(self._on_status_update, snap),
            on_activity=lambda entry: GLib.idle_add(self._on_activity_update, entry),
            on_notify=lambda title, body, urg: GLib.idle_add(
                self._dispatch_notification, title, body, urg
            ),
        )

        if self.window is None:
            self.window = MainWindow(
                config=self.config,
                state=self.state,
                on_open_folder=self.open_local_folder,
                on_sync_now=self.sync_now,
                on_rescan_all=self.rescan_all,
                on_toggle_pause=self.toggle_pause,
                on_save_config=self._on_config_saved,
                on_sign_out=self.sign_out,
            )

        self.engine.start()
        if show_window:
            self.show_window()

    def _on_status_update(self, snap: SyncStatusSnapshot) -> bool:
        if self.tray:
            self.tray.update_status(snap)
        if self.window:
            self.window.update_status(snap)
        return False

    def _on_activity_update(self, entry: ActivityEntry) -> bool:
        if self.window:
            self.window.append_activity(entry)
        return False

    def _dispatch_notification(self, title: str, body: str, urgency: str) -> bool:
        send_notification(title, body, urgency)
        return False

    def _on_config_saved(self, config: AppConfig) -> None:
        self.config = config
        if self.engine:
            self.engine.reload_config(config)

    # --- Acciones ---

    def open_local_folder(self) -> None:
        path = self.config.sync_path
        path.mkdir(parents=True, exist_ok=True)
        subprocess.Popen(["xdg-open", str(path)])

    def sync_now(self) -> None:
        if self.engine:
            if self.engine.is_paused():
                self.engine.resume()
            else:
                self.engine.trigger_poll_now()

    def rescan_all(self) -> None:
        if self.engine:
            self.engine.trigger_full_sync()

    def toggle_pause(self) -> None:
        if not self.engine:
            return
        if self.engine.is_paused():
            self.engine.resume()
        else:
            self.engine.pause()

    def show_window(self) -> None:
        if self.wizard is not None:
            self.wizard.present()
            return
        if self.window is not None:
            self.window.show_all()
            self.window.present()
        else:
            self._open_wizard()

    def sign_out(self) -> None:
        if self.engine:
            self.engine.stop()
            self.engine = None
        self.auth.sign_out()
        self.state.clear_all_files()
        self.config.account_email = ""
        self.config.account_name = ""
        self.config.setup_completed = False
        self.config.save()
        if self.window:
            self.window.destroy()
            self.window = None
        self._open_wizard()

    def quit(self) -> None:
        Gtk.main_quit()

    def _shutdown(self) -> None:
        self.ipc.stop()
        if self.engine:
            self.engine.stop()
            self.engine = None
        self.state.close()
        self._lock.release()

    # --- Comandos IPC (desde CLI) ---

    def _handle_ipc(self, command: str, _args: dict[str, Any]) -> dict[str, Any]:
        if command == "status":
            if self.engine:
                return {"ok": True, "status": self.engine.get_status().__dict__}
            return {"ok": True, "status": {"state": "unconfigured", "message": "Sin configurar"}}
        if command == "show":
            GLib.idle_add(self.show_window)
            return {"ok": True}
        if command == "sync":
            GLib.idle_add(self.sync_now)
            return {"ok": True}
        if command == "rescan":
            GLib.idle_add(self.rescan_all)
            return {"ok": True}
        if command == "pause":
            if self.engine:
                GLib.idle_add(self.engine.pause)
            return {"ok": True}
        if command == "resume":
            if self.engine:
                GLib.idle_add(self.engine.resume)
            return {"ok": True}
        if command == "quit":
            GLib.idle_add(self.quit)
            return {"ok": True}
        return {"ok": False, "error": f"Comando desconocido: {command}"}
