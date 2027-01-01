"""1.12.1: a key does what it was given out for, and /metrics is closed by default."""

import json
import logging
import sqlite3
import threading
from http.client import HTTPConnection
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import jwt
import pytest
from fastapi.testclient import TestClient

from flamehaven_filesearch import FlamehavenFileSearch, api, auth
from flamehaven_filesearch.auth import get_key_manager
from flamehaven_filesearch.config import Config

ADMIN = "admin_test_key_12345"
METRICS = ("/metrics", "/api/metrics", "/prometheus")
LEGACY = "FLAMEHAVEN_LEGACY_DOCUMENT_ACCESS"


def _bearer(key):
    return {"Authorization": f"Bearer {key}"}


def _key(*permissions):
    made = get_key_manager().generate_key("u", "k", permissions=list(permissions))
    return _bearer(made[1])


@pytest.fixture
def server(tmp_path, key_manager, monkeypatch):
    monkeypatch.setenv("FLAMEHAVEN_ADMIN_KEY", ADMIN)
    fs = FlamehavenFileSearch(config=Config(api_key=None), allow_offline=True)
    for store in ("s", "other"):
        path = tmp_path / "violins.txt"
        path.write_text("Violins are made of maple.", encoding="utf-8")
        assert fs.upload_file(str(path), store_name=store)["status"] == "success"
    monkeypatch.setattr(api, "searcher", fs)
    return TestClient(api.app)


def _uri(store="s"):
    return api.searcher.list_documents(store)["documents"][0]["uri"]


def _document_calls(server, headers, store="s"):
    """Status of: list, open, delete."""
    where = {"store": store, "uri": _uri(store)}
    return [
        server.request(method, address, params=where, headers=headers).status_code
        for method, address in (
            ("GET", "/api/documents"),
            ("GET", "/api/documents/text"),
            ("DELETE", "/api/documents"),
        )
    ]


# --------------------------------------------------------------- which key may what


def test_a_search_key_searches_and_nothing_else(server):
    key = _key("search")
    asked = {"query": "violins", "store_name": "s"}
    assert server.post("/api/search", json=asked, headers=key).json()["sources"]
    found = server.post("/api/passages", json=asked, headers=key).json()["passages"]
    assert "maple" in found[0]["text"]
    assert _document_calls(server, key) == [403, 403, 403]


def test_a_key_that_reads_stays_in_its_stores(server):
    key = _key("documents:read", "store:s")
    assert _document_calls(server, key, "s") == [200, 200, 403]
    assert _document_calls(server, key, "other") == [403, 403, 403]
    # the store that is checked is the store that is read
    twice = server.get("/api/documents?store=s&store=other", headers=key)
    assert twice.status_code == 403
    assert server.get("/api/documents", headers=key).status_code == 403  # default


def test_no_way_to_make_a_key_grants_documents_unasked(server):
    made = server.post(
        "/api/admin/keys", json={"name": "default"}, headers=_bearer(ADMIN)
    ).json()
    empty = server.post(
        "/api/admin/keys",
        json={"name": "empty", "permissions": []},
        headers=_bearer(ADMIN),
    ).json()
    auth.bootstrap_api_key("a-key-from-FAS_API_KEY")
    by_program = get_key_manager().generate_key("u", "k")[1]
    for key in (made["key"], empty["key"], "a-key-from-FAS_API_KEY", by_program):
        assert _document_calls(server, _bearer(key)) == [403, 403, 403]


def test_a_key_in_the_database_of_1_12_0_is_not_changed(server):
    key = _key("search", "stores")
    manager = get_key_manager()
    with sqlite3.connect(manager.db_path) as link:
        before = link.execute("SELECT id, permissions FROM api_keys").fetchall()
    auth.APIKeyManager(manager.db_path)  # as at the start of a server
    api.initialize_services(force=False)
    with sqlite3.connect(manager.db_path) as link:
        assert link.execute("SELECT id, permissions FROM api_keys").fetchall() == before
    assert _document_calls(server, key) == [403, 403, 403]


@pytest.mark.parametrize(
    "claims, expected",
    [
        ({"scope": "filesearch:search filesearch:stores"}, [403, 403, 403]),
        ({"scope": "filesearch:documents:read"}, [200, 200, 403]),
        ({"scope": "filesearch:documents:delete"}, [403, 403, 200]),
        # names that other programs use as well
        ({"scope": "documents:read documents:delete"}, [403, 403, 403]),
        ({"roles": ["documents:read"], "permissions": ["documents:delete"]}, [403] * 3),
    ],
)
def test_scopes_of_a_token(server, monkeypatch, claims, expected):
    secret = "a secret for this test, 32 bytes or more"
    monkeypatch.setenv("OAUTH_ENABLED", "1")
    monkeypatch.setenv("OAUTH_JWT_SECRET", secret)
    token = jwt.encode({"sub": "u", **claims}, secret, algorithm="HS256")
    assert _document_calls(server, _bearer(token)) == expected


# --------------------------------------------------------- the way of 1.12.0, if asked


@pytest.mark.parametrize("value", ["", "0", "false", "off", "no", "maybe"])
def test_the_old_way_stays_off(server, monkeypatch, value):
    monkeypatch.setenv(LEGACY, value)
    assert _document_calls(server, _key("search", "stores")) == [403, 403, 403]


def test_the_old_way_when_it_is_switched_on(server, monkeypatch, caplog):
    monkeypatch.setenv(LEGACY, "1")
    assert _document_calls(server, _key("search"))[:2] == [200, 200]
    assert _document_calls(server, _key("search")) == [200, 200, 403]
    assert _document_calls(server, _key("upload")) == [403, 403, 403]
    limited = _key("search", "stores", "store:s")
    assert _document_calls(server, limited, "other") == [403, 403, 403]
    assert _document_calls(server, limited, "s") == [200, 200, 200]
    api._warn_of_open_doors()
    assert LEGACY in caplog.text


# ------------------------------------------------------------------- the audit log


def _entries(caplog):
    return [
        json.loads(record.getMessage().removeprefix("AUDIT "))
        for record in caplog.records
        if record.name == "flamehaven_filesearch.audit"
    ]


def test_the_log_says_who_did_what_to_which_document(server, caplog):
    # a quiet server log; caplog puts the level back
    caplog.set_level(logging.ERROR)
    caplog.handler.setLevel(logging.NOTSET)
    uri = _uri()
    _document_calls(server, _key("search"))
    _document_calls(server, _key("documents:read", "documents:delete"))
    entries = _entries(caplog)
    assert [(e["action"], e["outcome"], e["granted_by"]) for e in entries] == [
        ("document.list", "refused", None),
        ("document.read", "refused", None),
        ("document.delete", "refused", None),
        ("document.read", "done", "documents:read"),
        ("document.delete", "done", "documents:delete"),
    ]
    for entry in entries:
        assert entry["uri"] == uri and entry["store"] == "s"
        assert entry["key_id"].startswith("key_") and entry["user_id"] == "u"
        assert entry["request_id"]


def test_the_log_has_refusals_for_a_store_and_what_the_old_way_allowed(
    server, caplog, monkeypatch
):
    _document_calls(server, _key("documents:read", "store:other"))
    assert {e["outcome"] for e in _entries(caplog)} == {"refused"}
    caplog.clear()
    monkeypatch.setenv(LEGACY, "1")
    _document_calls(server, _key("search"))
    assert _entries(caplog)[0]["granted_by"] == "search"


def test_the_log_has_deleted_stores_and_one_line_for_each_entry(server, caplog):
    assert server.delete("/api/stores/s", headers=_key("stores")).status_code == 200
    where = {"store": "x\nAUDIT {}", "uri": "a\nb"}
    server.get("/api/documents/text", params=where, headers=_key("admin"))
    deleted, failed = _entries(caplog)
    assert (deleted["action"], deleted["store"]) == ("store.delete", "s")
    assert (failed["outcome"], failed["uri"]) == ("failed", "a\nb")
    for record in caplog.records:
        if record.name == "flamehaven_filesearch.audit":
            assert "\n" not in record.getMessage()


# ------------------------------------------------------------------------ /metrics


def _local():
    """What a program on the computer of the server looks like to it."""
    return TestClient(
        api.app, base_url="http://127.0.0.1:8000", client=("127.0.0.1", 50000)
    )


@pytest.mark.parametrize("address", METRICS)
def test_metrics_need_an_admin_key_also_on_this_computer(server, monkeypatch, address):
    assert _local().get(address).status_code == 404
    monkeypatch.setenv("FLAMEHAVEN_METRICS_ENABLED", "1")
    assert _local().get(address).status_code == 403
    for key, expected in (
        (_key("search", "stores", "documents:read"), 403),
        (_bearer("wrong"), 403),
        (_key("admin"), 200),
        (_bearer(ADMIN), 200),  # the one that the documentation gives to Prometheus
        ({"X-API-Key": _key("admin")["Authorization"].split()[1]}, 200),
        ({"X-API-Key": _key("search")["Authorization"].split()[1]}, 403),
    ):
        assert _local().get(address, headers=key).status_code == expected


def test_scraping_with_the_admin_key_is_no_guessing(server, monkeypatch):
    monkeypatch.setenv("FLAMEHAVEN_METRICS_ENABLED", "1")
    monkeypatch.setenv("FAILED_KEYS_PER_MINUTE", "3")
    for _ in range(6):
        assert server.get("/prometheus", headers=_bearer(ADMIN)).status_code == 200
    assert server.get("/api/stores", headers=_key("search")).status_code == 200


@pytest.mark.parametrize("address", METRICS)
def test_metrics_for_this_computer_if_asked(server, monkeypatch, address):
    monkeypatch.setenv("FLAMEHAVEN_METRICS_LOCAL_ACCESS", "1")
    assert _local().get(address).status_code == 200
    assert server.get(address).status_code == 404
    for name in ("X-Forwarded-For", "X-Forwarded-Proto", "X-Real-IP", "Via"):
        assert _local().get(address, headers={name: "1.1 x"}).status_code == 404


@pytest.mark.parametrize("enabled, expected", [("0", 404), ("1", 403)])
def test_metrics_through_a_proxy_that_adds_no_header(
    server, monkeypatch, enabled, expected
):
    """nginx with only proxy_pass: the visitor looks like a program on this computer."""
    import uvicorn

    monkeypatch.setenv("FLAMEHAVEN_METRICS_ENABLED", enabled)
    config = uvicorn.Config(api.app, port=0, lifespan="off", log_config=None)
    real = uvicorn.Server(config)
    running = threading.Thread(target=real.run, daemon=True)
    running.start()
    while not real.started:
        assert running.is_alive()
        running.join(0.02)
    port = real.servers[0].sockets[0].getsockname()[1]

    class Proxy(BaseHTTPRequestHandler):
        def do_GET(self):
            link = HTTPConnection("127.0.0.1", port, timeout=10)
            link.request("GET", METRICS[METRICS.index(self.path)])
            answer = link.getresponse()
            body = answer.read()
            self.send_response(answer.status)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            link.close()

        def log_message(self, *args):
            pass

    proxy = ThreadingHTTPServer(("127.0.0.1", 0), Proxy)
    threading.Thread(target=proxy.serve_forever, daemon=True).start()
    try:
        for address in METRICS:
            visitor = HTTPConnection("127.0.0.1", proxy.server_port, timeout=10)
            visitor.request("GET", address, headers={"Host": "search.example"})
            answer = visitor.getresponse()
            assert answer.status == expected
            assert b'"other"' not in answer.read()
            visitor.close()
    finally:
        proxy.shutdown()
        proxy.server_close()
        real.should_exit = True
        running.join(10)
