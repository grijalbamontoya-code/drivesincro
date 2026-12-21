"""Pruebas exhaustivas de sincronización bidireccional con un servidor Google Drive simulado."""

from __future__ import annotations

import hashlib
import time
from pathlib import Path
from typing import Optional

import pytest

from drivesincro.config import AppConfig
from drivesincro.constants import (
    CONFLICT_KEEP_BOTH,
    DOCS_MODE_EXPORT,
    DOCS_MODE_SHORTCUT,
    FOLDER_MIME,
)
from drivesincro.drive_api import AccountInfo, DriveChange, DriveFile
from drivesincro.state import StateDB
from drivesincro.sync_engine import SyncEngine
from drivesincro.watcher import LocalEvent


class FakeDriveAPI:
    """Simulación en memoria fiel de Google Drive API v3 (archivos, carpetas, export y Changes API)."""

    def __init__(self) -> None:
        self.root_id = "root_real_id"
        self._seq = 0
        self.files: dict[str, DriveFile] = {}
        self.contents: dict[str, bytes] = {}
        self.change_log: list[DriveChange] = []

    def _next_id(self) -> str:
        self._seq += 1
        return f"id_{self._seq}"

    def _record_change(self, file_id: str, removed: bool = False) -> None:
        df = self.files.get(file_id)
        cloned = DriveFile(**df.__dict__) if df else None
        self.change_log.append(DriveChange(file_id=file_id, removed=removed, file=cloned))

    def seed_folder(self, name: str, parent_id: Optional[str] = None) -> DriveFile:
        fid = self._next_id()
        now = time.time()
        df = DriveFile(
            id=fid,
            name=name,
            mime_type=FOLDER_MIME,
            parents=[parent_id or self.root_id],
            modified_time=now,
            created_time=now,
        )
        self.files[fid] = df
        self._record_change(fid)
        return df

    def seed_file(
        self,
        name: str,
        content: bytes,
        parent_id: Optional[str] = None,
        mime_type: str = "text/plain",
    ) -> DriveFile:
        fid = self._next_id()
        now = time.time()
        md5 = "" if mime_type.startswith("application/vnd.google-apps.") else hashlib.md5(content).hexdigest()
        df = DriveFile(
            id=fid,
            name=name,
            mime_type=mime_type,
            parents=[parent_id or self.root_id],
            md5_checksum=md5,
            modified_time=now,
            created_time=now,
            size=len(content),
        )
        self.files[fid] = df
        self.contents[fid] = content
        self._record_change(fid)
        return df

    def remote_edit(self, file_id: str, new_content: bytes) -> DriveFile:
        df = self.files[file_id]
        self.contents[file_id] = new_content
        if not df.mime_type.startswith("application/vnd.google-apps."):
            df.md5_checksum = hashlib.md5(new_content).hexdigest()
        df.size = len(new_content)
        df.modified_time = time.time() + 10.0
        self._record_change(file_id)
        return df

    def remote_rename_move(self, file_id: str, new_name: str, new_parent_id: Optional[str] = None) -> DriveFile:
        df = self.files[file_id]
        df.name = new_name
        if new_parent_id:
            df.parents = [new_parent_id]
        df.modified_time = time.time() + 10.0
        self._record_change(file_id)
        return df

    def remote_trash(self, file_id: str) -> None:
        df = self.files[file_id]
        df.trashed = True
        self._record_change(file_id)

    # --- Interfaz DriveAPIClient ---

    def get_about(self) -> AccountInfo:
        used = sum(len(b) for b in self.contents.values())
        return AccountInfo(
            email="test@gmail.com",
            display_name="Usuario Prueba",
            storage_used=used,
            storage_limit=15 * 1024**3,
            root_id=self.root_id,
        )

    def list_all_my_drive_items(self) -> list[DriveFile]:
        return [DriveFile(**df.__dict__) for df in self.files.values() if not df.trashed]

    def get_file(self, file_id: str) -> Optional[DriveFile]:
        df = self.files.get(file_id)
        return DriveFile(**df.__dict__) if df else None

    def create_folder(self, name: str, parent_id: str) -> DriveFile:
        return self.seed_folder(name, parent_id)

    def download_file(self, file_id: str, dest_path: Path, progress_cb=None) -> None:
        dest_path.parent.mkdir(parents=True, exist_ok=True)
        dest_path.write_bytes(self.contents[file_id])

    def export_google_doc(self, file_id: str, export_mime: str, dest_path: Path) -> None:
        dest_path.parent.mkdir(parents=True, exist_ok=True)
        dest_path.write_bytes(b"EXPORTED:" + self.contents.get(file_id, b""))

    def upload_new_file(self, local_path: Path, name: str, parent_id: str, mime_type=None, progress_cb=None) -> DriveFile:
        return self.seed_file(name, local_path.read_bytes(), parent_id=parent_id, mime_type=mime_type or "text/plain")

    def update_file_content(self, file_id: str, local_path: Path, mime_type=None, progress_cb=None) -> DriveFile:
        return self.remote_edit(file_id, local_path.read_bytes())

    def update_file_metadata(
        self,
        file_id: str,
        *,
        name: Optional[str] = None,
        add_parents: Optional[str] = None,
        remove_parents: Optional[str] = None,
        trashed: Optional[bool] = None,
    ) -> DriveFile:
        df = self.files[file_id]
        if name is not None:
            df.name = name
        if add_parents:
            df.parents = [add_parents]
        if trashed is not None:
            df.trashed = trashed
        df.modified_time = time.time() + 5.0
        self._record_change(file_id)
        return DriveFile(**df.__dict__)

    def trash_file(self, file_id: str) -> None:
        if file_id in self.files:
            self.remote_trash(file_id)

    def get_start_page_token(self) -> str:
        return str(len(self.change_log))

    def list_changes(self, page_token: str) -> tuple[list[DriveChange], str]:
        idx = int(page_token)
        return self.change_log[idx:], str(len(self.change_log))


def _make_engine(
    tmp_path: Path,
    api: FakeDriveAPI,
    docs_mode: str = DOCS_MODE_SHORTCUT,
) -> tuple[SyncEngine, Path, StateDB]:
    sync_dir = tmp_path / "GoogleDrive"
    sync_dir.mkdir(parents=True, exist_ok=True)
    cfg = AppConfig(
        sync_dir=str(sync_dir),
        docs_mode=docs_mode,
        conflict_policy=CONFLICT_KEEP_BOTH,
        notifications=False,
    )
    db = StateDB(tmp_path / "state.db")
    engine = SyncEngine(config=cfg, api=api, state=db)  # type: ignore[arg-type]
    return engine, sync_dir, db


def test_initial_full_download_preserves_hierarchy_and_gdocs(tmp_path: Path) -> None:
    api = FakeDriveAPI()
    f_work = api.seed_folder("Trabajo")
    f_sub = api.seed_folder("2026", parent_id=f_work.id)
    api.seed_file("contrato.pdf", b"%PDF-1.4 hola", parent_id=f_sub.id, mime_type="application/pdf")
    api.seed_file(
        "Notas",
        b"",
        parent_id=f_work.id,
        mime_type="application/vnd.google-apps.document",
    )

    engine, sync_dir, db = _make_engine(tmp_path, api, docs_mode=DOCS_MODE_SHORTCUT)
    try:
        engine.full_reconcile()

        pdf = sync_dir / "Trabajo" / "2026" / "contrato.pdf"
        gdoc = sync_dir / "Trabajo" / "Notas.gdoc"
        assert pdf.is_file()
        assert pdf.read_bytes() == b"%PDF-1.4 hola"
        assert gdoc.is_file()
        assert "docs.google.com/document/d/" in gdoc.read_text(encoding="utf-8")
        assert db.count_files() == (2, 2)
    finally:
        db.close()


def test_google_docs_export_mode(tmp_path: Path) -> None:
    api = FakeDriveAPI()
    api.seed_file(
        "Presupuesto",
        b"sheet-data",
        mime_type="application/vnd.google-apps.spreadsheet",
    )

    engine, sync_dir, db = _make_engine(tmp_path, api, docs_mode=DOCS_MODE_EXPORT)
    try:
        engine.full_reconcile()
        xlsx = sync_dir / "Presupuesto.xlsx"
        assert xlsx.is_file()
        assert xlsx.read_bytes() == b"EXPORTED:sheet-data"
    finally:
        db.close()


def test_bidirectional_local_create_edit_move_delete(tmp_path: Path) -> None:
    api = FakeDriveAPI()
    engine, sync_dir, db = _make_engine(tmp_path, api)
    try:
        engine.full_reconcile()

        # 1. Crear carpeta + archivo local -> debe subirse a Drive
        sub = sync_dir / "Facturas"
        sub.mkdir()
        f1 = sub / "enero.txt"
        f1.write_text("monto: 100", encoding="utf-8")
        engine.handle_local_event(LocalEvent(kind="upsert", rel_path="Facturas", is_dir=True))

        rec = db.get_by_path("Facturas/enero.txt")
        assert rec is not None
        assert api.contents[rec.drive_id] == b"monto: 100"

        # 2. Editar localmente -> actualiza el mismo file_id en Drive
        f1.write_text("monto: 250 actualizado", encoding="utf-8")
        engine.handle_local_event(LocalEvent(kind="upsert", rel_path="Facturas/enero.txt"))
        assert api.contents[rec.drive_id] == b"monto: 250 actualizado"

        # 3. Renombrar/mover localmente -> actualiza metadata en Drive sin duplicar ID
        f2 = sync_dir / "enero_final.txt"
        f1.rename(f2)
        engine.handle_local_event(
            LocalEvent(kind="move", rel_path="enero_final.txt", src_rel_path="Facturas/enero.txt")
        )
        assert api.files[rec.drive_id].name == "enero_final.txt"
        assert api.files[rec.drive_id].parents == [api.root_id]
        assert db.get_by_path("enero_final.txt") is not None
        assert db.get_by_path("Facturas/enero.txt") is None

        # 4. Borrar localmente -> envía a papelera en Drive
        f2.unlink()
        engine.handle_local_event(LocalEvent(kind="delete", rel_path="enero_final.txt"))
        assert api.files[rec.drive_id].trashed is True
        assert db.get_by_id(rec.drive_id) is None
    finally:
        db.close()


def test_remote_changes_polling_create_edit_rename_and_trash(tmp_path: Path) -> None:
    api = FakeDriveAPI()
    engine, sync_dir, db = _make_engine(tmp_path, api)
    try:
        engine.full_reconcile()

        # 1. Se sube un archivo nuevo en la nube -> baja al disco local
        rem_f = api.seed_file("informe.txt", b"version 1")
        engine.poll_remote_changes()
        local_f = sync_dir / "informe.txt"
        assert local_f.read_bytes() == b"version 1"

        # 2. Se edita en la nube -> se actualiza en el disco local
        api.remote_edit(rem_f.id, b"version 2 desde la nube")
        engine.poll_remote_changes()
        assert local_f.read_bytes() == b"version 2 desde la nube"

        # 3. Se mueve a una subcarpeta y se renombra en la nube -> se mueve localmente
        carp = api.seed_folder("Archivados")
        api.remote_rename_move(rem_f.id, "informe_2026.txt", new_parent_id=carp.id)
        engine.poll_remote_changes()
        moved_local = sync_dir / "Archivados" / "informe_2026.txt"
        assert not local_f.exists()
        assert moved_local.read_bytes() == b"version 2 desde la nube"

        # 4. Se envía a papelera en la nube -> desaparece de la carpeta local (va a Papelera)
        api.remote_trash(rem_f.id)
        engine.poll_remote_changes()
        assert not moved_local.exists()
        assert db.get_by_id(rem_f.id) is None
    finally:
        db.close()


def test_simultaneous_conflict_creates_conflict_copy_without_data_loss(tmp_path: Path) -> None:
    api = FakeDriveAPI()
    rem = api.seed_file("documento.txt", b"contenido original")

    engine, sync_dir, db = _make_engine(tmp_path, api)
    try:
        engine.full_reconcile()
        local_doc = sync_dir / "documento.txt"
        assert local_doc.read_bytes() == b"contenido original"

        # Ambos lados editan antes de sincronizar
        local_doc.write_bytes(b"edicion local del usuario")
        api.remote_edit(rem.id, b"edicion remota en otro PC")

        engine.poll_remote_changes()

        # El archivo original queda con la versión remota, y la edición local se preserva en copia de conflicto
        assert local_doc.read_bytes() == b"edicion remota en otro PC"
        conflict_copies = list(sync_dir.glob("documento (conflicto *).txt"))
        assert len(conflict_copies) == 1
        assert conflict_copies[0].read_bytes() == b"edicion local del usuario"

        # Además la copia de conflicto fue subida a Google Drive para que también esté respaldada
        remote_names = {f.name for f in api.files.values() if not f.trashed}
        assert conflict_copies[0].name in remote_names
    finally:
        db.close()


def test_duplicate_drive_filenames_are_disambiguated(tmp_path: Path) -> None:
    api = FakeDriveAPI()
    api.seed_file("foto.jpg", b"imagen-uno")
    api.seed_file("foto.jpg", b"imagen-dos")

    engine, sync_dir, db = _make_engine(tmp_path, api)
    try:
        engine.full_reconcile()
        p1 = sync_dir / "foto.jpg"
        p2 = sync_dir / "foto (2).jpg"
        assert p1.is_file()
        assert p2.is_file()
        assert {p1.read_bytes(), p2.read_bytes()} == {b"imagen-uno", b"imagen-dos"}
    finally:
        db.close()
