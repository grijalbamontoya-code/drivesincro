"""Pruebas unitarias de StateDB, configuración, OAuth y Google Docs."""

from __future__ import annotations

import json
import time
from pathlib import Path

import pytest

from drivesincro.auth import (
    AuthError,
    OAuthManager,
    TokenData,
    import_credentials_file,
    parse_credentials_json,
    save_user_credentials,
)
from drivesincro.config import AppConfig
from drivesincro.google_docs import (
    is_google_workspace_mime,
    read_shortcut_url,
    write_shortcut_file,
)
from drivesincro.state import FileRecord, StateDB


def test_state_db_crud_and_subtree_rename(tmp_path: Path) -> None:
    db = StateDB(tmp_path / "state.db")
    try:
        db.set_meta("start_page_token", "42")
        assert db.get_meta("start_page_token") == "42"

        folder = FileRecord(
            drive_id="f1",
            parent_id="root",
            rel_path="Proyectos",
            name="Proyectos",
            mime_type="application/vnd.google-apps.folder",
            md5_checksum="",
            remote_mtime=100.0,
            local_mtime=100.0,
            local_size=0,
            is_folder=True,
            is_shortcut=False,
            last_synced_at=time.time(),
        )
        doc = FileRecord(
            drive_id="d1",
            parent_id="f1",
            rel_path="Proyectos/plan.txt",
            name="plan.txt",
            mime_type="text/plain",
            md5_checksum="abc123",
            remote_mtime=101.0,
            local_mtime=101.0,
            local_size=12,
            is_folder=False,
            is_shortcut=False,
            last_synced_at=time.time(),
        )
        db.upsert_file(folder)
        db.upsert_file(doc)
        assert db.count_files() == (1, 1)

        db.update_subtree_prefix("Proyectos", "Trabajo/Proyectos")
        updated_doc = db.get_by_id("d1")
        assert updated_doc is not None
        assert updated_doc.rel_path == "Trabajo/Proyectos/plan.txt"

        entry = db.add_activity("upload", "Trabajo/Proyectos/plan.txt", "Subido")
        assert entry.id > 0
        recent = db.get_recent_activity(10)
        assert len(recent) == 1
        assert recent[0].action == "upload"
    finally:
        db.close()


def test_config_roundtrip(tmp_path: Path) -> None:
    cfg_path = tmp_path / "config.json"
    cfg = AppConfig(
        sync_dir=str(tmp_path / "MiDrive"),
        docs_mode="export",
        poll_interval=30,
        conflict_policy="keep_both",
        setup_completed=True,
    )
    cfg.save(cfg_path)
    loaded = AppConfig.load(cfg_path)
    assert loaded.sync_dir == str(tmp_path / "MiDrive")
    assert loaded.docs_mode == "export"
    assert loaded.poll_interval == 30
    assert loaded.setup_completed is True


def test_credentials_import_and_validation(tmp_path: Path) -> None:
    src = tmp_path / "raw_creds.json"
    src.write_text(
        json.dumps(
            {
                "installed": {
                    "client_id": "123-abc.apps.googleusercontent.com",
                    "client_secret": "GOCSPX-secret",
                }
            }
        ),
        encoding="utf-8",
    )
    dest = tmp_path / "saved_creds.json"
    cfg = import_credentials_file(src, target=dest)
    assert cfg.client_id == "123-abc.apps.googleusercontent.com"
    assert dest.is_file()
    parsed = parse_credentials_json(dest)
    assert parsed.client_secret == "GOCSPX-secret"

    bad = tmp_path / "bad.json"
    bad.write_text("{}", encoding="utf-8")
    with pytest.raises(AuthError):
        parse_credentials_json(bad)


def test_oauth_manager_token_persistence(tmp_path: Path) -> None:
    creds = save_user_credentials("cid", "csec", target=tmp_path / "credentials.json")
    tok_path = tmp_path / "token.json"
    tok = TokenData(
        access_token="access-xyz",
        refresh_token="refresh-xyz",
        expires_at=time.time() + 3600,
    )
    tok_path.write_text(json.dumps(tok.to_dict()), encoding="utf-8")

    mgr = OAuthManager(credentials_path=creds, token_path=tok_path)
    assert mgr.has_credentials() is True
    assert mgr.is_authenticated() is True
    assert mgr.get_valid_access_token() == "access-xyz"


def test_google_docs_shortcut_roundtrip(tmp_path: Path) -> None:
    assert is_google_workspace_mime("application/vnd.google-apps.document") is True
    assert is_google_workspace_mime("application/pdf") is False

    gdoc = tmp_path / "Presupuesto.gdoc"
    write_shortcut_file(
        gdoc,
        file_id="doc123",
        mime_type="application/vnd.google-apps.document",
        email="usuario@gmail.com",
    )
    url = read_shortcut_url(gdoc)
    assert url == "https://docs.google.com/document/d/doc123/edit"
