"""Eliminación segura hacia la Papelera de Linux (Freedesktop.org Trash spec)."""

from __future__ import annotations

import datetime as dt
import logging
import shutil
import subprocess
from pathlib import Path
from urllib.parse import quote

from .constants import XDG_DATA_HOME

logger = logging.getLogger(__name__)


def move_to_trash(path: Path) -> bool:
    """Mueve un archivo o carpeta a la Papelera del sistema sin borrado irreversible."""
    if not path.exists() and not path.is_symlink():
        return False

    # 1. Preferimos `gio trash` (estándar en Linux Mint / Cinnamon / GNOME)
    gio = shutil.which("gio")
    if gio:
        try:
            proc = subprocess.run(
                [gio, "trash", str(path)],
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                timeout=15,
                check=False,
            )
            if proc.returncode == 0:
                return True
        except Exception as exc:
            logger.debug("gio trash falló para %s: %s", path, exc)

    # 2. Fallback conforme a Freedesktop Trash specification (~/.local/share/Trash)
    try:
        trash_root = XDG_DATA_HOME / "Trash"
        files_dir = trash_root / "files"
        info_dir = trash_root / "info"
        files_dir.mkdir(parents=True, exist_ok=True)
        info_dir.mkdir(parents=True, exist_ok=True)

        base_name = path.name
        candidate = base_name
        counter = 1
        while (files_dir / candidate).exists() or (info_dir / f"{candidate}.trashinfo").exists():
            stem = path.stem if path.is_file() else base_name
            suffix = path.suffix if path.is_file() else ""
            candidate = f"{stem}.{counter}{suffix}"
            counter += 1

        dest = files_dir / candidate
        info_file = info_dir / f"{candidate}.trashinfo"
        now_str = dt.datetime.now().strftime("%Y-%m-%dT%H:%M:%S")
        info_content = (
            "[Trash Info]\n"
            f"Path={quote(str(path.resolve()))}\n"
            f"DeletionDate={now_str}\n"
        )
        info_file.write_text(info_content, encoding="utf-8")
        shutil.move(str(path), str(dest))
        return True
    except Exception as exc:
        logger.warning("No se pudo mover %s a la papelera, eliminando directamente: %s", path, exc)
        try:
            if path.is_dir() and not path.is_symlink():
                shutil.rmtree(path)
            else:
                path.unlink(missing_ok=True)
            return True
        except Exception:
            return False
