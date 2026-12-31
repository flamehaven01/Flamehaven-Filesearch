"""
PostgreSQL backend tests, against a real server.
Skipped unless POSTGRES_DSN is configured and psycopg is available.
"""

from __future__ import annotations

import os
import uuid

import pytest

from flamehaven_filesearch.config import Config
from flamehaven_filesearch.core import FlamehavenFileSearch
from flamehaven_filesearch.storage import create_metadata_store

psycopg = pytest.importorskip("psycopg")
pytest.importorskip("pgvector")

DSN = os.getenv("POSTGRES_DSN")

pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(not DSN, reason="POSTGRES_DSN not set"),
]

LONG = "\n\n".join(
    f"Section {i} is about {word}. " + f"Plain words follow in paragraph {i}. " * 12
    for i, word in enumerate(["gardens", "bridges", "zebras", "violins", "glaciers"])
)


@pytest.fixture
def config():
    """Settings with a schema of their own"""
    schema = f"fh_test_{uuid.uuid4().hex[:8]}"
    yield Config(
        api_key=None,
        postgres_enabled=True,
        postgres_dsn=DSN,
        postgres_schema=schema,
        vector_backend="postgres",
    )
    with psycopg.connect(DSN) as conn:
        conn.execute(f"DROP SCHEMA IF EXISTS {schema} CASCADE")


def _open(config):
    return FlamehavenFileSearch(config=config, allow_offline=True)


def _add(fs, tmp_path, name, text, store="s"):
    path = tmp_path / name
    path.write_text(text, encoding="utf-8")
    result = fs.upload_file(str(path), store_name=store)
    assert result["status"] == "success", result
    return result


def _titles(fs, query, store="s", **kwargs):
    result = fs.search(query, store_name=store, **kwargs)
    return [s["title"].partition("#")[0] for s in result.get("sources", [])]


def _count(config, table):
    with psycopg.connect(DSN) as conn:
        return conn.execute(
            f"SELECT COUNT(*) FROM {config.postgres_schema}.{table}"
        ).fetchone()[0]


def test_postgres_metadata_store_roundtrip(config):
    store = create_metadata_store(config)
    store.ensure_store("default")
    doc = {
        "title": "example.txt",
        "uri": "local://default/example.txt",
        "content": "hello \x00world",
        "metadata": {"kind": "test"},
    }
    store.add_doc("default", doc)
    store.add_doc("default", doc)

    (found,) = store.get_docs("default")
    assert found["title"] == "example.txt"
    assert found["content"] == "hello world"
    assert found["metadata"] == {"kind": "test"}
    assert store.list_store_names() == ["default"]


def test_new_database_needs_no_preparation(config):
    with psycopg.connect(DSN) as conn:
        conn.execute("DROP EXTENSION IF EXISTS vector CASCADE")
    assert "default" in _open(config).list_stores()


@pytest.mark.parametrize("mode", ["keyword", "semantic", "hybrid"])
def test_search_after_a_restart(config, tmp_path, mode):
    fs = _open(config)
    _add(fs, tmp_path, "a.txt", LONG)
    _add(fs, tmp_path, "b.txt", "Refunds are possible for 30 days.")
    for searcher in (fs, _open(config)):
        assert _titles(searcher, "refunds", search_mode=mode)[0] == "b.txt"
        assert _titles(searcher, "section about glaciers", search_mode=mode)[0] == (
            "a.txt"
        )


def test_database_vectors_are_used(config, tmp_path, monkeypatch):
    fs = _open(config)
    _add(fs, tmp_path, "a.txt", LONG)
    vector = fs.embedding_generator.generate("Section 4 is about glaciers.")
    (essence, score), *_ = fs.vector_store.query("s", vector, top_k=3)
    assert "#c" in essence["uri"]  # a part of the document, not only its start
    assert 0 < score <= 1

    monkeypatch.setattr(fs, "_seek_store_vectors", lambda *a, **k: 1 / 0)
    assert set(_titles(fs, "glaciers", search_mode="semantic")) == {"a.txt"}


def test_small_store_beside_a_large_one(config):
    fs = _open(config)
    query = fs.embedding_generator.generate("alpha beta")
    rows = [
        (f"u{i}", fs.embedding_generator.generate(f"alpha beta {i}"), {"uri": f"u{i}"})
        for i in range(600)
    ]
    fs.vector_store.replace_document("large", "u", rows)
    other = fs.embedding_generator.generate("nothing in common")
    fs.vector_store.replace_document("small", "x", [("x", other, {"uri": "x"})])
    assert [e["uri"] for e, _ in fs.vector_store.query("small", query)] == ["x"]


def test_update_replaces_the_document(config, tmp_path):
    fs = _open(config)
    _add(fs, tmp_path, "a.txt", LONG)
    _add(fs, tmp_path, "a.txt", "Only one short sentence about tulips.")
    assert _count(config, "flamehaven_docs") == 1
    assert _count(config, "flamehaven_vectors") == 1
    again = _open(config)
    assert _titles(again, "tulips") == ["a.txt"]
    assert "glaciers" not in again.search("glaciers", store_name="s")["answer"]


def test_duplicates_of_older_versions_are_removed(config):
    store = create_metadata_store(config)
    store.ensure_store("s")
    schema = config.postgres_schema
    with psycopg.connect(DSN) as conn:
        conn.execute(f"DROP TABLE {schema}.flamehaven_docs")
        conn.execute(
            f"""
            CREATE TABLE {schema}.flamehaven_docs (
                id SERIAL PRIMARY KEY, store_name TEXT NOT NULL, title TEXT,
                uri TEXT, content TEXT, metadata JSONB,
                created_at TIMESTAMP DEFAULT NOW()
            )
            """
        )
        for text in ("old", "new"):
            conn.execute(
                f"""
                INSERT INTO {schema}.flamehaven_docs(store_name, title, uri, content)
                VALUES ('s', 'a.txt', 'local://s/a.txt', %s)
                """,
                (text,),
            )
    fs = _open(config)
    assert _count(config, "flamehaven_docs") == 1
    assert "new" in fs.search("new", store_name="s")["answer"]


def test_two_servers_see_the_same(config, tmp_path):
    one, two = _open(config), _open(config)
    _add(one, tmp_path, "a.txt", "The garage is open until nine.")
    assert "s" in two.list_stores()
    assert _titles(two, "garage") == ["a.txt"]
    _add(two, tmp_path, "a.txt", "The garage is closed on Sunday.")
    assert "Sunday" in one.search("garage", store_name="s")["answer"]
    one.delete_store("s")
    assert two.search("garage", store_name="s")["status"] == "error"
    assert "s" not in two.list_stores()


def test_remembered_words_are_in_the_database(config, tmp_path):
    one, two = _open(config), _open(config)
    _add(one, tmp_path, "a.txt", LONG)
    _add(one, tmp_path, "b.txt", "Soup is hot.")
    for asked, quote in (("ice masses", "about glaciers"), ("broth", "Soup is hot")):
        found = one.find_passages(quote, "s")["passages"]
        passage = next(p for p in found if quote in p["text"])
        answer = one.confirm_passage(passage["id"], quote, "s", remember=asked)
        assert answer["remembered"] == asked.split()
        for searcher in (one, two, _open(config)):
            assert quote in searcher.find_passages(asked, "s")["passages"][0]["text"]
            assert _titles(searcher, asked) == [passage["title"]]


def test_database_goes_away(config, tmp_path, monkeypatch):
    fs = _open(config)
    _add(fs, tmp_path, "a.txt", "The garage is open until nine.")

    def refuse(*args, **kwargs):
        raise psycopg.OperationalError("server closed the connection")

    monkeypatch.setattr(fs._database, "_connect", refuse)
    monkeypatch.setattr(fs.vector_store, "_connect", refuse)
    for mode in ("keyword", "semantic", "hybrid"):
        assert _titles(fs, "garage", search_mode=mode) == ["a.txt"]
    path = tmp_path / "b.txt"
    path.write_text("The cellar is locked.", encoding="utf-8")
    result = fs.upload_file(str(path), store_name="s")
    assert result["status"] == "error"
    assert "database" in result["message"]
    assert "b.txt" not in _titles(fs, "cellar")


def test_dropped_connection_is_opened_again(config, tmp_path):
    fs = _open(config)
    _add(fs, tmp_path, "a.txt", "The garage is open until nine.")
    fs._database._conn.close()
    _add(fs, tmp_path, "b.txt", "The cellar is locked.")
    assert _count(config, "flamehaven_docs") == 2


def test_maintenance(config, tmp_path):
    fs = _open(config)
    _add(fs, tmp_path, "a.txt", "The garage is open until nine.")
    assert fs.vector_store.reindex_hnsw()["status"] == "ok"
    assert fs.vector_store.vacuum_analyze()["status"] == "ok"
    assert "error" not in fs.vector_store.get_index_stats()
    assert fs.vector_store.export_stats()["total_vectors"] == 1


@pytest.mark.parametrize("old", ["another length", "another model"])
def test_vectors_of_older_versions_are_made_anew(config, tmp_path, old):
    fs = _open(config)
    _add(fs, tmp_path, "guide.txt", LONG)
    _add(fs, tmp_path, "zoo.txt", "Elephants eat leaves. " * 10, store="other")
    table = f"{config.postgres_schema}.flamehaven_vectors"
    before = _count(config, "flamehaven_vectors")
    with psycopg.connect(DSN) as conn:
        if old == "another length":
            conn.execute(f"UPDATE {table} SET embedding = NULL")
            conn.execute(f"ALTER TABLE {table} ALTER embedding TYPE vector(384)")
            conn.execute(f"COMMENT ON TABLE {table} IS NULL")
        else:
            conn.execute(f"COMMENT ON TABLE {table} IS 'dsp2-512'")
    fs = _open(config)
    assert not fs.vector_store.outdated()
    assert _count(config, "flamehaven_vectors") == before
    vector = fs.embedding_generator.generate("elephants")
    (essence, score), *_ = fs.vector_store.query("other", vector)
    assert score > 0.2 and "zoo.txt" in essence["uri"]


def test_failed_renewal_leaves_the_old_vectors(config, tmp_path):
    fs = _open(config)
    _add(fs, tmp_path, "guide.txt", LONG)
    before = _count(config, "flamehaven_vectors")
    with pytest.raises(ValueError):
        fs.vector_store.replace_all([("s", [("u", [0.5], {})])])
    assert _count(config, "flamehaven_vectors") == before


def test_deleted_document_is_gone_everywhere(config, tmp_path):
    one, other = _open(config), _open(config)
    _add(one, tmp_path, "long.txt", LONG)
    _add(one, tmp_path, "short.txt", "Something about gardens.")
    assert "long.txt" in _titles(other, "zebras")
    listed = one.list_documents("s")["documents"]
    uri = next(d["uri"] for d in listed if d["title"] == "long.txt")
    assert one.delete_document("s", uri)["status"] == "success"
    for fs in (one, other, _open(config)):
        assert [d["title"] for d in fs.list_documents("s")["documents"]] == [
            "short.txt"
        ]
        assert _titles(fs, "zebras", search_mode="semantic") == ["short.txt"]
    assert _count(config, "flamehaven_docs") == 1
    assert _count(config, config.vector_postgres_table) == 1


def test_document_stays_when_the_database_refuses(config, tmp_path, monkeypatch):
    fs = _open(config)
    _add(fs, tmp_path, "a.txt", "One document.")
    uri = fs.list_documents("s")["documents"][0]["uri"]

    def refuse(*_):
        raise psycopg.OperationalError("gone")

    monkeypatch.setattr(fs._database, "delete_doc", refuse)
    assert fs.delete_document("s", uri)["status"] == "error"
    assert fs.list_documents("s")["total"] == 1
