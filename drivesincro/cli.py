"""Punto de entrada CLI y lanzador de escritorio para DriveSincro."""

from __future__ import annotations

import argparse
import json
import logging
import sys
from logging.handlers import RotatingFileHandler
from pathlib import Path

from . import __version__
from .constants import LOG_DIR, LOG_FILE
from .google_docs import open_shortcut_in_browser
from .ipc import send_ipc_command


def setup_logging(verbose: bool = False) -> None:
    LOG_DIR.mkdir(parents=True, exist_ok=True)
    level = logging.DEBUG if verbose else logging.INFO
    formatter = logging.Formatter(
        "%(asctime)s [%(levelname)s] %(name)s: %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
    )
    root = logging.getLogger()
    root.setLevel(level)
    root.handlers.clear()

    fh = RotatingFileHandler(LOG_FILE, maxBytes=5 * 1024 * 1024, backupCount=3, encoding="utf-8")
    fh.setFormatter(formatter)
    root.addHandler(fh)

    sh = logging.StreamHandler(sys.stderr)
    sh.setFormatter(formatter)
    sh.setLevel(logging.DEBUG if verbose else logging.WARNING)
    root.addHandler(sh)


def main_open(argv: list[str] | None = None) -> int:
    """Abre un archivo .gdoc/.gsheet/.gslides en el navegador predeterminado."""
    args = argv if argv is not None else sys.argv[1:]
    if not args:
        print("Uso: drivesincro-open <archivo.gdoc|.gsheet|.gslides>", file=sys.stderr)
        return 1
    target = Path(args[0])
    if not target.is_file():
        print(f"Archivo no encontrado: {target}", file=sys.stderr)
        return 1
    if not open_shortcut_in_browser(target):
        print(f"No se pudo abrir el acceso directo de Google Drive: {target}", file=sys.stderr)
        return 1
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="drivesincro",
        description="DriveSincro — Sincronización bidireccional con Google Drive para Linux Mint.",
    )
    parser.add_argument("--version", action="version", version=f"DriveSincro {__version__}")
    parser.add_argument(
        "--minimized",
        action="store_true",
        help="Iniciar minimizado en la bandeja del sistema.",
    )
    parser.add_argument(
        "--wizard",
        action="store_true",
        help="Abrir el asistente de configuración inicial.",
    )
    parser.add_argument("-v", "--verbose", action="store_true", help="Activar logs detallados.")

    sub = parser.add_subparsers(dest="command")
    sub.add_parser("status", help="Mostrar estado actual de sincronización.")
    sub.add_parser("sync", help="Forzar comprobación inmediata de cambios en la nube.")
    sub.add_parser("rescan", help="Ejecutar reconciliación completa local/nube.")
    sub.add_parser("pause", help="Pausar sincronización.")
    sub.add_parser("resume", help="Reanudar sincronización.")
    sub.add_parser("show", help="Mostrar la ventana principal.")
    sub.add_parser("quit", help="Detener DriveSincro.")
    open_p = sub.add_parser("open", help="Abrir un acceso directo .gdoc/.gsheet/.gslides.")
    open_p.add_argument("file", help="Ruta al archivo de acceso directo.")

    args = parser.parse_args(argv)

    if args.command == "open":
        return main_open([args.file])

    if args.command in ("status", "sync", "rescan", "pause", "resume", "show", "quit"):
        reply = send_ipc_command(args.command)
        if reply is None:
            print("DriveSincro no está en ejecución. Inícialo con 'drivesincro'.", file=sys.stderr)
            return 1
        if args.command == "status":
            print(json.dumps(reply.get("status", {}), indent=2, ensure_ascii=False))
        elif reply.get("ok"):
            print(f"OK: {args.command}")
        else:
            print(f"Error: {reply.get('error', 'desconocido')}", file=sys.stderr)
            return 1
        return 0

    setup_logging(verbose=args.verbose)
    from .app import DriveSincroApp

    app = DriveSincroApp(start_minimized=args.minimized, force_wizard=args.wizard)
    return app.run()


if __name__ == "__main__":
    sys.exit(main())
