"""What a client of the HTTP API does, against the real search engine."""

import logging
import threading
import time

import pytest
from fastapi.testclient import TestClient

from flamehaven_filesearch import api
from flamehaven_filesearch.cache import SearchResultCache


@pytest.fixture
def client(monkeypatch, tmp_path, key_manager):
    monkeypatch.setenv("PERSIST_PATH", str(tmp_path / "persist"))
    monkeypatch.setenv("FLAMEHAVEN_ADMIN_KEY", "test-admin")
    monkeypatch.setattr(api.limiter, "enabled", False)
    _, key = key_manager.generate_key("u", "k", ["upload", "search", "stores"])
    with TestClient(api.app, headers={"Authorization": f"Bearer {key}"}) as c:
        yield c
    monkeypatch.delenv("PERSIST_PATH")
    api.initialize_services(force=True)


ADMIN = {"Authorization": "Bearer test-admin"}


def _upload(client, name, text, **data):
    data.setdefault("store", "s1")
    body = text if isinstance(text, bytes) else text.encode()
    return client.post("/api/upload/single", files={"file": (name, body)}, data=data)


def _search(client, query, **body):
    return client.post("/api/search", json={"query": query, "store_name": "s1", **body})


class TestUpdate:
    def test_same_name_replaces_the_document(self, client):
        _upload(client, "policy.txt", "Refunds are accepted for three days.")
        assert "three" in _search(client, "refunds accepted").json()["answer"]
        sent = _upload(client, "policy.txt", "Refunds are accepted for one day.")
        assert sent.json()["file"] == "policy.txt"  # not a server folder
        found = _search(client, "refunds accepted").json()  # same query: was cached
        assert "one day" in found["answer"] and "three" not in found["answer"]
        assert len(found["sources"]) == 1

    def test_upload_multiple_replaces_too(self, client):
        for text in (b"Refunds: three days", b"Refunds: one day"):
            client.post(
                "/api/upload/multiple",
                files=[("files", ("policy.txt", text)), ("files", ("b.txt", b"other"))],
                data={"store": "s1"},
            )
        found = _search(client, "refunds").json()
        assert "one day" in found["answer"] and "three" not in found["answer"]

    def test_path_keeps_files_with_the_same_name_apart(self, client):
        _upload(client, "README.md", "Refunds for shoes", path="shoes/README.md")
        _upload(client, "README.md", "Refunds for books", path="books/README.md")
        answer = _search(client, "refunds").json()["answer"]
        assert "shoes" in answer and "books" in answer


class TestCache:
    def test_deleted_store_is_not_answered_from_the_cache(self, client):
        _upload(client, "a.txt", "The rent is 900 dollars.")
        assert "rent is 900" in _search(client, "rent dollars").json()["answer"]
        assert client.delete("/api/stores/s1").status_code == 200
        assert "rent is 900" not in str(_search(client, "rent dollars").json())

    def test_store_with_a_slash_can_be_deleted(self, client):
        _upload(client, "a.txt", "some text", store="team/hr")
        assert client.delete("/api/stores/team%2Fhr").status_code == 200
        assert "team/hr" not in client.get("/api/stores").json()["stores"]

    def test_flush_and_stats_use_the_real_cache(self, client):
        _upload(client, "a.txt", "The rent is 900 dollars.")
        _search(client, "rent dollars")
        _search(client, "rent dollars")
        stats = client.get("/api/admin/cache/stats", headers=ADMIN).json()
        assert stats["search_cache"]["hits"] == 1
        assert stats["search_cache"]["current_size"] == 1
        assert client.post("/api/admin/cache/flush", headers=ADMIN).status_code == 200
        assert len(api.search_cache.cache) == 0

    def test_search_that_overlaps_an_upload_is_not_cached(self, client, monkeypatch):
        real = api.searcher.search

        def slow_search(**kwargs):
            result = real(**kwargs)
            _upload(client, "a.txt", "The rent is 1200 dollars.")
            return result

        _upload(client, "a.txt", "The rent is 900 dollars.")
        monkeypatch.setattr(api.searcher, "search", slow_search)
        _search(client, "rent dollars")
        monkeypatch.setattr(api.searcher, "search", real)
        assert "1200" in _search(client, "rent dollars").json()["answer"]


class TestBatchSearch:
    @pytest.mark.parametrize("mode", ["sequential", "parallel"])
    def test_finds_what_single_search_finds(self, client, mode):
        for i in range(4):
            _upload(client, f"rent{i}.txt", f"The rent of flat {i} is due monthly.")
        body = {
            "queries": [{"query": "rent flat", "store": "s1"}],
            "mode": mode,
            "max_results": 2,
        }
        batch = client.post("/api/batch-search", json=body).json()
        assert (batch["status"], batch["successful"]) == ("success", 1)
        single = _search(client, "rent flat").json()
        assert batch["results"][0]["sources"] == single["sources"][:2]

    def test_reports_a_failed_search(self, client, monkeypatch):
        monkeypatch.setattr(
            api.searcher,
            "search",
            lambda *a, **k: {"status": "error", "message": "no such store"},
        )
        body = {"queries": [{"query": "rent"}]}
        batch = client.post("/api/batch-search", json=body).json()
        assert batch["failed"] == 1
        assert batch["results"][0]["error"] == "no such store"


class TestUploadResult:
    def _fail(self, monkeypatch, bad):
        real = api.searcher.upload_file

        def upload(path, *args, **kwargs):
            if path.endswith(bad):
                return {"status": "error", "message": "index is broken"}
            return real(path, *args, **kwargs)

        monkeypatch.setattr(api.searcher, "upload_file", upload)

    def test_single_failure_is_an_error(self, client, monkeypatch):
        self._fail(monkeypatch, "bad.txt")
        sent = _upload(client, "bad.txt", "text")
        assert sent.status_code == 400
        assert "index is broken" in sent.json()["message"]

    def test_multiple_counts_what_was_indexed(self, client, monkeypatch):
        self._fail(monkeypatch, "bad.txt")
        names = ["good.txt", "bad.txt", "twice.txt", "twice.txt"]
        sent = client.post(
            "/api/upload/multiple",
            files=[("files", (n, f"text {i}".encode())) for i, n in enumerate(names)],
        ).json()
        assert [f["status"] for f in sent["files"]] == [
            "success",
            "failed",
            "success",
            "failed",
        ]
        assert (sent["successful"], sent["failed"]) == (2, 2)
        assert sent["files"][1]["error"] == "index is broken"

    def test_file_without_readable_text_says_so(self, client):
        sent = _upload(client, "broken.pdf", b"%PDF-1.4 not really")
        try:
            import pymupdf  # noqa: F401
        except ImportError:
            pytest.importorskip("pypdf", reason="without a parser it is stored")
        assert sent.status_code == 400
        assert "damaged" in sent.json()["message"]
        assert _upload(client, "a.txt", "text").json()["message"] is None

    def test_says_whether_it_was_saved(self, client, monkeypatch):
        assert _upload(client, "a.txt", "text").json()["persisted"] is True
        monkeypatch.setattr(api.searcher._persistence, "save_store", lambda *a: False)
        assert _upload(client, "a.txt", "text").json()["persisted"] is False


def test_server_answers_while_a_file_is_parsed(client, monkeypatch):
    real = api.searcher.upload_file
    started, release = threading.Event(), threading.Event()

    def slow_upload(*args, **kwargs):
        started.set()
        release.wait(20)
        return real(*args, **kwargs)

    monkeypatch.setattr(api.searcher, "upload_file", slow_upload)
    upload = threading.Thread(target=_upload, args=(client, "a.txt", "text"))
    upload.start()
    try:
        assert started.wait(10)
        health = []
        ask = threading.Thread(
            target=lambda: health.append(client.get("/health").status_code)
        )
        ask.start()
        ask.join(10)
        assert health == [200]
    finally:
        release.set()
        upload.join()


def test_health_fails_without_a_search_engine(client, monkeypatch):
    monkeypatch.setattr(api, "searcher", None)
    health = client.get("/health")
    assert health.status_code == 503
    assert health.json()["status"] == "unhealthy"


def test_global_quota_can_be_set_and_read(client):
    url = "/api/admin/usage/quota/global"
    assert (
        client.post(url, headers=ADMIN, json={"daily_requests": 7}).status_code == 200
    )
    assert client.get(url, headers=ADMIN).json()["config"]["daily_requests"] == 7


def test_docs_page_may_load_its_scripts(client):
    page = client.get("/docs")
    policy = page.headers["Content-Security-Policy"]
    assert "https://cdn.jsdelivr.net" in page.text
    assert "https://cdn.jsdelivr.net" in policy
    assert "jsdelivr" not in client.get("/health").headers["Content-Security-Policy"]


def test_dashboard_counters_count(client, monkeypatch, key_manager):
    monkeypatch.setenv("FLAMEHAVEN_METRICS_ENABLED", "1")
    _, key = key_manager.generate_key("u", "admin", ["admin"])
    admin = {"Authorization": f"Bearer {key}"}
    client.post("/api/stores", json={"name": "s1"})
    before = client.get("/api/metrics", headers=admin).json()["prometheus"]
    _search(client, "one")
    _search(client, "one")
    after = client.get("/api/metrics", headers=admin).json()["prometheus"]
    assert after["cache_hits_total"] - before["cache_hits_total"] == 1
    assert after["requests_total"] - before["requests_total"] == 3


class TestStart:
    @pytest.fixture
    def run(self, monkeypatch):
        import uvicorn

        started = []
        monkeypatch.setattr(uvicorn, "run", lambda *a, **k: started.append(k))
        monkeypatch.setattr("sys.argv", ["flamehaven-api"])
        monkeypatch.delenv("GEMINI_API_KEY", raising=False)
        monkeypatch.delenv("GOOGLE_API_KEY", raising=False)
        return lambda: api.main() or started

    def test_local_model_needs_no_gemini_key(self, run, monkeypatch):
        monkeypatch.setenv("LLM_PROVIDER", "ollama")
        assert len(run()) == 1

    def test_without_a_key_it_starts_and_says_so(self, run, monkeypatch, capsys):
        monkeypatch.delenv("LLM_PROVIDER", raising=False)
        assert len(run()) == 1
        assert "GEMINI_API_KEY" in capsys.readouterr().out

    def test_one_worker_for_the_in_memory_index(self, run, monkeypatch, capsys):
        monkeypatch.setenv("GEMINI_API_KEY", "x")
        monkeypatch.setenv("WORKERS", "4")
        assert run()[0]["workers"] == 1
        assert "WORKERS=4" in capsys.readouterr().out

    def test_warns_when_nothing_is_saved(self, monkeypatch, caplog):
        monkeypatch.delenv("PERSIST_PATH", raising=False)
        with caplog.at_level(logging.WARNING):
            api.initialize_services(force=True)
        assert "PERSIST_PATH" in caplog.text


class TestRedisCache:
    @pytest.fixture
    def cache(self, monkeypatch):
        from flamehaven_filesearch import cache_redis

        class Backend:
            ttl_seconds = 60

            def __init__(self, **kwargs):
                self.data = {}

            def get(self, key):
                return self.data.get(key)

            def set(self, key, value, ttl=None):
                self.data[key] = value

            def stats(self):
                return {"items": len(self.data), "max_items": 10}

        monkeypatch.setattr(cache_redis, "RedisCache", Backend)
        return cache_redis.SearchResultCacheRedis()

    def test_has_the_stats_the_api_reads(self, cache):
        assert cache.get_stats()["current_size"] == 0

    def test_key_covers_every_parameter(self, cache):
        cache.set("q", "s", {"answer": 1}, search_mode="keyword", model="a")
        assert cache.get("q", "s", search_mode="keyword", model="a") == {"answer": 1}
        assert cache.get("q", "s", search_mode="hybrid", model="a") is None
        assert cache.get("q", "s", search_mode="keyword", model="b") is None


def test_memory_cache_key_parts_cannot_run_together():
    cache = SearchResultCache()
    cache.set("a|b", "c", {"answer": 1})
    assert cache.get("a", "b|c") is None


def test_log_lines(capsys):
    import json

    from flamehaven_filesearch.logging_config import (
        setup_development_logging,
        setup_json_logging,
    )

    root = logging.getLogger()
    handlers, level = root.handlers[:], root.level
    try:
        setup_json_logging()
        logging.getLogger("x").info("hello")
        line = json.loads(capsys.readouterr().out)
        assert line["timestamp"].startswith(time.strftime("%Y-", time.gmtime()))
        setup_development_logging()
        logging.getLogger("x").info("hello")
        assert "hello" in capsys.readouterr().out
    finally:
        root.handlers[:] = handlers
        root.setLevel(level)


def test_missing_words_reach_the_client(client):
    _upload(client, "rent.txt", "The rent of the flat is due monthly.")
    assert _search(client, "rent parking").json()["missing_words"] == ["parking"]
    assert _search(client, "rent monthly").json()["missing_words"] == []
