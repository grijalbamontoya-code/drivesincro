"""Cliente REST directo para Google Drive API v3 con descargas y subidas reanudables."""

from __future__ import annotations

import datetime as dt
import json
import logging
import mimetypes
import os
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Optional

import requests

from .auth import AuthError, OAuthManager
from .constants import (
    DOWNLOAD_CHUNK_SIZE,
    DRIVE_API_BASE,
    DRIVE_UPLOAD_BASE,
    FOLDER_MIME,
    UPLOAD_CHUNK_SIZE,
)

logger = logging.getLogger(__name__)

FILE_FIELDS = (
    "id,name,mimeType,parents,md5Checksum,modifiedTime,createdTime,"
    "size,trashed,webViewLink,shortcutDetails"
)


class DriveAPIError(Exception):
    """Error retornado por la API de Google Drive."""

    def __init__(self, message: str, status_code: int = 0) -> None:
        super().__init__(message)
        self.status_code = status_code


@dataclass
class DriveFile:
    """Representación normalizada de un archivo o carpeta en Google Drive."""

    id: str
    name: str
    mime_type: str
    parents: list[str] = field(default_factory=list)
    md5_checksum: str = ""
    modified_time: float = 0.0
    created_time: float = 0.0
    size: int = 0
    trashed: bool = False
    web_view_link: str = ""
    shortcut_target_id: str = ""
    shortcut_target_mime: str = ""

    @property
    def is_folder(self) -> bool:
        return self.mime_type == FOLDER_MIME

    @classmethod
    def from_api(cls, data: dict[str, Any]) -> "DriveFile":
        shortcut = data.get("shortcutDetails") or {}
        return cls(
            id=str(data.get("id", "")),
            name=str(data.get("name", "")),
            mime_type=str(data.get("mimeType", "")),
            parents=list(data.get("parents") or []),
            md5_checksum=str(data.get("md5Checksum", "")),
            modified_time=parse_rfc3339(data.get("modifiedTime")),
            created_time=parse_rfc3339(data.get("createdTime")),
            size=int(data.get("size") or 0),
            trashed=bool(data.get("trashed", False)),
            web_view_link=str(data.get("webViewLink", "")),
            shortcut_target_id=str(shortcut.get("targetId", "")),
            shortcut_target_mime=str(shortcut.get("targetMimeType", "")),
        )


@dataclass
class DriveChange:
    """Cambio retornado por Google Drive Changes API."""

    file_id: str
    removed: bool
    file: Optional[DriveFile] = None


@dataclass
class AccountInfo:
    """Información básica de la cuenta y almacenamiento de Google Drive."""

    email: str
    display_name: str
    storage_used: int
    storage_limit: int
    root_id: str


def parse_rfc3339(value: Optional[str]) -> float:
    """Convierte marca de tiempo ISO-8601/RFC3339 de Google Drive a timestamp Unix."""
    if not value:
        return 0.0
    try:
        normalized = value.replace("Z", "+00:00")
        return dt.datetime.fromisoformat(normalized).timestamp()
    except Exception:
        return 0.0


def format_rfc3339(ts: float) -> str:
    """Convierte timestamp Unix a formato RFC3339 UTC."""
    return dt.datetime.fromtimestamp(ts, tz=dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%fZ")


class DriveAPIClient:
    """Cliente HTTP thread-safe para Google Drive API v3 con reintentos exponenciales."""

    def __init__(self, auth: OAuthManager, timeout: int = 45, max_retries: int = 4) -> None:
        self.auth = auth
        self.timeout = timeout
        self.max_retries = max_retries
        self._session = requests.Session()
        self._session.headers.update({"User-Agent": "DriveSincro/1.0.0 (Linux Mint)"})

    def _request(
        self,
        method: str,
        url: str,
        *,
        params: Optional[dict[str, Any]] = None,
        json_body: Optional[dict[str, Any]] = None,
        data: Any = None,
        headers: Optional[dict[str, str]] = None,
        stream: bool = False,
        expected_statuses: tuple[int, ...] = (200,),
    ) -> requests.Response:
        refreshed = False
        last_exc: Optional[Exception] = None

        for attempt in range(self.max_retries + 1):
            token = self.auth.get_valid_access_token(force_refresh=False)
            req_headers = {"Authorization": f"Bearer {token}"}
            if headers:
                req_headers.update(headers)

            try:
                resp = self._session.request(
                    method=method,
                    url=url,
                    params=params,
                    json=json_body,
                    data=data,
                    headers=req_headers,
                    stream=stream,
                    timeout=self.timeout,
                )
            except requests.RequestException as exc:
                last_exc = exc
                if attempt < self.max_retries:
                    delay = min(16.0, 1.5 * (2**attempt))
                    logger.warning("Error de red en %s %s (%s). Reintentando en %.1fs", method, url, exc, delay)
                    time.sleep(delay)
                    continue
                raise DriveAPIError(f"Error de conexión con Google Drive: {exc}") from exc

            if resp.status_code == 401 and not refreshed:
                resp.close()
                self.auth.get_valid_access_token(force_refresh=True)
                refreshed = True
                continue

            if resp.status_code in (429, 500, 502, 503, 504) and attempt < self.max_retries:
                retry_after = resp.headers.get("Retry-After")
                delay = float(retry_after) if (retry_after and retry_after.isdigit()) else min(20.0, 2.0 * (2**attempt))
                logger.warning("Drive API devolvió %s. Reintentando en %.1fs", resp.status_code, delay)
                resp.close()
                time.sleep(delay)
                continue

            if resp.status_code in expected_statuses:
                return resp

            detail = ""
            try:
                detail = resp.text[:400]
            except Exception:
                pass
            status = resp.status_code
            resp.close()
            if status == 401:
                raise AuthError("Sesión de Google Drive no autorizada o expirada.")
            raise DriveAPIError(f"Error de Google Drive API ({status}): {detail}", status_code=status)

        raise DriveAPIError(f"Falló la solicitud tras reintentos: {last_exc}")

    def get_about(self) -> AccountInfo:
        """Obtiene cuenta conectada, cuota de almacenamiento e ID real de Mi unidad (root)."""
        resp = self._request(
            "GET",
            f"{DRIVE_API_BASE}/about",
            params={"fields": "user(emailAddress,displayName),storageQuota(usage,limit)"},
        )
        data = resp.json()
        user = data.get("user") or {}
        quota = data.get("storageQuota") or {}

        root_resp = self._request(
            "GET",
            f"{DRIVE_API_BASE}/files/root",
            params={"fields": "id"},
        )
        root_id = str(root_resp.json().get("id", "root"))

        return AccountInfo(
            email=str(user.get("emailAddress", "")),
            display_name=str(user.get("displayName", "")),
            storage_used=int(quota.get("usage") or 0),
            storage_limit=int(quota.get("limit") or 0),
            root_id=root_id,
        )

    def list_all_my_drive_items(self) -> list[DriveFile]:
        """Lista todos los archivos y carpetas no eliminados pertenecientes a 'Mi unidad'."""
        items: list[DriveFile] = []
        page_token: Optional[str] = None
        while True:
            params: dict[str, Any] = {
                "q": "trashed = false and 'me' in owners",
                "spaces": "drive",
                "pageSize": 1000,
                "fields": f"nextPageToken,files({FILE_FIELDS})",
            }
            if page_token:
                params["pageToken"] = page_token
            resp = self._request("GET", f"{DRIVE_API_BASE}/files", params=params)
            payload = resp.json()
            for raw in payload.get("files") or []:
                items.append(DriveFile.from_api(raw))
            page_token = payload.get("nextPageToken")
            if not page_token:
                break
        return items

    def get_file(self, file_id: str) -> Optional[DriveFile]:
        try:
            resp = self._request(
                "GET",
                f"{DRIVE_API_BASE}/files/{file_id}",
                params={"fields": FILE_FIELDS},
            )
            return DriveFile.from_api(resp.json())
        except DriveAPIError as exc:
            if exc.status_code == 404:
                return None
            raise

    def create_folder(self, name: str, parent_id: str) -> DriveFile:
        body = {
            "name": name,
            "mimeType": FOLDER_MIME,
            "parents": [parent_id],
        }
        resp = self._request(
            "POST",
            f"{DRIVE_API_BASE}/files",
            params={"fields": FILE_FIELDS},
            json_body=body,
        )
        return DriveFile.from_api(resp.json())

    def download_file(
        self,
        file_id: str,
        dest_path: Path,
        progress_cb: Optional[Callable[[int, int], None]] = None,
    ) -> None:
        """Descarga un archivo binario en streaming usando archivo temporal atómico."""
        dest_path.parent.mkdir(parents=True, exist_ok=True)
        tmp_path = dest_path.parent / f".drivesincro-tmp-{os.getpid()}-{int(time.time() * 1000)}"
        try:
            resp = self._request(
                "GET",
                f"{DRIVE_API_BASE}/files/{file_id}",
                params={"alt": "media"},
                stream=True,
            )
            total = int(resp.headers.get("Content-Length") or 0)
            downloaded = 0
            try:
                with tmp_path.open("wb") as fh:
                    for chunk in resp.iter_content(chunk_size=DOWNLOAD_CHUNK_SIZE):
                        if chunk:
                            fh.write(chunk)
                            downloaded += len(chunk)
                            if progress_cb:
                                progress_cb(downloaded, total)
            finally:
                resp.close()
            tmp_path.replace(dest_path)
        except Exception:
            if tmp_path.exists():
                tmp_path.unlink(missing_ok=True)
            raise

    def export_google_doc(self, file_id: str, export_mime: str, dest_path: Path) -> None:
        """Exporta un documento nativo de Google Workspace (Docs/Sheets/Slides)."""
        dest_path.parent.mkdir(parents=True, exist_ok=True)
        tmp_path = dest_path.parent / f".drivesincro-tmp-{os.getpid()}-{int(time.time() * 1000)}"
        try:
            resp = self._request(
                "GET",
                f"{DRIVE_API_BASE}/files/{file_id}/export",
                params={"mimeType": export_mime},
                stream=True,
            )
            try:
                with tmp_path.open("wb") as fh:
                    for chunk in resp.iter_content(chunk_size=DOWNLOAD_CHUNK_SIZE):
                        if chunk:
                            fh.write(chunk)
            finally:
                resp.close()
            tmp_path.replace(dest_path)
        except Exception:
            if tmp_path.exists():
                tmp_path.unlink(missing_ok=True)
            raise

    def upload_new_file(
        self,
        local_path: Path,
        name: str,
        parent_id: str,
        mime_type: Optional[str] = None,
        progress_cb: Optional[Callable[[int, int], None]] = None,
    ) -> DriveFile:
        """Sube un archivo nuevo mediante protocolo reanudable de Google Drive."""
        resolved_mime = mime_type or mimetypes.guess_type(name)[0] or "application/octet-stream"
        file_size = local_path.stat().st_size
        mtime = local_path.stat().st_mtime

        metadata = {
            "name": name,
            "parents": [parent_id],
            "modifiedTime": format_rfc3339(mtime),
        }

        if file_size == 0:
            # Archivo vacío: basta crear metadata + contenido vacío
            resp = self._request(
                "POST",
                f"{DRIVE_API_BASE}/files",
                params={"fields": FILE_FIELDS},
                json_body={**metadata, "mimeType": resolved_mime},
            )
            if progress_cb:
                progress_cb(0, 0)
            return DriveFile.from_api(resp.json())

        init_resp = self._request(
            "POST",
            f"{DRIVE_UPLOAD_BASE}/files",
            params={"uploadType": "resumable", "fields": FILE_FIELDS},
            json_body=metadata,
            headers={
                "X-Upload-Content-Type": resolved_mime,
                "X-Upload-Content-Length": str(file_size),
            },
            expected_statuses=(200, 201),
        )
        upload_url = init_resp.headers.get("Location")
        if not upload_url:
            raise DriveAPIError("Google Drive no devolvió URL de subida reanudable.")

        return self._upload_chunks(upload_url, local_path, file_size, resolved_mime, progress_cb)

    def update_file_content(
        self,
        file_id: str,
        local_path: Path,
        mime_type: Optional[str] = None,
        progress_cb: Optional[Callable[[int, int], None]] = None,
    ) -> DriveFile:
        """Actualiza el contenido de un archivo existente en Google Drive."""
        resolved_mime = mime_type or mimetypes.guess_type(local_path.name)[0] or "application/octet-stream"
        file_size = local_path.stat().st_size
        mtime = local_path.stat().st_mtime

        if file_size == 0:
            resp = self._request(
                "PATCH",
                f"{DRIVE_UPLOAD_BASE}/files/{file_id}",
                params={"uploadType": "media", "fields": FILE_FIELDS},
                data=b"",
                headers={"Content-Type": resolved_mime},
                expected_statuses=(200, 201),
            )
            if progress_cb:
                progress_cb(0, 0)
            return DriveFile.from_api(resp.json())

        init_resp = self._request(
            "PATCH",
            f"{DRIVE_UPLOAD_BASE}/files/{file_id}",
            params={"uploadType": "resumable", "fields": FILE_FIELDS},
            json_body={"modifiedTime": format_rfc3339(mtime)},
            headers={
                "X-Upload-Content-Type": resolved_mime,
                "X-Upload-Content-Length": str(file_size),
            },
            expected_statuses=(200, 201),
        )
        upload_url = init_resp.headers.get("Location")
        if not upload_url:
            raise DriveAPIError("Google Drive no devolvió URL para actualización reanudable.")

        return self._upload_chunks(upload_url, local_path, file_size, resolved_mime, progress_cb)

    def _upload_chunks(
        self,
        upload_url: str,
        local_path: Path,
        file_size: int,
        mime_type: str,
        progress_cb: Optional[Callable[[int, int], None]],
    ) -> DriveFile:
        offset = 0
        with local_path.open("rb") as fh:
            while offset < file_size:
                fh.seek(offset)
                chunk = fh.read(UPLOAD_CHUNK_SIZE)
                if not chunk:
                    break
                end = offset + len(chunk) - 1
                resp = self._request(
                    "PUT",
                    upload_url,
                    data=chunk,
                    headers={
                        "Content-Type": mime_type,
                        "Content-Length": str(len(chunk)),
                        "Content-Range": f"bytes {offset}-{end}/{file_size}",
                    },
                    expected_statuses=(200, 201, 308),
                )
                offset += len(chunk)
                if progress_cb:
                    progress_cb(offset, file_size)
                if resp.status_code in (200, 201):
                    return DriveFile.from_api(resp.json())
        raise DriveAPIError(f"Subida incompleta para {local_path.name}")

    def update_file_metadata(
        self,
        file_id: str,
        *,
        name: Optional[str] = None,
        add_parents: Optional[str] = None,
        remove_parents: Optional[str] = None,
        trashed: Optional[bool] = None,
    ) -> DriveFile:
        params: dict[str, Any] = {"fields": FILE_FIELDS}
        if add_parents:
            params["addParents"] = add_parents
        if remove_parents:
            params["removeParents"] = remove_parents

        body: dict[str, Any] = {}
        if name is not None:
            body["name"] = name
        if trashed is not None:
            body["trashed"] = trashed

        resp = self._request(
            "PATCH",
            f"{DRIVE_API_BASE}/files/{file_id}",
            params=params,
            json_body=body,
        )
        return DriveFile.from_api(resp.json())

    def trash_file(self, file_id: str) -> None:
        try:
            self.update_file_metadata(file_id, trashed=True)
        except DriveAPIError as exc:
            if exc.status_code == 404:
                return
            raise

    def get_start_page_token(self) -> str:
        resp = self._request(
            "GET",
            f"{DRIVE_API_BASE}/changes/startPageToken",
            params={"spaces": "drive"},
        )
        return str(resp.json()["startPageToken"])

    def list_changes(self, page_token: str) -> tuple[list[DriveChange], str]:
        """Obtiene todos los cambios acumulados desde page_token."""
        changes: list[DriveChange] = []
        current_token = page_token
        new_start_token = page_token

        while current_token:
            resp = self._request(
                "GET",
                f"{DRIVE_API_BASE}/changes",
                params={
                    "pageToken": current_token,
                    "spaces": "drive",
                    "pageSize": 1000,
                    "includeRemoved": "true",
                    "fields": f"nextPageToken,newStartPageToken,changes(fileId,removed,file({FILE_FIELDS}))",
                },
            )
            payload = resp.json()
            for raw in payload.get("changes") or []:
                file_obj = DriveFile.from_api(raw["file"]) if raw.get("file") else None
                changes.append(
                    DriveChange(
                        file_id=str(raw.get("fileId", "")),
                        removed=bool(raw.get("removed", False)),
                        file=file_obj,
                    )
                )
            if payload.get("newStartPageToken"):
                new_start_token = str(payload["newStartPageToken"])
            current_token = payload.get("nextPageToken") or ""

        return changes, new_start_token
