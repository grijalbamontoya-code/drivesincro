"""Constantes globales, rutas XDG, tipos MIME y valores por defecto."""

from __future__ import annotations

import os
from pathlib import Path

APP_ID = "org.drivesincro.app"
APP_NAME = "DriveSincro"
PACKAGE_NAME = "drivesincro"

# Rutas XDG estándar del usuario
XDG_CONFIG_HOME = Path(os.environ.get("XDG_CONFIG_HOME", Path.home() / ".config"))
XDG_DATA_HOME = Path(os.environ.get("XDG_DATA_HOME", Path.home() / ".local" / "share"))
XDG_CACHE_HOME = Path(os.environ.get("XDG_CACHE_HOME", Path.home() / ".cache"))

CONFIG_DIR = XDG_CONFIG_HOME / PACKAGE_NAME
DATA_DIR = XDG_DATA_HOME / PACKAGE_NAME
CACHE_DIR = XDG_CACHE_HOME / PACKAGE_NAME

CONFIG_FILE = CONFIG_DIR / "config.json"
TOKEN_FILE = CONFIG_DIR / "token.json"
USER_CREDENTIALS_FILE = CONFIG_DIR / "credentials.json"
SYSTEM_CREDENTIALS_FILE = Path("/etc/drivesincro/credentials.json")

STATE_DB_FILE = DATA_DIR / "state.db"
LOG_DIR = DATA_DIR / "logs"
LOG_FILE = LOG_DIR / "drivesincro.log"
IPC_SOCKET_PATH = CACHE_DIR / "control.sock"
LOCK_FILE = CACHE_DIR / "drivesincro.lock"

AUTOSTART_DIR = XDG_CONFIG_HOME / "autostart"
USER_AUTOSTART_FILE = AUTOSTART_DIR / "drivesincro.desktop"
GTK3_BOOKMARKS_FILE = XDG_CONFIG_HOME / "gtk-3.0" / "bookmarks"

DEFAULT_SYNC_DIR = Path.home() / "GoogleDrive"

# Google OAuth 2.0 y Drive API v3
GOOGLE_AUTH_URI = "https://accounts.google.com/o/oauth2/v2/auth"
GOOGLE_TOKEN_URI = "https://oauth2.googleapis.com/token"
GOOGLE_REVOKE_URI = "https://oauth2.googleapis.com/revoke"
DRIVE_API_BASE = "https://www.googleapis.com/drive/v3"
DRIVE_UPLOAD_BASE = "https://www.googleapis.com/upload/drive/v3"

# Scopes necesarios para sincronización completa de Mi unidad + info de perfil/cuota
OAUTH_SCOPES = [
    "https://www.googleapis.com/auth/drive",
    "https://www.googleapis.com/auth/userinfo.email",
    "https://www.googleapis.com/auth/userinfo.profile",
]

# MIME types especiales de Google Drive
FOLDER_MIME = "application/vnd.google-apps.folder"
SHORTCUT_MIME = "application/vnd.google-apps.shortcut"
GOOGLE_APPS_PREFIX = "application/vnd.google-apps."

# Mapeo de documentos nativos de Google Workspace
# mime_type -> (extension_acceso_directo, extension_export, mime_export, url_template)
GOOGLE_WORKSPACE_TYPES: dict[str, dict[str, str]] = {
    "application/vnd.google-apps.document": {
        "shortcut_ext": ".gdoc",
        "export_ext": ".docx",
        "export_mime": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
        "url_template": "https://docs.google.com/document/d/{file_id}/edit",
        "label": "Documento de Google",
    },
    "application/vnd.google-apps.spreadsheet": {
        "shortcut_ext": ".gsheet",
        "export_ext": ".xlsx",
        "export_mime": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        "url_template": "https://docs.google.com/spreadsheets/d/{file_id}/edit",
        "label": "Hoja de cálculo de Google",
    },
    "application/vnd.google-apps.presentation": {
        "shortcut_ext": ".gslides",
        "export_ext": ".pptx",
        "export_mime": "application/vnd.openxmlformats-officedocument.presentationml.presentation",
        "url_template": "https://docs.google.com/presentation/d/{file_id}/edit",
        "label": "Presentación de Google",
    },
    "application/vnd.google-apps.drawing": {
        "shortcut_ext": ".gdraw",
        "export_ext": ".pdf",
        "export_mime": "application/pdf",
        "url_template": "https://docs.google.com/drawings/d/{file_id}/edit",
        "label": "Dibujo de Google",
    },
    "application/vnd.google-apps.form": {
        "shortcut_ext": ".gform",
        "export_ext": ".pdf",
        "export_mime": "application/pdf",
        "url_template": "https://docs.google.com/forms/d/{file_id}/edit",
        "label": "Formulario de Google",
    },
    "application/vnd.google-apps.site": {
        "shortcut_ext": ".gsite",
        "export_ext": "",
        "export_mime": "",
        "url_template": "https://sites.google.com/d/{file_id}/edit",
        "label": "Google Sites",
    },
    "application/vnd.google-apps.map": {
        "shortcut_ext": ".gmap",
        "export_ext": "",
        "export_mime": "",
        "url_template": "https://www.google.com/maps/d/edit?mid={file_id}",
        "label": "Google My Maps",
    },
}

SHORTCUT_EXTENSIONS = frozenset(
    info["shortcut_ext"] for info in GOOGLE_WORKSPACE_TYPES.values() if info["shortcut_ext"]
)

# Modos de manejo de Google Docs
DOCS_MODE_SHORTCUT = "shortcut"  # Igual que Drive para Windows (.gdoc/.gsheet/.gslides)
DOCS_MODE_EXPORT = "export"      # Exporta a .docx/.xlsx/.pptx para LibreOffice
DOCS_MODE_SKIP = "skip"          # Omite documentos nativos

# Políticas de resolución de conflictos
CONFLICT_KEEP_BOTH = "keep_both"
CONFLICT_PREFER_LOCAL = "prefer_local"
CONFLICT_PREFER_REMOTE = "prefer_remote"

# Patrones ignorados por defecto (archivos temporales, bloqueos de LibreOffice/editores, etc.)
DEFAULT_IGNORE_PATTERNS = [
    ".~lock.*",
    "~*",
    "*.tmp",
    "*.temp",
    "*.swp",
    "*.swo",
    "*.part",
    "*.crdownload",
    "*.download",
    ".DS_Store",
    "Thumbs.db",
    "desktop.ini",
    ".drivesincro-tmp-*",
    ".Trash-*",
]

# Límites de transferencia
UPLOAD_CHUNK_SIZE = 8 * 1024 * 1024  # 8 MB (múltiplo de 256 KB requerido por Google)
DOWNLOAD_CHUNK_SIZE = 1 * 1024 * 1024  # 1 MB
DEFAULT_POLL_INTERVAL = 15  # segundos
DEBOUNCE_SECONDS = 1.5
