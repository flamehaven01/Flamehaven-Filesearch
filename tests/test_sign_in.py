"""
Who counts as an administrator, and what happens when a key, the key database
or the encryption key is wrong.
"""

import sqlite3

import jwt
import pytest
from cryptography.fernet import Fernet

import flamehaven_filesearch.auth as auth_module
from flamehaven_filesearch.auth import (
    APIKeyManager,
    OIDCIAMProvider,
    bootstrap_api_key,
    default_db_path,
)
from flamehaven_filesearch.config import Config
from flamehaven_filesearch.encryption import EncryptionService
from flamehaven_filesearch.oauth import OAuthTokenInfo, oauth_permissions

SECRET = "a-shared-secret-that-is-long-enough-for-hs256"


@pytest.fixture
def manager(tmp_path, monkeypatch):
    manager = APIKeyManager(db_path=str(tmp_path / "keys.db"))
    monkeypatch.setattr(auth_module, "_key_manager", manager)
    return manager


class TestAdministrators:
    def test_role_name_is_compared_without_case(self, monkeypatch):
        monkeypatch.setenv("OAUTH_REQUIRED_ROLES", "SearchOps, Admins")
        info = OAuthTokenInfo("u", ["searchops"], [], None, None, {})
        assert oauth_permissions(info, Config.from_env()) == ["admin"]
        info = OAuthTokenInfo("u", ["ADMINS"], [], None, None, {})
        assert oauth_permissions(info, Config.from_env()) == ["admin"]

    def test_empty_role_list_gives_nobody_admin(self, monkeypatch):
        monkeypatch.setenv("OAUTH_REQUIRED_ROLES", "")
        info = OAuthTokenInfo("u", ["reader"], [], None, None, {})
        assert oauth_permissions(info, Config.from_env()) == []

    def test_oidc_token_without_admin_role_is_refused(self):
        provider = OIDCIAMProvider(SECRET, None, None)
        plain = jwt.encode({"sub": "alice"}, SECRET, algorithm="HS256")
        reader = jwt.encode(
            {"sub": "bob", "roles": ["reader"]}, SECRET, algorithm="HS256"
        )
        admin = jwt.encode({"sub": "eve", "roles": "Admin"}, SECRET, algorithm="HS256")
        assert provider.validate_admin_token(plain) is None
        assert provider.validate_admin_token(reader) is None
        assert provider.validate_admin_token(admin) == "eve"


class TestConfiguredKey:
    def test_replaced_key_stops_working(self, manager):
        bootstrap_api_key("sk_live_first_key_00000001")
        own_id, own_key = manager.generate_key("admin", "other")
        bootstrap_api_key("sk_live_second_key_0000002")
        assert manager.validate_key("sk_live_first_key_00000001") is None
        assert manager.validate_key("sk_live_second_key_0000002") is not None
        assert manager.validate_key(own_key).id == own_id

    def test_id_does_not_show_a_part_of_the_key(self, manager):
        bootstrap_api_key("sk_live_abcdefghSECRETXY")
        info = manager.validate_key("sk_live_abcdefghSECRETXY")
        assert "SECRETXY" not in info.id

    def test_revoked_key_stays_revoked_after_a_restart(self, manager):
        key = "sk_live_leaked_key_0000001"
        bootstrap_api_key(key)
        manager.revoke_key(manager.validate_key(key).id)
        bootstrap_api_key(key)
        assert manager.validate_key(key) is None

    def test_key_without_the_usual_prefix_works(self, manager, monkeypatch):
        from flamehaven_filesearch import api

        monkeypatch.setenv("FAS_API_KEY", "my-own-long-secret-value")
        api.initialize_services(force=True)
        assert manager.validate_key("my-own-long-secret-value") is not None


class TestKeyDatabase:
    def test_valid_key_works_while_the_database_is_locked(self, manager):
        _, key = manager.generate_key("u", "k")
        lock = sqlite3.connect(manager.db_path, isolation_level=None)
        lock.execute("BEGIN IMMEDIATE")
        try:
            assert manager.validate_key(key) is not None
        finally:
            lock.execute("ROLLBACK")
            lock.close()

    def test_unreadable_database_is_not_a_wrong_key(self, client, key_manager):
        with sqlite3.connect(key_manager.db_path) as conn:
            conn.execute("ALTER TABLE api_keys RENAME TO gone")
        assert client.get("/api/stores").status_code == 503

    def test_installed_package_does_not_write_into_site_packages(
        self, tmp_path, monkeypatch
    ):
        monkeypatch.chdir(tmp_path)
        installed = tmp_path / "site-packages"
        (installed / "data").mkdir(parents=True)
        assert default_db_path(installed) == str(tmp_path / "data" / "flamehaven.db")
        # A database from an earlier version is still found
        (installed / "data" / "flamehaven.db").write_bytes(b"")
        assert default_db_path(installed) == str(installed / "data" / "flamehaven.db")

    def test_source_checkout_keeps_its_data_folder(self, tmp_path):
        (tmp_path / "pyproject.toml").write_text("")
        assert default_db_path(tmp_path) == str(tmp_path / "data" / "flamehaven.db")


class TestEncryptionKey:
    def test_malformed_key_is_an_error(self):
        with pytest.raises(ValueError, match="FLAMEHAVEN_ENC_KEY"):
            EncryptionService("not-a-fernet-key")

    def test_changed_key_gives_no_permissions(self, client, manager, monkeypatch):
        first = EncryptionService(Fernet.generate_key().decode())
        second = EncryptionService(Fernet.generate_key().decode())
        monkeypatch.setattr(auth_module, "encryption_service", first)
        _, key = manager.generate_key("u", "k")
        monkeypatch.setattr(auth_module, "encryption_service", second)
        assert manager.validate_key(key).permissions == []
        headers = {"Authorization": f"Bearer {key}"}
        resp = client.post("/api/search", json={"query": "x"}, headers=headers)
        assert resp.status_code == 403
