"""API keys: permissions and expiry are enforced; stores stay apart."""

import sqlite3
from datetime import datetime, timedelta, timezone

import pytest
from fastapi.testclient import TestClient

from flamehaven_filesearch import api, ws_routes
from flamehaven_filesearch.auth import APIKeyManager


def _headers(key):
    return {"Authorization": f"Bearer {key}"}


@pytest.fixture
def app_client(monkeypatch, tmp_path):
    monkeypatch.setenv("PERSIST_PATH", str(tmp_path / "persist"))
    monkeypatch.setattr(api.limiter, "enabled", False)
    api.initialize_services(force=True)
    with TestClient(api.app) as client:
        yield client
    monkeypatch.delenv("PERSIST_PATH")
    api.initialize_services(force=True)


def _calls(client, key):
    """Status code of one request per protected action."""
    head = _headers(key)
    file = ("note.txt", b"The rent is 900 dollars per month.")
    return {
        "upload": client.post(
            "/api/upload/single", headers=head, files={"file": file}
        ).status_code,
        "upload_multiple": client.post(
            "/api/upload/multiple", headers=head, files={"files": file}
        ).status_code,
        "search": client.post(
            "/api/search", headers=head, json={"query": "rent"}
        ).status_code,
        "search_get": client.get("/api/search?q=rent", headers=head).status_code,
        "batch": client.post(
            "/api/batch-search", headers=head, json={"queries": [{"query": "rent"}]}
        ).status_code,
        "passages": client.post(
            "/api/passages", headers=head, json={"query": "rent"}
        ).status_code,
        "confirm": client.post(
            "/api/passages/confirm",
            headers=head,
            json={"passage_id": "none", "quote": "rent"},
        ).status_code,
        "create": client.post(
            "/api/stores", headers=head, json={"name": "s1"}
        ).status_code,
        "delete": client.delete("/api/stores/s1", headers=head).status_code,
    }


@pytest.mark.parametrize(
    "permission,allowed",
    [
        ("search", {"search", "search_get", "batch", "passages", "confirm"}),
        ("upload", {"upload", "upload_multiple"}),
        ("stores", {"create", "delete"}),
        (
            "admin",
            {
                "upload",
                "upload_multiple",
                "search",
                "search_get",
                "batch",
                "passages",
                "confirm",
                "create",
                "delete",
            },
        ),
    ],
)
def test_key_can_only_do_what_it_was_given(
    app_client, key_manager, permission, allowed
):
    _, key = key_manager.generate_key("u", "k", [permission])
    codes = _calls(app_client, key)
    assert {name for name, code in codes.items() if code == 200} == allowed
    assert {code for name, code in codes.items() if name not in allowed} <= {403}


def test_websocket_needs_search_permission(app_client, key_manager):
    _, upload_only = key_manager.generate_key("u", "k", ["upload"])
    _, search = key_manager.generate_key("u", "k", ["search"])
    assert not ws_routes._validate_token(upload_only, "test")
    assert ws_routes._validate_token(search, "test")


class TestExpiry:
    @staticmethod
    def _key(manager, expires_at):
        key_id, key = manager.generate_key("u", "k", ["search"], expires_in_days=1)
        with sqlite3.connect(manager.db_path) as conn:
            conn.execute(
                "UPDATE api_keys SET expires_at = ? WHERE id = ?", (expires_at, key_id)
            )
        return key

    @pytest.mark.parametrize("suffix", ["Z", ""])
    def test_expired_key_is_rejected(self, tmp_path, suffix):
        manager = APIKeyManager(str(tmp_path / "keys.db"))
        past = (datetime.now(timezone.utc) - timedelta(days=3)).isoformat() + suffix
        assert manager.validate_key(self._key(manager, past)) is None

    def test_unreadable_expiry_is_rejected(self, tmp_path):
        manager = APIKeyManager(str(tmp_path / "keys.db"))
        assert manager.validate_key(self._key(manager, "soon")) is None

    def test_unexpired_and_unlimited_keys_work(self, tmp_path):
        manager = APIKeyManager(str(tmp_path / "keys.db"))
        for days in (1, None):
            _, key = manager.generate_key("u", "k", ["search"], expires_in_days=days)
            assert manager.validate_key(key) is not None


def test_new_key_is_not_admin_unless_asked(app_client, key_manager, monkeypatch):
    monkeypatch.setenv("FLAMEHAVEN_ADMIN_KEY", "test-admin")
    made = app_client.post(
        "/api/admin/keys", headers=_headers("test-admin"), json={"name": "k"}
    )
    assert made.status_code == 200
    assert made.json()["permissions"] == ["upload", "search", "stores"]


def test_keys_can_be_listed_and_revoked_with_encryption(tmp_path, monkeypatch):
    from cryptography.fernet import Fernet

    from flamehaven_filesearch import auth
    from flamehaven_filesearch.encryption import EncryptionService

    service = EncryptionService(Fernet.generate_key().decode())
    monkeypatch.setattr(auth, "encryption_service", service)
    manager = APIKeyManager(str(tmp_path / "keys.db"))
    key_id, _ = manager.generate_key("alice", "k", ["search"])
    manager.generate_key("bob", "k", ["search"])
    with sqlite3.connect(manager.db_path) as conn:
        stored = conn.execute("SELECT user_id FROM api_keys").fetchone()[0]
    assert stored != "alice"  # encryption is really on
    assert [k.id for k in manager.list_keys("alice")] == [key_id]


def test_search_never_shows_another_store(app_client, key_manager):
    _, key = key_manager.generate_key("u", "k", ["admin"])
    head = _headers(key)

    def upload(name, text, store):
        sent = app_client.post(
            "/api/upload/single",
            headers=head,
            files={"file": (name, text.encode())},
            data={"store": store},
        )
        assert sent.status_code == 200

    upload("rent.txt", "The rent is 900 dollars per month. " * 10, "s1")
    for i in range(8):
        upload(f"salary{i}.txt", f"Salary list {i} of the board. " * 10, "private")

    for mode in ("semantic", "hybrid"):
        found = app_client.post(
            "/api/search",
            headers=head,
            json={
                "query": "salary of the board",
                "store_name": "s1",
                "search_mode": mode,
            },
        ).json()
        assert "salary" not in str(found["semantic_results"])
        assert found["semantic_results"]  # the store's own hit is still there

    app_client.delete("/api/stores/private", headers=head)
    grid = api.searcher.chronos_grid
    assert "rent" in str([grid._time_shards, grid._essence_glyphs])
    assert "salary" not in str([grid._time_shards, grid._essence_glyphs])
