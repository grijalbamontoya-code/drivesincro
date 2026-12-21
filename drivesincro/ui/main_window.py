"""Ventana principal de estado, actividad en tiempo real y configuración de DriveSincro."""

from __future__ import annotations

import datetime as dt
import logging
import subprocess
import webbrowser
from typing import Callable

import gi

gi.require_version("Gtk", "3.0")
from gi.repository import GLib, Gtk

from ..config import AppConfig, configure_autostart, ensure_nemo_bookmark
from ..constants import (
    CONFLICT_KEEP_BOTH,
    CONFLICT_PREFER_LOCAL,
    CONFLICT_PREFER_REMOTE,
    DOCS_MODE_EXPORT,
    DOCS_MODE_SHORTCUT,
    DOCS_MODE_SKIP,
    LOG_DIR,
    LOG_FILE,
)
from ..state import ActivityEntry, StateDB
from ..sync_engine import SyncStatusSnapshot

logger = logging.getLogger(__name__)

ACTION_LABELS = {
    "download": "↓ Descarga",
    "upload": "↑ Subida",
    "delete_local": "🗑 Papelera local",
    "delete_remote": "🗑 Papelera Drive",
    "rename": "⇄ Movido/Renombrado",
    "conflict": "⚠ Conflicto",
    "error": "✖ Error",
    "info": "ℹ Info",
}


def _fmt_bytes(num: int) -> str:
    if num <= 0:
        return "0 B"
    val = float(num)
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if val < 1024.0 or unit == "TB":
            return f"{val:.1f} {unit}"
        val /= 1024.0
    return f"{val:.1f} TB"


class MainWindow(Gtk.Window):
    """Panel de control nativo GTK3 con pestañas de Estado, Cuenta, Opciones y Registros."""

    def __init__(
        self,
        config: AppConfig,
        state: StateDB,
        *,
        on_open_folder: Callable[[], None],
        on_sync_now: Callable[[], None],
        on_rescan_all: Callable[[], None],
        on_toggle_pause: Callable[[], None],
        on_save_config: Callable[[AppConfig], None],
        on_sign_out: Callable[[], None],
    ) -> None:
        super().__init__(title="DriveSincro — Google Drive para Linux Mint")
        self.config = config
        self.state = state
        self._on_open_folder = on_open_folder
        self._on_sync_now = on_sync_now
        self._on_rescan_all = on_rescan_all
        self._on_toggle_pause = on_toggle_pause
        self._on_save_config = on_save_config
        self._on_sign_out = on_sign_out

        self.set_default_size(780, 560)
        self.set_position(Gtk.WindowPosition.CENTER)
        self.set_icon_name("drivesincro")
        # Cerrar la ventana la oculta a la bandeja sin detener la sincronización
        self.connect("delete-event", self._on_delete_event)

        self._build_ui()
        self.reload_activity()
        self.reload_logs()

    def _on_delete_event(self, _widget: Gtk.Widget, _event: object) -> bool:
        self.hide()
        return True

    def _build_ui(self) -> None:
        header = Gtk.HeaderBar()
        header.set_show_close_button(True)
        header.set_title("DriveSincro")
        self.set_titlebar(header)

        self._stack = Gtk.Stack()
        self._stack.set_transition_type(Gtk.StackTransitionType.CROSSFADE)

        switcher = Gtk.StackSwitcher()
        switcher.set_stack(self._stack)
        header.set_custom_title(switcher)

        self._stack.add_titled(self._build_status_tab(), "status", "Estado y Actividad")
        self._stack.add_titled(self._build_account_tab(), "account", "Cuenta")
        self._stack.add_titled(self._build_settings_tab(), "settings", "Opciones")
        self._stack.add_titled(self._build_logs_tab(), "logs", "Registros")

        self.add(self._stack)

    # --- Pestaña 1: Estado y actividad ---

    def _build_status_tab(self) -> Gtk.Widget:
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12)
        box.set_margin_top(16)
        box.set_margin_bottom(16)
        box.set_margin_start(18)
        box.set_margin_end(18)

        # Tarjeta de estado
        card = Gtk.Frame()
        card_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        card_box.set_margin_top(12)
        card_box.set_margin_bottom(12)
        card_box.set_margin_start(14)
        card_box.set_margin_end(14)

        top_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=12)
        self._status_icon = Gtk.Image.new_from_icon_name("drivesincro-synced", Gtk.IconSize.DIALOG)
        self._status_icon.set_pixel_size(42)
        top_row.pack_start(self._status_icon, False, False, 0)

        text_col = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=3)
        self._lbl_state = Gtk.Label(xalign=0.0)
        self._lbl_state.set_markup("<span size='large' weight='bold'>Listo</span>")
        text_col.pack_start(self._lbl_state, False, False, 0)

        self._lbl_detail = Gtk.Label(label="Sincronización bidireccional activa", xalign=0.0)
        self._lbl_detail.set_ellipsize(3)
        text_col.pack_start(self._lbl_detail, False, False, 0)

        self._lbl_counts = Gtk.Label(label="0 archivos · 0 carpetas", xalign=0.0)
        text_col.pack_start(self._lbl_counts, False, False, 0)
        top_row.pack_start(text_col, True, True, 0)
        card_box.pack_start(top_row, False, False, 0)

        # Barra de almacenamiento
        self._quota_bar = Gtk.ProgressBar()
        self._quota_bar.set_show_text(True)
        self._quota_bar.set_text("Almacenamiento de Google Drive")
        card_box.pack_start(self._quota_bar, False, False, 0)

        # Botones rápidos
        btn_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        btn_open = Gtk.Button(label="Abrir carpeta local")
        btn_open.connect("clicked", lambda _w: self._on_open_folder())
        btn_row.pack_start(btn_open, False, False, 0)

        btn_sync = Gtk.Button(label="Sincronizar ahora")
        btn_sync.get_style_context().add_class("suggested-action")
        btn_sync.connect("clicked", lambda _w: self._on_sync_now())
        btn_row.pack_start(btn_sync, False, False, 0)

        self._btn_pause = Gtk.Button(label="Pausar")
        self._btn_pause.connect("clicked", lambda _w: self._on_toggle_pause())
        btn_row.pack_start(self._btn_pause, False, False, 0)

        btn_web = Gtk.Button(label="Google Drive Web")
        btn_web.connect("clicked", lambda _w: webbrowser.open("https://drive.google.com"))
        btn_row.pack_end(btn_web, False, False, 0)

        card_box.pack_start(btn_row, False, False, 0)
        card.add(card_box)
        box.pack_start(card, False, False, 0)

        # Tabla de actividad reciente
        lbl_act = Gtk.Label(xalign=0.0)
        lbl_act.set_markup("<b>Actividad reciente</b>")
        box.pack_start(lbl_act, False, False, 0)

        self._activity_store = Gtk.ListStore(str, str, str, str)
        tree = Gtk.TreeView(model=self._activity_store)
        for idx, (col_title, width) in enumerate(
            [("Hora", 90), ("Acción", 145), ("Archivo / Carpeta", 240), ("Detalle", 240)]
        ):
            renderer = Gtk.CellRendererText()
            col = Gtk.TreeViewColumn(col_title, renderer, text=idx)
            col.set_resizable(True)
            col.set_min_width(width)
            tree.append_column(col)

        scroll = Gtk.ScrolledWindow()
        scroll.set_policy(Gtk.PolicyType.AUTOMATIC, Gtk.PolicyType.AUTOMATIC)
        scroll.set_shadow_type(Gtk.ShadowType.IN)
        scroll.add(tree)
        box.pack_start(scroll, True, True, 0)

        return box

    # --- Pestaña 2: Cuenta y carpeta ---

    def _build_account_tab(self) -> Gtk.Widget:
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=14)
        box.set_margin_top(20)
        box.set_margin_bottom(20)
        box.set_margin_start(22)
        box.set_margin_end(22)

        frame_acc = Gtk.Frame(label="Cuenta vinculada de Google")
        grid = Gtk.Grid(column_spacing=12, row_spacing=10)
        grid.set_margin_top(12)
        grid.set_margin_bottom(12)
        grid.set_margin_start(14)
        grid.set_margin_end(14)

        grid.attach(Gtk.Label(label="Usuario:", xalign=1.0), 0, 0, 1, 1)
        self._lbl_account_name = Gtk.Label(label=self.config.account_name or "—", xalign=0.0)
        grid.attach(self._lbl_account_name, 1, 0, 1, 1)

        grid.attach(Gtk.Label(label="Correo:", xalign=1.0), 0, 1, 1, 1)
        self._lbl_account_email = Gtk.Label(label=self.config.account_email or "Sin conectar", xalign=0.0)
        grid.attach(self._lbl_account_email, 1, 1, 1, 1)

        grid.attach(Gtk.Label(label="Carpeta local:", xalign=1.0), 0, 2, 1, 1)
        self._lbl_sync_folder = Gtk.Label(label=str(self.config.sync_path), xalign=0.0)
        self._lbl_sync_folder.set_selectable(True)
        grid.attach(self._lbl_sync_folder, 1, 2, 1, 1)

        frame_acc.add(grid)
        box.pack_start(frame_acc, False, False, 0)

        actions_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
        btn_rescan = Gtk.Button(label="Reescanear carpeta completa")
        btn_rescan.connect("clicked", lambda _w: self._on_rescan_all())
        actions_box.pack_start(btn_rescan, False, False, 0)

        btn_signout = Gtk.Button(label="Cerrar sesión y desvincular cuenta")
        btn_signout.get_style_context().add_class("destructive-action")
        btn_signout.connect("clicked", self._confirm_sign_out)
        actions_box.pack_end(btn_signout, False, False, 0)

        box.pack_start(actions_box, False, False, 0)
        return box

    # --- Pestaña 3: Opciones ---

    def _build_settings_tab(self) -> Gtk.Widget:
        scroll = Gtk.ScrolledWindow()
        scroll.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)

        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12)
        box.set_margin_top(18)
        box.set_margin_bottom(18)
        box.set_margin_start(22)
        box.set_margin_end(22)
        scroll.add(box)

        grid = Gtk.Grid(column_spacing=12, row_spacing=10)

        # Modo Docs
        grid.attach(Gtk.Label(label="Documentos de Google:", xalign=1.0), 0, 0, 1, 1)
        self._combo_docs = Gtk.ComboBoxText()
        self._combo_docs.append(DOCS_MODE_SHORTCUT, "Accesos directos (.gdoc/.gsheet/.gslides) — Recomendado")
        self._combo_docs.append(DOCS_MODE_EXPORT, "Exportar a Office (.docx/.xlsx/.pptx)")
        self._combo_docs.append(DOCS_MODE_SKIP, "Omitir documentos nativos de Google")
        self._combo_docs.set_active_id(self.config.docs_mode)
        grid.attach(self._combo_docs, 1, 0, 1, 1)

        # Intervalo de sondeo nube
        grid.attach(Gtk.Label(label="Comprobar cambios en la nube (seg):", xalign=1.0), 0, 1, 1, 1)
        self._spin_poll = Gtk.SpinButton.new_with_range(5, 3600, 5)
        self._spin_poll.set_value(self.config.poll_interval)
        grid.attach(self._spin_poll, 1, 1, 1, 1)

        # Política de conflictos
        grid.attach(Gtk.Label(label="Si hay conflicto simultáneo:", xalign=1.0), 0, 2, 1, 1)
        self._combo_conflict = Gtk.ComboBoxText()
        self._combo_conflict.append(CONFLICT_KEEP_BOTH, "Guardar copia de conflicto (no perder nada)")
        self._combo_conflict.append(CONFLICT_PREFER_LOCAL, "Priorizar siempre versión local")
        self._combo_conflict.append(CONFLICT_PREFER_REMOTE, "Priorizar siempre versión de la nube")
        self._combo_conflict.set_active_id(self.config.conflict_policy)
        grid.attach(self._combo_conflict, 1, 2, 1, 1)

        # Autostart
        grid.attach(Gtk.Label(label="Iniciar con Linux Mint:", xalign=1.0), 0, 3, 1, 1)
        self._sw_autostart = Gtk.Switch()
        self._sw_autostart.set_halign(Gtk.Align.START)
        self._sw_autostart.set_active(self.config.autostart)
        grid.attach(self._sw_autostart, 1, 3, 1, 1)

        # Notificaciones
        grid.attach(Gtk.Label(label="Notificaciones de escritorio:", xalign=1.0), 0, 4, 1, 1)
        self._sw_notif = Gtk.Switch()
        self._sw_notif.set_halign(Gtk.Align.START)
        self._sw_notif.set_active(self.config.notifications)
        grid.attach(self._sw_notif, 1, 4, 1, 1)

        box.pack_start(grid, False, False, 0)

        # Patrones ignorados
        lbl_ign = Gtk.Label(label="Patrones de archivos ignorados (uno por línea):", xalign=0.0)
        box.pack_start(lbl_ign, False, False, 0)

        self._ignore_buf = Gtk.TextBuffer()
        self._ignore_buf.set_text("\n".join(self.config.ignore_patterns))
        tv = Gtk.TextView(buffer=self._ignore_buf)
        tv.set_monospace(True)
        sc = Gtk.ScrolledWindow()
        sc.set_min_content_height(110)
        sc.set_shadow_type(Gtk.ShadowType.IN)
        sc.add(tv)
        box.pack_start(sc, True, True, 0)

        btn_save = Gtk.Button(label="Guardar opciones")
        btn_save.get_style_context().add_class("suggested-action")
        btn_save.set_halign(Gtk.Align.END)
        btn_save.connect("clicked", self._on_save_clicked)
        box.pack_start(btn_save, False, False, 0)

        return scroll

    # --- Pestaña 4: Registros ---

    def _build_logs_tab(self) -> Gtk.Widget:
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10)
        box.set_margin_top(14)
        box.set_margin_bottom(14)
        box.set_margin_start(16)
        box.set_margin_end(16)

        bar = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        btn_reload = Gtk.Button(label="Actualizar registros")
        btn_reload.connect("clicked", lambda _w: self.reload_logs())
        bar.pack_start(btn_reload, False, False, 0)

        btn_dir = Gtk.Button(label="Abrir carpeta de registros")
        btn_dir.connect("clicked", lambda _w: subprocess.Popen(["xdg-open", str(LOG_DIR)]))
        bar.pack_start(btn_dir, False, False, 0)
        box.pack_start(bar, False, False, 0)

        self._log_buf = Gtk.TextBuffer()
        tv = Gtk.TextView(buffer=self._log_buf)
        tv.set_editable(False)
        tv.set_monospace(True)
        sc = Gtk.ScrolledWindow()
        sc.set_shadow_type(Gtk.ShadowType.IN)
        sc.add(tv)
        box.pack_start(sc, True, True, 0)

        return box

    # --- Actualizaciones desde el motor ---

    def update_status(self, snap: SyncStatusSnapshot) -> None:
        icon_map = {
            "idle": "drivesincro-synced",
            "syncing": "drivesincro-syncing",
            "paused": "drivesincro-paused",
            "error": "drivesincro-error",
            "offline": "drivesincro-offline",
        }
        self._status_icon.set_from_icon_name(icon_map.get(snap.state, "drivesincro"), Gtk.IconSize.DIALOG)
        self._status_icon.set_pixel_size(42)

        color = {
            "idle": "#16a34a",
            "syncing": "#2563eb",
            "paused": "#d97706",
            "error": "#dc2626",
            "offline": "#64748b",
        }.get(snap.state, "#1e293b")
        self._lbl_state.set_markup(
            f"<span size='large' weight='bold' foreground='{color}'>"
            f"{GLib.markup_escape_text(snap.message)}</span>"
        )

        if snap.current_file:
            self._lbl_detail.set_text(f"Procesando: {snap.current_file}")
        elif snap.error_message:
            self._lbl_detail.set_text(snap.error_message)
        elif snap.last_sync_ts > 0:
            ts_str = dt.datetime.fromtimestamp(snap.last_sync_ts).strftime("%H:%M:%S")
            self._lbl_detail.set_text(f"Última comprobación: {ts_str}")
        else:
            self._lbl_detail.set_text("Sincronización bidireccional en tiempo real")

        self._lbl_counts.set_text(f"{snap.files_count} archivos · {snap.folders_count} carpetas sincronizadas")

        if snap.storage_limit > 0:
            frac = min(1.0, snap.storage_used / snap.storage_limit)
            pct = int(round(frac * 100))
            self._quota_bar.set_fraction(frac)
            self._quota_bar.set_text(
                f"Almacenamiento: {_fmt_bytes(snap.storage_used)} de {_fmt_bytes(snap.storage_limit)} ({pct}%)"
            )
        elif snap.storage_used > 0:
            self._quota_bar.set_fraction(0.0)
            self._quota_bar.set_text(f"Espacio usado: {_fmt_bytes(snap.storage_used)}")

        self._btn_pause.set_label("Reanudar" if snap.state == "paused" else "Pausar")

        if snap.account_email:
            self._lbl_account_email.set_text(snap.account_email)
        if self.config.account_name:
            self._lbl_account_name.set_text(self.config.account_name)
        self._lbl_sync_folder.set_text(str(self.config.sync_path))

    def append_activity(self, entry: ActivityEntry) -> None:
        ts_str = dt.datetime.fromtimestamp(entry.timestamp).strftime("%H:%M:%S")
        action_txt = ACTION_LABELS.get(entry.action, entry.action)
        self._activity_store.prepend([ts_str, action_txt, entry.rel_path, entry.detail])
        # Mantener la tabla ágil
        while len(self._activity_store) > 200:
            it = self._activity_store.get_iter_from_string("200")
            self._activity_store.remove(it)

    def reload_activity(self) -> None:
        self._activity_store.clear()
        for entry in self.state.get_recent_activity(limit=150):
            ts_str = dt.datetime.fromtimestamp(entry.timestamp).strftime("%H:%M:%S")
            action_txt = ACTION_LABELS.get(entry.action, entry.action)
            self._activity_store.append([ts_str, action_txt, entry.rel_path, entry.detail])

    def reload_logs(self) -> None:
        if LOG_FILE.exists():
            try:
                lines = LOG_FILE.read_text(encoding="utf-8", errors="replace").splitlines()
                self._log_buf.set_text("\n".join(lines[-250:]))
                return
            except Exception as exc:
                self._log_buf.set_text(f"No se pudo leer el registro: {exc}")
                return
        self._log_buf.set_text("Aún no hay registros generados.")

    def _on_save_clicked(self, _btn: Gtk.Button) -> None:
        self.config.docs_mode = self._combo_docs.get_active_id() or DOCS_MODE_SHORTCUT
        self.config.poll_interval = int(self._spin_poll.get_value())
        self.config.conflict_policy = self._combo_conflict.get_active_id() or CONFLICT_KEEP_BOTH
        self.config.autostart = self._sw_autostart.get_active()
        self.config.notifications = self._sw_notif.get_active()

        start, end = self._ignore_buf.get_bounds()
        raw_lines = self._ignore_buf.get_text(start, end, True).splitlines()
        self.config.ignore_patterns = [ln.strip() for ln in raw_lines if ln.strip()]
        self.config.save()

        configure_autostart(self.config.autostart)
        if self.config.add_nemo_bookmark:
            ensure_nemo_bookmark(self.config.sync_path)
        self._on_save_config(self.config)

        dlg = Gtk.MessageDialog(
            transient_for=self,
            flags=0,
            message_type=Gtk.MessageType.INFO,
            buttons=Gtk.ButtonsType.OK,
            text="Opciones guardadas",
        )
        dlg.format_secondary_text("Los cambios de configuración se aplicaron correctamente.")
        dlg.run()
        dlg.destroy()

    def _confirm_sign_out(self, _btn: Gtk.Button) -> None:
        dlg = Gtk.MessageDialog(
            transient_for=self,
            flags=0,
            message_type=Gtk.MessageType.QUESTION,
            buttons=Gtk.ButtonsType.YES_NO,
            text="¿Cerrar sesión de Google Drive?",
        )
        dlg.format_secondary_text(
            "Se detendrá la sincronización y se desvinculará esta cuenta. "
            "Los archivos que ya descargaste en tu disco NO serán eliminados."
        )
        resp = dlg.run()
        dlg.destroy()
        if resp == Gtk.ResponseType.YES:
            self.hide()
            self._on_sign_out()
