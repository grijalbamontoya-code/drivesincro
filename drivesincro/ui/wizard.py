"""Asistente GTK3 de configuración inicial e inicio de sesión con Google."""

from __future__ import annotations

import logging
import threading
import webbrowser
from pathlib import Path
from typing import Callable, Optional

import gi

gi.require_version("Gtk", "3.0")
from gi.repository import GLib, Gtk

from ..auth import AuthError, OAuthManager, import_credentials_file, save_user_credentials
from ..config import AppConfig, configure_autostart, ensure_nemo_bookmark
from ..constants import DOCS_MODE_EXPORT, DOCS_MODE_SHORTCUT, DOCS_MODE_SKIP
from ..drive_api import AccountInfo, DriveAPIClient

logger = logging.getLogger(__name__)

GOOGLE_CLOUD_GUIDE = (
    "Pasos rápidos para crear tu archivo credentials.json (gratuito, una sola vez):\n\n"
    "1. Abre Google Cloud Console (botón de abajo) e inicia sesión con tu cuenta de Google.\n"
    "2. Crea un proyecto nuevo (por ejemplo: 'DriveSincro').\n"
    "3. Ve a 'APIs y servicios → Biblioteca', busca 'Google Drive API' y haz clic en Habilitar.\n"
    "4. Ve a 'Google Auth Platform / Pantalla de consentimiento OAuth' → tipo Externo → "
    "en 'Usuarios de prueba' agrega tu correo de Google.\n"
    "5. Ve a 'Credenciales → Crear credenciales → ID de cliente de OAuth' → "
    "Tipo de aplicación: 'App de escritorio'.\n"
    "6. Haz clic en 'Descargar JSON' y selecciónalo aquí abajo (o pega Client ID y Client Secret)."
)


def _format_bytes(num: int) -> str:
    if num <= 0:
        return "0 B"
    units = ["B", "KB", "MB", "GB", "TB"]
    val = float(num)
    for unit in units:
        if val < 1024 or unit == units[-1]:
            return f"{val:.1f} {unit}"
        val /= 1024.0
    return f"{val:.1f} TB"


class SetupWizard(Gtk.Window):
    """Asistente paso a paso para vincular Google Drive y elegir carpeta local."""

    def __init__(
        self,
        config: AppConfig,
        auth: OAuthManager,
        on_completed: Callable[[AppConfig], None],
    ) -> None:
        super().__init__(title="Configuración de DriveSincro")
        self.config = config
        self.auth = auth
        self.on_completed = on_completed

        self._cancel_oauth = threading.Event()
        self._account_info: Optional[AccountInfo] = None
        self._current_step = 0
        self._steps = ["welcome", "credentials", "signin", "folder"]

        self.set_default_size(680, 540)
        self.set_position(Gtk.WindowPosition.CENTER)
        self.set_border_width(0)
        self.set_icon_name("drivesincro")

        self._build_ui()
        self._refresh_step_ui()

    def _build_ui(self) -> None:
        header = Gtk.HeaderBar()
        header.set_show_close_button(True)
        header.set_title("DriveSincro")
        header.set_subtitle("Asistente de conexión con Google Drive")
        self.set_titlebar(header)

        root_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=0)
        self.add(root_box)

        # Barra superior de progreso
        self._step_label = Gtk.Label(xalign=0.0)
        self._step_label.set_margin_top(14)
        self._step_label.set_margin_bottom(6)
        self._step_label.set_margin_start(24)
        self._step_label.set_margin_end(24)
        root_box.pack_start(self._step_label, False, False, 0)

        self._progress = Gtk.ProgressBar()
        self._progress.set_margin_start(24)
        self._progress.set_margin_end(24)
        self._progress.set_margin_bottom(10)
        root_box.pack_start(self._progress, False, False, 0)

        self._stack = Gtk.Stack()
        self._stack.set_transition_type(Gtk.StackTransitionType.SLIDE_LEFT_RIGHT)
        self._stack.set_transition_duration(200)
        self._stack.set_margin_start(24)
        self._stack.set_margin_end(24)
        self._stack.set_margin_top(8)
        self._stack.set_margin_bottom(12)

        self._stack.add_named(self._build_welcome_page(), "welcome")
        self._stack.add_named(self._build_credentials_page(), "credentials")
        self._stack.add_named(self._build_signin_page(), "signin")
        self._stack.add_named(self._build_folder_page(), "folder")
        root_box.pack_start(self._stack, True, True, 0)

        root_box.pack_start(Gtk.Separator(), False, False, 0)

        # Botonera inferior
        nav = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
        nav.set_margin_top(12)
        nav.set_margin_bottom(14)
        nav.set_margin_start(24)
        nav.set_margin_end(24)

        self._btn_back = Gtk.Button(label="Atrás")
        self._btn_back.connect("clicked", self._on_back)
        nav.pack_start(self._btn_back, False, False, 0)

        self._btn_next = Gtk.Button(label="Siguiente")
        self._btn_next.get_style_context().add_class("suggested-action")
        self._btn_next.connect("clicked", self._on_next)
        nav.pack_end(self._btn_next, False, False, 0)

        root_box.pack_start(nav, False, False, 0)

    def _build_welcome_page(self) -> Gtk.Widget:
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=14)
        box.set_valign(Gtk.Align.CENTER)

        icon = Gtk.Image.new_from_icon_name("drivesincro", Gtk.IconSize.DIALOG)
        icon.set_pixel_size(72)
        box.pack_start(icon, False, False, 4)

        title = Gtk.Label()
        title.set_markup("<span size='xx-large' weight='bold'>Bienvenido a DriveSincro</span>")
        box.pack_start(title, False, False, 0)

        desc = Gtk.Label()
        desc.set_line_wrap(True)
        desc.set_max_width_chars(62)
        desc.set_justify(Gtk.Justification.CENTER)
        desc.set_markup(
            "Sincroniza tu cuenta de <b>Google Drive</b> directamente con tu disco duro en "
            "<b>Linux Mint</b>, igual que Google Drive para ordenadores en Windows.\n\n"
            "• Descarga tu unidad completa respetando todas tus carpetas.\n"
            "• Cualquier archivo que crees, edites, muevas o borres en tu carpeta local se refleja al instante en la nube.\n"
            "• Los cambios que hagas desde la web o tu celular bajan automáticamente a tu PC.\n"
            "• Eliminación segura: nada se borra definitivamente sin pasar por la Papelera."
        )
        box.pack_start(desc, False, False, 4)
        return box

    def _build_credentials_page(self) -> Gtk.Widget:
        scroll = Gtk.ScrolledWindow()
        scroll.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)

        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12)
        scroll.add(box)

        title = Gtk.Label(xalign=0.0)
        title.set_markup("<span size='large' weight='bold'>Credenciales OAuth 2.0 de Google</span>")
        box.pack_start(title, False, False, 0)

        self._cred_status_label = Gtk.Label(xalign=0.0)
        self._cred_status_label.set_line_wrap(True)
        box.pack_start(self._cred_status_label, False, False, 0)

        # Opción A: Cargar archivo JSON
        frame_file = Gtk.Frame(label="Opción 1: Importar archivo credentials.json (Recomendado)")
        file_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
        file_box.set_margin_top(10)
        file_box.set_margin_bottom(10)
        file_box.set_margin_start(12)
        file_box.set_margin_end(12)

        btn_pick = Gtk.Button(label="Seleccionar credentials.json...")
        btn_pick.connect("clicked", self._on_pick_credentials_file)
        file_box.pack_start(btn_pick, False, False, 0)

        self._picked_file_label = Gtk.Label(label="Ningún archivo seleccionado", xalign=0.0)
        self._picked_file_label.set_ellipsize(3)
        file_box.pack_start(self._picked_file_label, True, True, 0)
        frame_file.add(file_box)
        box.pack_start(frame_file, False, False, 0)

        # Opción B: Pegar Client ID y Secret
        frame_manual = Gtk.Frame(label="Opción 2: Ingresar Client ID y Client Secret manualmente")
        grid = Gtk.Grid(column_spacing=10, row_spacing=8)
        grid.set_margin_top(10)
        grid.set_margin_bottom(10)
        grid.set_margin_start(12)
        grid.set_margin_end(12)

        grid.attach(Gtk.Label(label="Client ID:", xalign=1.0), 0, 0, 1, 1)
        self._entry_client_id = Gtk.Entry()
        self._entry_client_id.set_placeholder_text("123456789-xxxx.apps.googleusercontent.com")
        self._entry_client_id.set_hexpand(True)
        grid.attach(self._entry_client_id, 1, 0, 1, 1)

        grid.attach(Gtk.Label(label="Client Secret:", xalign=1.0), 0, 1, 1, 1)
        self._entry_client_secret = Gtk.Entry()
        self._entry_client_secret.set_visibility(False)
        self._entry_client_secret.set_placeholder_text("GOCSPX-...")
        self._entry_client_secret.set_hexpand(True)
        grid.attach(self._entry_client_secret, 1, 1, 1, 1)

        btn_save_manual = Gtk.Button(label="Guardar credenciales")
        btn_save_manual.connect("clicked", self._on_save_manual_credentials)
        grid.attach(btn_save_manual, 1, 2, 1, 1)

        frame_manual.add(grid)
        box.pack_start(frame_manual, False, False, 0)

        # Guía rápida
        expander = Gtk.Expander(label="¿Cómo obtener credentials.json en 2 minutos? (Ver pasos)")
        expander.set_expanded(not self.auth.has_credentials())
        guide_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        guide_box.set_margin_top(6)
        guide_box.set_margin_start(8)
        guide_lbl = Gtk.Label(label=GOOGLE_CLOUD_GUIDE, xalign=0.0)
        guide_lbl.set_line_wrap(True)
        guide_lbl.set_selectable(True)
        guide_box.pack_start(guide_lbl, False, False, 0)

        btn_console = Gtk.Button(label="Abrir Google Cloud Console en el navegador")
        btn_console.connect(
            "clicked",
            lambda _w: webbrowser.open("https://console.cloud.google.com/apis/credentials"),
        )
        guide_box.pack_start(btn_console, False, False, 0)
        expander.add(guide_box)
        box.pack_start(expander, False, False, 0)

        return scroll

    def _build_signin_page(self) -> Gtk.Widget:
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=16)
        box.set_valign(Gtk.Align.CENTER)

        title = Gtk.Label()
        title.set_markup("<span size='x-large' weight='bold'>Inicia sesión con tu cuenta de Google</span>")
        box.pack_start(title, False, False, 0)

        desc = Gtk.Label()
        desc.set_line_wrap(True)
        desc.set_justify(Gtk.Justification.CENTER)
        desc.set_text(
            "Al pulsar el botón, se abrirá tu navegador web para autorizar de forma segura "
            "el acceso de DriveSincro a tu Google Drive."
        )
        box.pack_start(desc, False, False, 0)

        btn_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
        btn_box.set_halign(Gtk.Align.CENTER)

        self._btn_google_login = Gtk.Button(label="Iniciar sesión con Google")
        self._btn_google_login.get_style_context().add_class("suggested-action")
        self._btn_google_login.connect("clicked", self._on_start_google_login)
        btn_box.pack_start(self._btn_google_login, False, False, 0)

        self._btn_cancel_login = Gtk.Button(label="Cancelar")
        self._btn_cancel_login.set_no_show_all(True)
        self._btn_cancel_login.connect("clicked", self._on_cancel_google_login)
        btn_box.pack_start(self._btn_cancel_login, False, False, 0)
        box.pack_start(btn_box, False, False, 0)

        self._login_spinner = Gtk.Spinner()
        box.pack_start(self._login_spinner, False, False, 0)

        self._login_status_label = Gtk.Label()
        self._login_status_label.set_line_wrap(True)
        self._login_status_label.set_justify(Gtk.Justification.CENTER)
        box.pack_start(self._login_status_label, False, False, 0)

        return box

    def _build_folder_page(self) -> Gtk.Widget:
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=14)

        title = Gtk.Label(xalign=0.0)
        title.set_markup("<span size='large' weight='bold'>Carpeta local y opciones de sincronización</span>")
        box.pack_start(title, False, False, 0)

        # Selector de carpeta
        folder_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
        folder_row.pack_start(Gtk.Label(label="Carpeta local:", xalign=0.0), False, False, 0)
        self._folder_chooser = Gtk.FileChooserButton(
            title="Seleccionar carpeta de sincronización",
            action=Gtk.FileChooserAction.SELECT_FOLDER,
        )
        default_dir = self.config.sync_path
        default_dir.mkdir(parents=True, exist_ok=True)
        self._folder_chooser.set_filename(str(default_dir))
        folder_row.pack_start(self._folder_chooser, True, True, 0)
        box.pack_start(folder_row, False, False, 0)

        # Modo de Google Docs
        docs_frame = Gtk.Frame(label="Documentos nativos de Google (Docs, Sheets, Slides)")
        docs_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        docs_box.set_margin_top(8)
        docs_box.set_margin_bottom(8)
        docs_box.set_margin_start(12)
        docs_box.set_margin_end(12)

        self._rb_shortcut = Gtk.RadioButton.new_with_label(
            None,
            "Accesos directos (.gdoc, .gsheet, .gslides) — Abre en el navegador igual que Windows (Recomendado)",
        )
        self._rb_export = Gtk.RadioButton.new_with_label_from_widget(
            self._rb_shortcut,
            "Exportar como archivos locales (.docx, .xlsx, .pptx) — Editables en LibreOffice",
        )
        self._rb_skip = Gtk.RadioButton.new_with_label_from_widget(
            self._rb_shortcut,
            "Omitir documentos nativos de Google (solo sincronizar archivos normales)",
        )
        if self.config.docs_mode == DOCS_MODE_EXPORT:
            self._rb_export.set_active(True)
        elif self.config.docs_mode == DOCS_MODE_SKIP:
            self._rb_skip.set_active(True)
        else:
            self._rb_shortcut.set_active(True)

        docs_box.pack_start(self._rb_shortcut, False, False, 0)
        docs_box.pack_start(self._rb_export, False, False, 0)
        docs_box.pack_start(self._rb_skip, False, False, 0)
        docs_frame.add(docs_box)
        box.pack_start(docs_frame, False, False, 0)

        # Checkboxes
        self._chk_autostart = Gtk.CheckButton(
            label="Iniciar DriveSincro automáticamente al encender Linux Mint"
        )
        self._chk_autostart.set_active(self.config.autostart)
        box.pack_start(self._chk_autostart, False, False, 0)

        self._chk_bookmark = Gtk.CheckButton(
            label="Añadir acceso directo 'Google Drive' al panel lateral de Nemo"
        )
        self._chk_bookmark.set_active(self.config.add_nemo_bookmark)
        box.pack_start(self._chk_bookmark, False, False, 0)

        self._chk_notifications = Gtk.CheckButton(
            label="Mostrar notificaciones de escritorio sobre conflictos y errores"
        )
        self._chk_notifications.set_active(self.config.notifications)
        box.pack_start(self._chk_notifications, False, False, 0)

        return box

    # --- Lógica de pasos ---

    def _refresh_step_ui(self) -> None:
        step_name = self._steps[self._current_step]
        self._stack.set_visible_child_name(step_name)
        total = len(self._steps)
        titles = {
            "welcome": "Paso 1 de 4 — Bienvenida",
            "credentials": "Paso 2 de 4 — Credenciales OAuth",
            "signin": "Paso 3 de 4 — Cuenta de Google",
            "folder": "Paso 4 de 4 — Carpeta local y preferencias",
        }
        self._step_label.set_markup(f"<b>{titles[step_name]}</b>")
        self._progress.set_fraction((self._current_step + 1) / total)

        self._btn_back.set_sensitive(self._current_step > 0)

        if step_name == "credentials":
            if self.auth.has_credentials():
                self._cred_status_label.set_markup(
                    "<span foreground='#16a34a' weight='bold'>✓ Credenciales OAuth detectadas y listas.</span> "
                    "Puedes pulsar Siguiente o reemplazarlas abajo."
                )
                self._btn_next.set_sensitive(True)
            else:
                self._cred_status_label.set_markup(
                    "<span foreground='#b45309'>Necesitas cargar un archivo credentials.json o pegar tu "
                    "Client ID y Client Secret para poder conectarte con Google.</span>"
                )
                self._btn_next.set_sensitive(False)
            self._btn_next.set_label("Siguiente")

        elif step_name == "signin":
            if self.auth.is_authenticated() and self._account_info:
                used = _format_bytes(self._account_info.storage_used)
                limit = _format_bytes(self._account_info.storage_limit) if self._account_info.storage_limit else "Ilimitado"
                self._login_status_label.set_markup(
                    f"<span foreground='#16a34a' weight='bold'>✓ Conectado como {GLib.markup_escape_text(self._account_info.email)}</span>\n"
                    f"Espacio usado en Drive: {used} / {limit}"
                )
                self._btn_next.set_sensitive(True)
            elif self.auth.is_authenticated():
                self._login_status_label.set_markup(
                    "<span foreground='#16a34a' weight='bold'>✓ Sesión de Google activa.</span>"
                )
                self._btn_next.set_sensitive(True)
            else:
                self._login_status_label.set_text("")
                self._btn_next.set_sensitive(False)
            self._btn_next.set_label("Siguiente")

        elif step_name == "folder":
            self._btn_next.set_label("Finalizar e iniciar sincronización")
            self._btn_next.set_sensitive(True)

        else:
            self._btn_next.set_label("Siguiente")
            self._btn_next.set_sensitive(True)

    def _on_pick_credentials_file(self, _btn: Gtk.Button) -> None:
        dialog = Gtk.FileChooserDialog(
            title="Seleccionar archivo credentials.json",
            parent=self,
            action=Gtk.FileChooserAction.OPEN,
        )
        dialog.add_buttons(
            Gtk.STOCK_CANCEL, Gtk.ResponseType.CANCEL,
            Gtk.STOCK_OPEN, Gtk.ResponseType.OK,
        )
        flt = Gtk.FileFilter()
        flt.set_name("Archivos JSON (*.json)")
        flt.add_pattern("*.json")
        dialog.add_filter(flt)

        if dialog.run() == Gtk.ResponseType.OK:
            chosen = Path(dialog.get_filename())
            try:
                import_credentials_file(chosen)
                self._picked_file_label.set_text(str(chosen))
                self._refresh_step_ui()
            except AuthError as exc:
                self._show_error("Archivo de credenciales inválido", str(exc))
        dialog.destroy()

    def _on_save_manual_credentials(self, _btn: Gtk.Button) -> None:
        cid = self._entry_client_id.get_text()
        csec = self._entry_client_secret.get_text()
        try:
            save_user_credentials(cid, csec)
            self._refresh_step_ui()
        except AuthError as exc:
            self._show_error("Credenciales incompletas", str(exc))

    def _on_start_google_login(self, _btn: Gtk.Button) -> None:
        self._cancel_oauth.clear()
        self._btn_google_login.set_sensitive(False)
        self._btn_cancel_login.show()
        self._login_spinner.start()
        self._login_status_label.set_text(
            "Abriendo el navegador... Completa el inicio de sesión y autoriza a DriveSincro."
        )

        def worker() -> None:
            try:
                self.auth.sign_in_interactive(timeout=300, cancel_event=self._cancel_oauth)
                api = DriveAPIClient(self.auth)
                info = api.get_about()
                GLib.idle_add(self._on_login_success, info)
            except Exception as exc:
                GLib.idle_add(self._on_login_error, str(exc))

        threading.Thread(target=worker, daemon=True).start()

    def _on_cancel_google_login(self, _btn: Gtk.Button) -> None:
        self._cancel_oauth.set()

    def _on_login_success(self, info: AccountInfo) -> bool:
        self._account_info = info
        self._login_spinner.stop()
        self._btn_google_login.set_sensitive(True)
        self._btn_cancel_login.hide()
        self.config.account_email = info.email
        self.config.account_name = info.display_name
        self._refresh_step_ui()
        return False

    def _on_login_error(self, message: str) -> bool:
        self._login_spinner.stop()
        self._btn_google_login.set_sensitive(True)
        self._btn_cancel_login.hide()
        self._login_status_label.set_markup(
            f"<span foreground='#dc2626'>Error: {GLib.markup_escape_text(message)}</span>"
        )
        return False

    def _on_back(self, _btn: Gtk.Button) -> None:
        if self._current_step > 0:
            self._current_step -= 1
            self._refresh_step_ui()

    def _on_next(self, _btn: Gtk.Button) -> None:
        if self._current_step < len(self._steps) - 1:
            self._current_step += 1
            self._refresh_step_ui()
            return

        # Paso final: guardar configuración y arrancar sincronización
        chosen_dir = self._folder_chooser.get_filename() or str(self.config.sync_path)
        self.config.sync_dir = chosen_dir
        if self._rb_export.get_active():
            self.config.docs_mode = DOCS_MODE_EXPORT
        elif self._rb_skip.get_active():
            self.config.docs_mode = DOCS_MODE_SKIP
        else:
            self.config.docs_mode = DOCS_MODE_SHORTCUT

        self.config.autostart = self._chk_autostart.get_active()
        self.config.add_nemo_bookmark = self._chk_bookmark.get_active()
        self.config.notifications = self._chk_notifications.get_active()
        self.config.setup_completed = True
        self.config.paused = False
        self.config.save()

        self.config.sync_path.mkdir(parents=True, exist_ok=True)
        configure_autostart(self.config.autostart)
        if self.config.add_nemo_bookmark:
            ensure_nemo_bookmark(self.config.sync_path)

        self.hide()
        self.on_completed(self.config)
        self.destroy()

    def _show_error(self, title: str, message: str) -> None:
        dlg = Gtk.MessageDialog(
            transient_for=self,
            flags=0,
            message_type=Gtk.MessageType.ERROR,
            buttons=Gtk.ButtonsType.OK,
            text=title,
        )
        dlg.format_secondary_text(message)
        dlg.run()
        dlg.destroy()
