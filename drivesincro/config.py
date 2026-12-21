"""Gestión de configuración del usuario, inicio automático y marcador en Nemo/GTK3."""

from __future__ import annotations

import json
import logging
import os
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any
from urllib.parse import quote

from .constants import (
    AUTOSTART_DIR,
    CONFIG_DIR,
    CONFIG_FILE,
    CONFLICT_KEEP_BOTH,
    CONFLICT_PREFER_LOCAL,
    CONFLICT_PREFER_REMOTE,
    DEFAULT_IGNORE_PATTERNS,
    DEFAULT_POLL_INTERVAL,
    DEFAULT_SYNC_DIR,
    DOCS_MODE_EXPORT,
    DOCS_MODE_SHORTCUT,
    DOCS_MODE_SKIP,
    GTK3_BOOKMARKS_FILE,
    SYSTEM_CREDENTIALS_FILE,
    USER_AUTOSTART_FILE,
    USER_CREDENTIALS_FILE,
)

logger = logging.getLogger(__name__)

VALID_DOCS_MODES = {DOCS_MODE_SHORTCUT, DOCS_MODE_EXPORT, DOCS_MODE_SKIP}
VALID_CONFLICT_POLICIES = {
    CONFLICT_KEEP_BOTH,
    CONFLICT_PREFER_LOCAL,
    CONFLICT_PREFER_REMOTE,
}


@dataclass
class AppConfig:
    """Configuración persistente de DriveSincro."""

    sync_dir: str = str(DEFAULT_SYNC_DIR)
    docs_mode: str = DOCS_MODE_SHORTCUT
    poll_interval: int = DEFAULT_POLL_INTERVAL
    autostart: bool = True
    notifications: bool = True
    conflict_policy: str = CONFLICT_KEEP_BOTH
    ignore_patterns: list[str] = field(default_factory=lambda: list(DEFAULT_IGNORE_PATTERNS))
    account_email: str = ""
    account_name: str = ""
    setup_completed: bool = False
    paused: bool = False
    add_nemo_bookmark: bool = True

    @property
    def sync_path(self) -> Path:
        return Path(self.sync_dir).expanduser().resolve()

    def validate(self) -> None:
        if self.docs_mode not in VALID_DOCS_MODES:
            self.docs_mode = DOCS_MODE_SHORTCUT
        if self.conflict_policy not in VALID_CONFLICT_POLICIES:
            self.conflict_policy = CONFLICT_KEEP_BOTH
        self.poll_interval = max(5, min(3600, int(self.poll_interval)))
        if not isinstance(self.ignore_patterns, list):
            self.ignore_patterns = list(DEFAULT_IGNORE_PATTERNS)

    def to_dict(self) -> dict[str, Any]:
        self.validate()
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "AppConfig":
        valid_fields = {f.name for f in cls.__dataclass_fields__.values()}
        filtered = {k: v for k, v in data.items() if k in valid_fields}
        cfg = cls(**filtered)
        cfg.validate()
        return cfg

    @classmethod
    def load(cls, path: Path | None = None) -> "AppConfig":
        cfg_path = path or CONFIG_FILE
        if not cfg_path.exists():
            return cls()
        try:
            with cfg_path.open("r", encoding="utf-8") as fh:
                raw = json.load(fh)
            if isinstance(raw, dict):
                return cls.from_dict(raw)
        except Exception as exc:
            logger.warning("No se pudo leer configuración en %s: %s", cfg_path, exc)
        return cls()

    def save(self, path: Path | None = None) -> None:
        cfg_path = path or CONFIG_FILE
        cfg_path.parent.mkdir(parents=True, exist_ok=True)
        tmp_path = cfg_path.with_suffix(".tmp")
        with tmp_path.open("w", encoding="utf-8") as fh:
            json.dump(self.to_dict(), fh, indent=2, ensure_ascii=False)
        os.chmod(tmp_path, 0o600)
        tmp_path.replace(cfg_path)


def find_credentials_file(custom_path: Path | None = None) -> Path | None:
    """Busca credentials.json en la configuración del usuario o en /etc/drivesincro."""
    candidates = []
    if custom_path:
        candidates.append(custom_path)
    candidates.extend([USER_CREDENTIALS_FILE, SYSTEM_CREDENTIALS_FILE])
    for path in candidates:
        if path and path.is_file():
            return path
    return None


def configure_autostart(enabled: bool) -> None:
    """Crea o elimina la entrada de inicio automático en ~/.config/autostart."""
    try:
        AUTOSTART_DIR.mkdir(parents=True, exist_ok=True)
        if enabled:
            content = (
                "[Desktop Entry]\n"
                "Type=Application\n"
                "Name=DriveSincro\n"
                "Comment=Sincronización bidireccional con Google Drive\n"
                "Exec=drivesincro --minimized\n"
                "Icon=drivesincro\n"
                "Terminal=false\n"
                "Categories=Network;Utility;\n"
                "X-GNOME-Autostart-enabled=true\n"
                "X-GNOME-Autostart-Delay=5\n"
                "StartupNotify=false\n"
            )
            USER_AUTOSTART_FILE.write_text(content, encoding="utf-8")
        else:
            if USER_AUTOSTART_FILE.exists():
                USER_AUTOSTART_FILE.unlink()
    except Exception as exc:
        logger.warning("No se pudo actualizar el inicio automático: %s", exc)


def ensure_nemo_bookmark(sync_path: Path, label: str = "Google Drive") -> None:
    """Agrega la carpeta local de Google Drive al panel lateral de Nemo/GTK3."""
    try:
        uri = f"file://{quote(str(sync_path.resolve()))}"
        GTK3_BOOKMARKS_FILE.parent.mkdir(parents=True, exist_ok=True)
        existing_lines: list[str] = []
        if GTK3_BOOKMARKS_FILE.exists():
            existing_lines = GTK3_BOOKMARKS_FILE.read_text(encoding="utf-8").splitlines()
        for line in existing_lines:
            if line.strip().split(" ", 1)[0] == uri:
                return
        existing_lines.append(f"{uri} {label}")
        GTK3_BOOKMARKS_FILE.write_text("\n".join(existing_lines) + "\n", encoding="utf-8")
    except Exception as exc:
        logger.warning("No se pudo añadir marcador en Nemo/GTK3: %s", exc)
