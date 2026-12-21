"""Comunicación IPC local (socket Unix) y bloqueo de instancia única."""

from __future__ import annotations

import fcntl
import json
import logging
import os
import socket
import threading
from pathlib import Path
from typing import Any, Callable, Optional

from .constants import IPC_SOCKET_PATH, LOCK_FILE

logger = logging.getLogger(__name__)


class SingleInstanceLock:
    """Garantiza que solo se ejecute una instancia de DriveSincro por sesión de usuario."""

    def __init__(self, lock_path: Path | None = None) -> None:
        self.lock_path = lock_path or LOCK_FILE
        self._fd: Optional[int] = None

    def acquire(self) -> bool:
        self.lock_path.parent.mkdir(parents=True, exist_ok=True)
        fd = os.open(str(self.lock_path), os.O_CREAT | os.O_RDWR, 0o600)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            os.ftruncate(fd, 0)
            os.write(fd, f"{os.getpid()}\n".encode("ascii"))
            self._fd = fd
            return True
        except BlockingIOError:
            os.close(fd)
            return False

    def release(self) -> None:
        if self._fd is not None:
            try:
                fcntl.flock(self._fd, fcntl.LOCK_UN)
                os.close(self._fd)
            except OSError:
                pass
            self._fd = None


class IPCServer:
    """Servidor de control local sobre socket Unix para comandos CLI."""

    def __init__(
        self,
        handler: Callable[[str, dict[str, Any]], dict[str, Any]],
        socket_path: Path | None = None,
    ) -> None:
        self.handler = handler
        self.socket_path = socket_path or IPC_SOCKET_PATH
        self._sock: Optional[socket.socket] = None
        self._stop = threading.Event()
        self._thread: Optional[threading.Thread] = None

    def start(self) -> None:
        self.socket_path.parent.mkdir(parents=True, exist_ok=True)
        if self.socket_path.exists():
            try:
                self.socket_path.unlink()
            except OSError:
                pass
        sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        sock.bind(str(self.socket_path))
        os.chmod(self.socket_path, 0o600)
        sock.listen(5)
        sock.settimeout(1.0)
        self._sock = sock
        self._stop.clear()
        self._thread = threading.Thread(target=self._serve, name="drivesincro-ipc", daemon=True)
        self._thread.start()

    def _serve(self) -> None:
        assert self._sock is not None
        while not self._stop.is_set():
            try:
                conn, _ = self._sock.accept()
            except socket.timeout:
                continue
            except OSError:
                break
            with conn:
                try:
                    raw = conn.recv(8192).decode("utf-8").strip()
                    if not raw:
                        continue
                    req = json.loads(raw)
                    cmd = str(req.get("command", ""))
                    args = req.get("args") or {}
                    reply = self.handler(cmd, args)
                except Exception as exc:
                    reply = {"ok": False, "error": str(exc)}
                try:
                    conn.sendall((json.dumps(reply, ensure_ascii=False) + "\n").encode("utf-8"))
                except OSError:
                    pass

    def stop(self) -> None:
        self._stop.set()
        if self._sock:
            try:
                self._sock.close()
            except OSError:
                pass
            self._sock = None
        if self._thread:
            self._thread.join(timeout=3)
            self._thread = None
        if self.socket_path.exists():
            try:
                self.socket_path.unlink()
            except OSError:
                pass


def send_ipc_command(
    command: str,
    args: Optional[dict[str, Any]] = None,
    socket_path: Path | None = None,
    timeout: float = 3.0,
) -> Optional[dict[str, Any]]:
    """Envía un comando a la instancia activa de DriveSincro."""
    target = socket_path or IPC_SOCKET_PATH
    if not target.exists():
        return None
    try:
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as sock:
            sock.settimeout(timeout)
            sock.connect(str(target))
            payload = json.dumps({"command": command, "args": args or {}}) + "\n"
            sock.sendall(payload.encode("utf-8"))
            chunks: list[bytes] = []
            while True:
                data = sock.recv(4096)
                if not data:
                    break
                chunks.append(data)
                if b"\n" in data:
                    break
            raw = b"".join(chunks).decode("utf-8").strip()
            return json.loads(raw) if raw else None
    except OSError:
        return None
