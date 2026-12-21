"""Icono en la bandeja del sistema (Cinnamon/MATE/Xfce via AyatanaAppIndicator3)."""

from __future__ import annotations

import logging
from pathlib import Path
from typing import Callable, Optional

import gi

gi.require_version("Gtk", "3.0")
from gi.repository import Gtk

from ..sync_engine import SyncStatusSnapshot

logger = logging.getLogger(__name__)

_APP_INDICATOR = None
try:
    gi.require_version("AyatanaAppIndicator3", "0.1")
    from gi.repository import AyatanaAppIndicator3 as _APP_INDICATOR
except Exception:
    try:
        gi.require_version("AppIndicator3", "0.1")
        from gi.repository import AppIndicator3 as _APP_INDICATOR
    except Exception:
        _APP_INDICATOR = None

STATE_ICON_MAP = {
    "idle": "drivesincro-synced",
    "syncing": "drivesincro-syncing",
    "paused": "drivesincro-paused",
    "error": "drivesincro-error",
    "offline": "drivesincro-offline",
    "unconfigured": "drivesincro",
}


class TrayController:
    """Bandeja del sistema nativa con soporte para AyatanaAppIndicator3 y Gtk.StatusIcon."""

    def __init__(
        self,
        *,
        on_open_folder: Callable[[], None],
        on_open_web: Callable[[], None],
        on_sync_now: Callable[[], None],
        on_toggle_pause: Callable[[], None],
        on_show_window: Callable[[], None],
        on_quit: Callable[[], None],
        icon_theme_dir: Optional[Path] = None,
    ) -> None:
        self._on_open_folder = on_open_folder
        self._on_open_web = on_open_web
        self._on_sync_now = on_sync_now
        self._on_toggle_pause = on_toggle_pause
        self._on_show_window = on_show_window
        self._on_quit = on_quit

        self._menu = Gtk.Menu()
        self._status_item = Gtk.MenuItem(label="DriveSincro — Iniciando...")
        self._status_item.set_sensitive(False)
        self._account_item = Gtk.MenuItem(label="Sin cuenta conectada")
        self._account_item.set_sensitive(False)
        self._pause_item = Gtk.MenuItem(label="Pausar sincronización")

        self._build_menu()

        self._indicator = None
        self._status_icon = None

        if _APP_INDICATOR is not None:
            self._indicator = _APP_INDICATOR.Indicator.new(
                "drivesincro",
                "drivesincro",
                _APP_INDICATOR.IndicatorCategory.APPLICATION_STATUS,
            )
            if icon_theme_dir and icon_theme_dir.is_dir():
                self._indicator.set_icon_theme_path(str(icon_theme_dir))
            self._indicator.set_status(_APP_INDICATOR.IndicatorStatus.ACTIVE)
            self._indicator.set_title("DriveSincro")
            self._indicator.set_menu(self._menu)
            logger.debug("Bandeja iniciada con AppIndicator3")
        else:
            # Fallback para entornos sin AppIndicator
            status_icon = Gtk.StatusIcon()
            status_icon.set_from_icon_name("drivesincro")
            status_icon.set_tooltip_text("DriveSincro — Google Drive")
            status_icon.connect("activate", lambda _i: self._on_show_window())
            status_icon.connect("popup-menu", self._on_popup_status_icon)
            status_icon.set_visible(True)
            self._status_icon = status_icon
            logger.debug("Bandeja iniciada con Gtk.StatusIcon")

    def _build_menu(self) -> None:
        self._menu.append(self._status_item)
        self._menu.append(self._account_item)
        self._menu.append(Gtk.SeparatorMenuItem())

        item_folder = Gtk.MenuItem(label="Abrir carpeta Google Drive")
        item_folder.connect("activate", lambda _w: self._on_open_folder())
        self._menu.append(item_folder)

        item_web = Gtk.MenuItem(label="Abrir Google Drive en el navegador")
        item_web.connect("activate", lambda _w: self._on_open_web())
        self._menu.append(item_web)

        self._menu.append(Gtk.SeparatorMenuItem())

        item_sync = Gtk.MenuItem(label="Sincronizar ahora")
        item_sync.connect("activate", lambda _w: self._on_sync_now())
        self._menu.append(item_sync)

        self._pause_item.connect("activate", lambda _w: self._on_toggle_pause())
        self._menu.append(self._pause_item)

        self._menu.append(Gtk.SeparatorMenuItem())

        item_window = Gtk.MenuItem(label="Abrir panel y configuración...")
        item_window.connect("activate", lambda _w: self._on_show_window())
        self._menu.append(item_window)

        item_quit = Gtk.MenuItem(label="Salir de DriveSincro")
        item_quit.connect("activate", lambda _w: self._on_quit())
        self._menu.append(item_quit)

        self._menu.show_all()

    def _on_popup_status_icon(self, icon: Gtk.StatusIcon, button: int, activate_time: int) -> None:
        self._menu.popup(None, None, Gtk.StatusIcon.position_menu, icon, button, activate_time)

    def update_status(self, snap: SyncStatusSnapshot) -> None:
        """Actualiza icono, textos y estado de pausa en el menú de la bandeja."""
        prefix_map = {
            "idle": "✓ ",
            "syncing": "↻ ",
            "paused": "⏸ ",
            "error": "⚠ ",
            "offline": "☁ ",
            "unconfigured": "○ ",
        }
        prefix = prefix_map.get(snap.state, "")
        self._status_item.set_label(f"{prefix}{snap.message}")
        if snap.account_email:
            self._account_item.set_label(f"Cuenta: {snap.account_email}")
            self._account_item.show()
        else:
            self._account_item.set_label("Sin cuenta conectada")

        if snap.state == "paused":
            self._pause_item.set_label("Reanudar sincronización")
        else:
            self._pause_item.set_label("Pausar sincronización")

        icon_name = STATE_ICON_MAP.get(snap.state, "drivesincro")
        if self._indicator is not None:
            try:
                self._indicator.set_icon_full(icon_name, snap.message)
            except Exception:
                self._indicator.set_icon(icon_name)
        elif self._status_icon is not None:
            self._status_icon.set_from_icon_name(icon_name)
            self._status_icon.set_tooltip_text(f"DriveSincro — {snap.message}")
