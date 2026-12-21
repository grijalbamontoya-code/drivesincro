"""Manejo de documentos nativos de Google (.gdoc, .gsheet, .gslides, .gdraw, .gform)."""

from __future__ import annotations

import json
import logging
import subprocess
import webbrowser
from pathlib import Path
from typing import Optional

from .constants import GOOGLE_APPS_PREFIX, GOOGLE_WORKSPACE_TYPES, SHORTCUT_EXTENSIONS

logger = logging.getLogger(__name__)


def is_google_workspace_mime(mime_type: str) -> bool:
    """Retorna True si el MIME corresponde a un documento nativo de Google Workspace."""
    return mime_type in GOOGLE_WORKSPACE_TYPES


def is_unsupported_google_mime(mime_type: str) -> bool:
    """Retorna True para otros objetos internos de Google Apps no descargables directamente."""
    return mime_type.startswith(GOOGLE_APPS_PREFIX) and mime_type not in GOOGLE_WORKSPACE_TYPES


def is_shortcut_filename(path: Path | str) -> bool:
    return Path(path).suffix.lower() in SHORTCUT_EXTENSIONS


def get_shortcut_extension(mime_type: str) -> str:
    info = GOOGLE_WORKSPACE_TYPES.get(mime_type)
    return info["shortcut_ext"] if info else ""


def get_export_info(mime_type: str) -> tuple[str, str]:
    """Retorna (extension_export, export_mime) para un documento nativo de Google."""
    info = GOOGLE_WORKSPACE_TYPES.get(mime_type)
    if not info:
        return "", ""
    return info.get("export_ext", ""), info.get("export_mime", "")


def build_google_doc_url(file_id: str, mime_type: str, web_view_link: str = "") -> str:
    if web_view_link:
        return web_view_link
    info = GOOGLE_WORKSPACE_TYPES.get(mime_type)
    if info and info.get("url_template"):
        return info["url_template"].format(file_id=file_id)
    return f"https://drive.google.com/file/d/{file_id}/view"


def write_shortcut_file(
    dest_path: Path,
    *,
    file_id: str,
    mime_type: str,
    web_view_link: str = "",
    email: str = "",
) -> None:
    """Escribe un archivo de acceso directo compatible con Google Drive Desktop (.gdoc, etc.)."""
    dest_path.parent.mkdir(parents=True, exist_ok=True)
    url = build_google_doc_url(file_id, mime_type, web_view_link)
    payload = {
        "doc_id": file_id,
        "email": email,
        "resource_key": "",
        "url": url,
    }
    tmp_path = dest_path.parent / f".drivesincro-tmp-{dest_path.name}"
    tmp_path.write_text(json.dumps(payload, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    tmp_path.replace(dest_path)


def read_shortcut_url(path: Path) -> Optional[str]:
    """Extrae la URL destino desde un archivo .gdoc/.gsheet/.gslides."""
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        url = str(data.get("url", "")).strip()
        if url.startswith(("https://", "http://")):
            return url
        doc_id = str(data.get("doc_id", "")).strip()
        if doc_id:
            return f"https://drive.google.com/open?id={doc_id}"
    except Exception as exc:
        logger.error("No se pudo leer acceso directo %s: %s", path, exc)
    return None


def open_shortcut_in_browser(path: Path) -> bool:
    """Abre un archivo .gdoc/.gsheet/.gslides en el navegador predeterminado de Linux Mint."""
    url = read_shortcut_url(path)
    if not url:
        return False
    try:
        proc = subprocess.run(
            ["xdg-open", url],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            check=False,
        )
        if proc.returncode == 0:
            return True
    except Exception:
        pass
    return webbrowser.open(url)
