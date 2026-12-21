"""Autenticación OAuth 2.0 de escritorio con PKCE para Google Drive."""

from __future__ import annotations

import base64
import hashlib
import html
import http.server
import json
import logging
import os
import secrets
import threading
import time
import urllib.parse
import webbrowser
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Optional

import requests

from .config import find_credentials_file
from .constants import (
    GOOGLE_AUTH_URI,
    GOOGLE_REVOKE_URI,
    GOOGLE_TOKEN_URI,
    OAUTH_SCOPES,
    TOKEN_FILE,
    USER_CREDENTIALS_FILE,
)

logger = logging.getLogger(__name__)


class AuthError(Exception):
    """Error de autenticación o credenciales OAuth."""


@dataclass
class OAuthClientConfig:
    client_id: str
    client_secret: str
    auth_uri: str = GOOGLE_AUTH_URI
    token_uri: str = GOOGLE_TOKEN_URI


@dataclass
class TokenData:
    access_token: str
    refresh_token: str
    expires_at: float
    token_type: str = "Bearer"
    scope: str = ""

    @property
    def is_expired(self) -> bool:
        return time.time() >= (self.expires_at - 90)

    def to_dict(self) -> dict[str, Any]:
        return {
            "access_token": self.access_token,
            "refresh_token": self.refresh_token,
            "expires_at": self.expires_at,
            "token_type": self.token_type,
            "scope": self.scope,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "TokenData":
        return cls(
            access_token=str(data.get("access_token", "")),
            refresh_token=str(data.get("refresh_token", "")),
            expires_at=float(data.get("expires_at", 0)),
            token_type=str(data.get("token_type", "Bearer")),
            scope=str(data.get("scope", "")),
        )


def parse_credentials_json(path: Path) -> OAuthClientConfig:
    """Lee y valida un archivo credentials.json descargado de Google Cloud Console."""
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except Exception as exc:
        raise AuthError(f"El archivo de credenciales no es un JSON válido: {exc}") from exc

    if not isinstance(raw, dict):
        raise AuthError("Formato de credentials.json inválido.")

    section = raw.get("installed") or raw.get("web") or raw
    if not isinstance(section, dict):
        raise AuthError("No se encontró la sección 'installed' en credentials.json.")

    client_id = str(section.get("client_id", "")).strip()
    client_secret = str(section.get("client_secret", "")).strip()
    if not client_id or not client_secret:
        raise AuthError(
            "El archivo credentials.json debe contener 'client_id' y 'client_secret'."
        )

    return OAuthClientConfig(
        client_id=client_id,
        client_secret=client_secret,
        auth_uri=str(section.get("auth_uri", GOOGLE_AUTH_URI)),
        token_uri=str(section.get("token_uri", GOOGLE_TOKEN_URI)),
    )


def save_user_credentials(client_id: str, client_secret: str, target: Path | None = None) -> Path:
    """Guarda Client ID y Client Secret del usuario en ~/.config/drivesincro/credentials.json."""
    cid = client_id.strip()
    csec = client_secret.strip()
    if not cid or not csec:
        raise AuthError("Debes proporcionar tanto el Client ID como el Client Secret.")

    dest = target or USER_CREDENTIALS_FILE
    dest.parent.mkdir(parents=True, exist_ok=True)
    payload = {
        "installed": {
            "client_id": cid,
            "client_secret": csec,
            "auth_uri": GOOGLE_AUTH_URI,
            "token_uri": GOOGLE_TOKEN_URI,
            "redirect_uris": ["http://127.0.0.1"],
        }
    }
    tmp = dest.with_suffix(".tmp")
    tmp.write_text(json.dumps(payload, indent=2), encoding="utf-8")
    os.chmod(tmp, 0o600)
    tmp.replace(dest)
    return dest


def import_credentials_file(source_path: Path, target: Path | None = None) -> OAuthClientConfig:
    """Valida e importa un archivo credentials.json a la configuración del usuario."""
    cfg = parse_credentials_json(source_path)
    save_user_credentials(cfg.client_id, cfg.client_secret, target=target)
    return cfg


def _generate_pkce_pair() -> tuple[str, str]:
    verifier = base64.urlsafe_b64encode(secrets.token_bytes(32)).rstrip(b"=").decode("ascii")
    digest = hashlib.sha256(verifier.encode("ascii")).digest()
    challenge = base64.urlsafe_b64encode(digest).rstrip(b"=").decode("ascii")
    return verifier, challenge


SUCCESS_HTML = """<!DOCTYPE html>
<html lang="es">
<head>
  <meta charset="utf-8">
  <title>DriveSincro - Sesión iniciada</title>
  <style>
    body { font-family: system-ui, -apple-system, sans-serif; background: #f4f7f5;
           color: #1e293b; display: flex; align-items: center; justify-content: center;
           height: 100vh; margin: 0; }
    .card { background: #fff; padding: 36px 42px; border-radius: 14px;
            box-shadow: 0 10px 30px rgba(0,0,0,0.08); text-align: center; max-width: 440px; }
    .icon { font-size: 48px; color: #16a34a; margin-bottom: 12px; }
    h1 { margin: 0 0 10px; font-size: 22px; }
    p { margin: 0; color: #475569; line-height: 1.5; }
  </style>
</head>
<body>
  <div class="card">
    <div class="icon">&#10004;</div>
    <h1>Cuenta de Google conectada</h1>
    <p>DriveSincro recibió la autorización correctamente.<br>
    Ya puedes cerrar esta pestaña y volver a la aplicación.</p>
  </div>
</body>
</html>"""

ERROR_HTML_TEMPLATE = """<!DOCTYPE html>
<html lang="es">
<head>
  <meta charset="utf-8">
  <title>DriveSincro - Error de inicio de sesión</title>
  <style>
    body {{ font-family: system-ui, -apple-system, sans-serif; background: #fef2f2;
           color: #1e293b; display: flex; align-items: center; justify-content: center;
           height: 100vh; margin: 0; }}
    .card {{ background: #fff; padding: 36px 42px; border-radius: 14px;
            box-shadow: 0 10px 30px rgba(0,0,0,0.08); text-align: center; max-width: 440px; }}
    .icon {{ font-size: 48px; color: #dc2626; margin-bottom: 12px; }}
    h1 {{ margin: 0 0 10px; font-size: 22px; }}
    p {{ margin: 0; color: #475569; line-height: 1.5; }}
  </style>
</head>
<body>
  <div class="card">
    <div class="icon">&#10006;</div>
    <h1>No se completó el inicio de sesión</h1>
    <p>{reason}</p>
  </div>
</body>
</html>"""


class OAuthManager:
    """Gestiona inicio de sesión OAuth 2.0, refresco y cierre de sesión."""

    def __init__(
        self,
        credentials_path: Path | None = None,
        token_path: Path | None = None,
    ) -> None:
        self._custom_credentials_path = credentials_path
        self.token_path = token_path or TOKEN_FILE
        self._lock = threading.RLock()
        self._token: Optional[TokenData] = self._load_token()

    def get_client_config(self) -> OAuthClientConfig:
        cred_file = find_credentials_file(self._custom_credentials_path)
        if not cred_file:
            raise AuthError(
                "No se encontró credentials.json. Configura tus credenciales OAuth 2.0 primero."
            )
        return parse_credentials_json(cred_file)

    def has_credentials(self) -> bool:
        try:
            self.get_client_config()
            return True
        except AuthError:
            return False

    def is_authenticated(self) -> bool:
        with self._lock:
            return self._token is not None and bool(
                self._token.refresh_token or not self._token.is_expired
            )

    def _load_token(self) -> Optional[TokenData]:
        if not self.token_path.is_file():
            return None
        try:
            data = json.loads(self.token_path.read_text(encoding="utf-8"))
            if isinstance(data, dict) and data.get("access_token"):
                return TokenData.from_dict(data)
        except Exception as exc:
            logger.warning("No se pudo cargar token OAuth en %s: %s", self.token_path, exc)
        return None

    def _save_token(self, token: TokenData) -> None:
        self.token_path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.token_path.with_suffix(".tmp")
        tmp.write_text(json.dumps(token.to_dict(), indent=2), encoding="utf-8")
        os.chmod(tmp, 0o600)
        tmp.replace(self.token_path)

    def get_valid_access_token(self, force_refresh: bool = False) -> str:
        """Retorna un access_token vigente, refrescándolo automáticamente si expiró."""
        with self._lock:
            if self._token is None:
                self._token = self._load_token()
            if self._token is None:
                raise AuthError("No hay sesión iniciada con Google.")
            if force_refresh or self._token.is_expired:
                self._refresh_locked()
            return self._token.access_token

    def _refresh_locked(self) -> None:
        if not self._token or not self._token.refresh_token:
            raise AuthError("La sesión expiró y no hay refresh_token. Inicia sesión nuevamente.")
        client = self.get_client_config()
        resp = requests.post(
            client.token_uri,
            data={
                "client_id": client.client_id,
                "client_secret": client.client_secret,
                "refresh_token": self._token.refresh_token,
                "grant_type": "refresh_token",
            },
            timeout=20,
        )
        if resp.status_code != 200:
            detail = resp.text[:300]
            if resp.status_code in (400, 401) and "invalid_grant" in detail:
                raise AuthError(
                    "El acceso de Google fue revocado o expiró. Vuelve a iniciar sesión."
                )
            raise AuthError(f"Error al refrescar token ({resp.status_code}): {detail}")

        payload = resp.json()
        expires_in = int(payload.get("expires_in", 3600))
        self._token = TokenData(
            access_token=payload["access_token"],
            refresh_token=payload.get("refresh_token") or self._token.refresh_token,
            expires_at=time.time() + expires_in,
            token_type=payload.get("token_type", "Bearer"),
            scope=payload.get("scope", self._token.scope),
        )
        self._save_token(self._token)

    def sign_in_interactive(
        self,
        timeout: int = 300,
        url_callback: Optional[Callable[[str], None]] = None,
        cancel_event: Optional[threading.Event] = None,
    ) -> TokenData:
        """Ejecuta el flujo OAuth 2.0 en el navegador con servidor loopback temporal."""
        client = self.get_client_config()
        verifier, challenge = _generate_pkce_pair()
        expected_state = secrets.token_urlsafe(24)

        result: dict[str, Optional[str]] = {"code": None, "error": None}
        done_event = threading.Event()

        class CallbackHandler(http.server.BaseHTTPRequestHandler):
            def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
                return

            def do_GET(self) -> None:  # noqa: N802
                parsed = urllib.parse.urlparse(self.path)
                if parsed.path != "/callback":
                    self.send_response(404)
                    self.end_headers()
                    return

                params = urllib.parse.parse_qs(parsed.query)
                state = params.get("state", [""])[0]
                if state != expected_state:
                    result["error"] = "Estado OAuth inválido (posible solicitud expirada)."
                    body = ERROR_HTML_TEMPLATE.format(reason=html.escape(result["error"]))
                    self._reply_html(400, body)
                    done_event.set()
                    return

                if "error" in params:
                    err_code = params["error"][0]
                    result["error"] = f"Google devolvió el error: {err_code}"
                    body = ERROR_HTML_TEMPLATE.format(reason=html.escape(result["error"]))
                    self._reply_html(400, body)
                    done_event.set()
                    return

                code = params.get("code", [""])[0]
                if not code:
                    result["error"] = "No se recibió el código de autorización."
                    body = ERROR_HTML_TEMPLATE.format(reason=html.escape(result["error"]))
                    self._reply_html(400, body)
                    done_event.set()
                    return

                result["code"] = code
                self._reply_html(200, SUCCESS_HTML)
                done_event.set()

            def _reply_html(self, status_code: int, content: str) -> None:
                encoded = content.encode("utf-8")
                self.send_response(status_code)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Content-Length", str(len(encoded)))
                self.end_headers()
                self.wfile.write(encoded)

        server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), CallbackHandler)
        port = server.server_address[1]
        redirect_uri = f"http://127.0.0.1:{port}/callback"

        server_thread = threading.Thread(target=server.serve_forever, daemon=True)
        server_thread.start()

        auth_params = {
            "client_id": client.client_id,
            "redirect_uri": redirect_uri,
            "response_type": "code",
            "scope": " ".join(OAUTH_SCOPES),
            "access_type": "offline",
            "prompt": "consent select_account",
            "state": expected_state,
            "code_challenge": challenge,
            "code_challenge_method": "S256",
        }
        auth_url = f"{client.auth_uri}?{urllib.parse.urlencode(auth_params)}"

        try:
            if url_callback:
                url_callback(auth_url)
            else:
                webbrowser.open(auth_url)

            deadline = time.time() + timeout
            while not done_event.is_set():
                if cancel_event and cancel_event.is_set():
                    raise AuthError("Inicio de sesión cancelado por el usuario.")
                if time.time() >= deadline:
                    raise AuthError("Tiempo de espera agotado al iniciar sesión con Google.")
                done_event.wait(0.25)
        finally:
            server.shutdown()
            server.server_close()

        if result["error"]:
            raise AuthError(result["error"])
        if not result["code"]:
            raise AuthError("No se obtuvo autorización de Google.")

        token = self._exchange_code(
            client=client,
            code=result["code"],
            redirect_uri=redirect_uri,
            code_verifier=verifier,
        )
        with self._lock:
            self._token = token
            self._save_token(token)
        return token

    @staticmethod
    def _exchange_code(
        client: OAuthClientConfig,
        code: str,
        redirect_uri: str,
        code_verifier: str,
    ) -> TokenData:
        resp = requests.post(
            client.token_uri,
            data={
                "client_id": client.client_id,
                "client_secret": client.client_secret,
                "code": code,
                "redirect_uri": redirect_uri,
                "grant_type": "authorization_code",
                "code_verifier": code_verifier,
            },
            timeout=20,
        )
        if resp.status_code != 200:
            raise AuthError(
                f"Error al intercambiar código OAuth ({resp.status_code}): {resp.text[:300]}"
            )
        payload = resp.json()
        expires_in = int(payload.get("expires_in", 3600))
        return TokenData(
            access_token=payload["access_token"],
            refresh_token=payload.get("refresh_token", ""),
            expires_at=time.time() + expires_in,
            token_type=payload.get("token_type", "Bearer"),
            scope=payload.get("scope", ""),
        )

    def sign_out(self) -> None:
        """Revoca el token remoto (best-effort) y elimina el token local."""
        with self._lock:
            token = self._token or self._load_token()
            if token:
                revoke_target = token.refresh_token or token.access_token
                if revoke_target:
                    try:
                        requests.post(
                            GOOGLE_REVOKE_URI,
                            params={"token": revoke_target},
                            timeout=10,
                        )
                    except Exception:
                        pass
            self._token = None
            if self.token_path.exists():
                self.token_path.unlink()
