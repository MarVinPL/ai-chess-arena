"""GET /api/storage must not write to disk or fail on a read-only release (#891)."""
from pathlib import Path
from unittest import mock

import pytest

import league
import model_store
import web_panel_read_api


class Handler:
    def __init__(self):
        self.sent = None

    def send_json(self, data, status=200):
        self.sent = (status, data)


@pytest.fixture
def store(tmp_path, monkeypatch):
    directory = tmp_path / "release" / "managed-models"
    directory.parent.mkdir()
    monkeypatch.setattr(league, "MODEL_DIR", directory)
    monkeypatch.setattr(model_store, "MANAGED_DIR", directory)
    return directory


def read_storage():
    handler = Handler()
    web_panel_read_api.dispatch_panel_read(
        handler, "/api/storage", "/api/storage", "admin", DB="", lock=None, state=dict,
        get_live=dict, search_hf_models=None, _read_tournament_events=None,
        _event_journal=None, tournament_preflight=None)
    return handler.sent


def test_missing_directory_in_read_only_release_is_an_empty_store(store):
    # Root ignores file modes, so the read-only file system is simulated.
    with mock.patch.object(Path, "mkdir", side_effect=OSError(30, "Read-only file system")):
        status, data = read_storage()
    assert status == 200
    assert data["managed_models"] == [] and data["models"] == []
    assert data["managed_directory"] == str(store)
    assert data["managed_free_bytes"] > 0 and data["free_bytes"] > 0
    assert not store.exists()


def test_only_gguf_files_are_listed_in_name_order(store):
    store.mkdir()
    (store / "b.gguf").write_bytes(b"12")
    (store / "a.gguf").write_bytes(b"1")
    (store / "c.gguf.part").write_bytes(b"1")
    (store / "dir.gguf").mkdir()
    status, data = read_storage()
    assert status == 200
    assert data["managed_models"] == [
        {"filename": "a.gguf", "size_bytes": 1}, {"filename": "b.gguf", "size_bytes": 2}]
    assert [item["managed_copy"] for item in data["models"]] == [True, True]


def test_unreadable_directory_is_reported_and_not_shown_as_empty(store, capsys):
    store.mkdir()
    with mock.patch.object(league.os, "scandir", side_effect=PermissionError(13, "denied", str(store))):
        status, data = read_storage()
    assert status == 503
    assert data == {"error": "Magazyn modeli jest niedostępny."}
    assert "denied" in capsys.readouterr().out
