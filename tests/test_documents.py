"""Which documents a store has: listing, reading and deleting them."""

import pytest

from flamehaven_filesearch import api
from flamehaven_filesearch.auth import get_key_manager
from flamehaven_filesearch.config import Config
from flamehaven_filesearch.core import FlamehavenFileSearch

LONG = "\n\n".join(
    f"Section {i} is about {word}. " + f"Plain words follow in paragraph {i}. " * 12
    for i, word in enumerate(["gardens", "bridges", "zebras", "violins", "glaciers"])
)
SECRET = "sk-live-4f9a8b7c6d5e4f3a2b1c0d9e8f7a6b5c"


def _open(path=None):
    config = Config(api_key=None, persist_path=str(path) if path else None)
    return FlamehavenFileSearch(config=config, allow_offline=True)


def _add(fs, tmp_path, name, text, store="s"):
    path = tmp_path / name
    path.write_text(text, encoding="utf-8")
    result = fs.upload_file(str(path), store_name=store, source_path=name)
    assert result["status"] == "success", result
    return result


@pytest.fixture
def fs(tmp_path):
    fs = _open()
    _add(fs, tmp_path, "Zebra.txt", LONG)
    _add(fs, tmp_path, "apple.txt", "Apples are red.")
    _add(
        fs,
        tmp_path,
        "\ud734\uac00 \uaddc\uc815.txt",
        "\ud734\uac00\ub294 15\uc77c\uc774\ub2e4.",
    )
    return fs


def _uri(fs, title, store="s"):
    listed = fs.list_documents(store)["documents"]
    return next(d["uri"] for d in listed if d["title"] == title)


# ---------------------------------------------------------------- the engine


def test_list_names_every_document_once(fs):
    listed = fs.list_documents("s")
    assert listed["total"] == 3
    assert [d["title"] for d in listed["documents"]] == [
        "apple.txt",
        "Zebra.txt",
        "\ud734\uac00 \uaddc\uc815.txt",
    ]
    first = listed["documents"][0]
    assert first["path"] == "apple.txt"
    assert first["characters"] == len("Apples are red.")
    assert first["added_at"].startswith("20")


def test_list_can_be_filtered_and_read_in_pages(fs):
    assert [d["title"] for d in fs.list_documents("s", find="ZEB")["documents"]] == [
        "Zebra.txt"
    ]
    page = fs.list_documents("s", limit=1, skip=1)
    assert page["total"] == 3
    assert [d["title"] for d in page["documents"]] == ["Zebra.txt"]


def test_unknown_store_and_document(fs):
    assert "not found" in fs.list_documents("nope")["message"]
    assert "not found" in fs.read_document("s", "local://s/nope")["message"]
    assert "not found" in fs.delete_document("s", "local://s/nope")["message"]


def test_a_passage_is_no_document(fs):
    passage = next(iter(fs._atom_store_docs["s"]))
    assert "not found" in fs.read_document("s", passage)["message"]
    assert "not found" in fs.delete_document("s", passage)["message"]


def test_read_gives_the_whole_text_without_access_keys(fs, tmp_path):
    assert fs.read_document("s", _uri(fs, "Zebra.txt"))["text"] == LONG
    _add(fs, tmp_path, "notes.txt", f"The key is {SECRET} for now.")
    text = fs.read_document("s", _uri(fs, "notes.txt"))["text"]
    assert SECRET not in text
    assert "removed]" in text


@pytest.mark.parametrize("mode", ["keyword", "hybrid", "semantic"])
def test_deleted_document_is_not_found_any_more(fs, mode):
    def titles():
        found = fs.search("zebras", store_name="s", search_mode=mode)
        return {s["title"].partition("#")[0] for s in found["sources"]}

    assert "Zebra.txt" in titles()
    assert fs.delete_document("s", _uri(fs, "Zebra.txt"))["status"] == "success"
    assert "Zebra.txt" not in titles()
    assert fs.list_documents("s")["total"] == 2
    assert fs._atom_store_docs["s"] == {}
    assert fs.chronos_grid.total_lore_essences == 2


def test_deleted_document_stays_away_after_a_restart(tmp_path):
    fs = _open(tmp_path / "disk")
    _add(fs, tmp_path, "a.txt", LONG)
    _add(fs, tmp_path, "b.txt", "Second document.")
    done = fs.delete_document("s", _uri(fs, "a.txt"))
    assert done == {
        "status": "success",
        "store": "s",
        "title": "a.txt",
        "persisted": True,
    }
    again = _open(tmp_path / "disk")
    assert [d["title"] for d in again.list_documents("s")["documents"]] == ["b.txt"]
    assert again._atom_store_docs["s"] == {}


def test_deletion_that_is_not_on_disk_says_so(tmp_path, monkeypatch):
    fs = _open(tmp_path / "disk")
    _add(fs, tmp_path, "a.txt", "One document.")
    monkeypatch.setattr(fs._persistence, "save_store", lambda *_: False)
    done = fs.delete_document("s", _uri(fs, "a.txt"))
    assert done["persisted"] is False
    assert "restart" in done["message"]


def test_document_can_be_added_again_after_deletion(fs, tmp_path):
    fs.delete_document("s", _uri(fs, "apple.txt"))
    result = _add(fs, tmp_path, "apple.txt", "Apples are red.")
    assert not result.get("deduplicated")
    assert fs.list_documents("s", find="apple")["total"] == 1


# ------------------------------------------------- where a passage comes from


@pytest.mark.parametrize("mode", ["keyword", "hybrid", "semantic"])
def test_every_passage_of_an_answer_names_its_document(fs, mode):
    result = fs.search("What about violins?", store_name="s", search_mode=mode)
    assert result["passages"]
    for passage in result["passages"]:
        assert passage["uri"] in {d["uri"] for d in fs.list_documents("s")["documents"]}
        assert "#" not in passage["title"]
        assert passage["text"] in result["answer"]
    assert "violins" in result["passages"][0]["text"]
    assert result["passages"][0]["title"] == "Zebra.txt"


def test_store_with_a_number_sign_in_its_name(fs, tmp_path):
    store = "C# / notes"
    _add(fs, tmp_path, "long.txt", LONG, store)
    found = fs.search("violins", store_name=store, search_mode="hybrid")["passages"]
    uri = _uri(fs, "long.txt", store)
    assert {(p["title"], p["uri"]) for p in found} == {("long.txt", uri)}
    listed = fs.find_passages("violins", store)["passages"]
    assert {p["title"] for p in listed} == {"long.txt"}
    assert fs.read_document(store, uri)["text"] == LONG
    assert fs.delete_document(store, uri)["status"] == "success"
    assert fs._atom_store_docs[store] == {}


def test_nothing_found_has_no_passages(fs):
    assert fs.search("zzqx", store_name="s")["passages"] == []


# ------------------------------------------------------------------- notices


@pytest.mark.parametrize(
    "name, content, expected",
    [
        ("empty.txt", b"", "The file has no text"),
        ("photo.png", b"\x89PNG\r\n\x1a\n", "VISION_ENABLED"),
        ("scan.tiff", b"II*\x00", "VISION_ENABLED"),
    ],
)
def test_notice_says_why_there_is_no_text(tmp_path, name, content, expected):
    path = tmp_path / name
    path.write_bytes(content)
    result = _open().upload_file(str(path), store_name="s")
    assert result["status"] == "success"
    assert expected in result["message"]
    assert "pip install" not in result["message"]


# ------------------------------------------------------------------- the API


@pytest.fixture
def server(fs, authenticated_client, monkeypatch):
    monkeypatch.setattr(api, "searcher", fs)
    return authenticated_client


def _key(*permissions):
    _, key = get_key_manager().generate_key(
        user_id="u", name="k", permissions=list(permissions)
    )
    return {"Authorization": f"Bearer {key}"}


def test_addresses(server, fs):
    listed = server.get("/api/documents", params={"store": "s", "find": "zebra"}).json()
    assert listed["total"] == 1
    where = {"store": "s", "uri": listed["documents"][0]["uri"]}
    assert server.get("/api/documents/text", params=where).json()["text"] == LONG
    assert server.delete("/api/documents", params=where).status_code == 200
    assert server.delete("/api/documents", params=where).status_code == 404
    assert server.get("/api/documents/text", params=where).status_code == 404
    assert server.get("/api/documents", params={"store": "no"}).status_code == 404


def test_deletion_forgets_kept_answers(server, fs):
    def titles():
        body = {"query": "zebras", "store_name": "s"}
        found = server.post("/api/search", json=body).json()["sources"]
        return {s["title"].partition("#")[0] for s in found}

    assert "Zebra.txt" in titles()
    server.delete("/api/documents", params={"store": "s", "uri": _uri(fs, "Zebra.txt")})
    assert "Zebra.txt" not in titles()


def test_search_answer_has_the_passages(server):
    body = {"query": "violins", "store_name": "s"}
    assert server.post("/api/search", json=body).json()["passages"][0]["uri"]


@pytest.mark.parametrize(
    "permissions, read, delete",
    [
        # the keys from before these permissions were made, and the default ones
        (["search"], 403, 403),
        (["stores"], 403, 403),
        (["upload", "search", "stores"], 403, 403),
        (["documents:read"], 200, 403),
        (["documents:delete"], 403, 200),
        (["documents:read", "documents:delete", "store:other"], 403, 403),
        (["documents:read", "documents:delete", "store:s"], 200, 200),
        # no patterns, no other spelling
        (["*", "documents", "documents:*", "Documents:Read"], 403, 403),
        (["admin"], 200, 200),
    ],
)
def test_permissions(server, fs, permissions, read, delete):
    headers = _key(*permissions)
    where = {"store": "s", "uri": _uri(fs, "apple.txt")}

    def status(method, address):
        return server.request(
            method, address, params=where, headers=headers
        ).status_code

    assert status("GET", "/api/documents") == read
    assert status("GET", "/api/documents/text") == read
    assert status("DELETE", "/api/documents") == delete


def test_stores_tell_how_many_documents_they_have(server):
    answer = server.get("/api/stores").json()
    assert answer["documents"] == {"default": 0, "s": 3}


def _me(server, headers):
    return server.get("/api/me", headers=headers).json()


def test_a_key_can_ask_what_it_may_do(server):
    me = _me(server, _key("search", "store:s"))
    assert me["may"] == {
        "search": True,
        "upload": False,
        "stores": False,
        "documents:read": False,
        "documents:delete": False,
        "admin": False,
    }
    assert me["only_stores"] == ["s"]
    assert me["name"] == "k"
    me = _me(server, _key("admin", "store:s"))
    assert all(me["may"].values())
    assert me["only_stores"] is None


def test_the_admin_key_of_the_server_only_manages(server):
    me = _me(server, {"Authorization": "Bearer admin_test_key_12345"})
    assert me["may"] == {
        "search": False,
        "upload": False,
        "stores": False,
        "documents:read": False,
        "documents:delete": False,
        "admin": True,
    }


def test_a_wrong_key_may_nothing(server):
    wrong = {"Authorization": "Bearer nope"}
    assert server.get("/api/me", headers=wrong).status_code == 401


def test_me_says_where_documents_are_and_who_answers(server, monkeypatch, tmp_path):
    me = _me(server, _key("search"))["server"]
    assert me == {
        "documents_in": "memory",
        "model": None,
        "reads_pictures": False,
        "search_by_picture": False,
        "max_file_mb": 50,
    }
    monkeypatch.setattr(api, "searcher", _open(tmp_path / "disk"))
    assert _me(server, _key("search"))["server"]["documents_in"] == "disk"


def test_key_list_shows_when_a_key_expires(server):
    admin = {"Authorization": "Bearer admin_test_key_12345"}
    for body in ({"name": "a", "expires_in_days": 7}, {"name": "b"}):
        assert server.post("/api/admin/keys", json=body, headers=admin).is_success
    keys = server.get("/api/admin/keys", headers=admin).json()["keys"]
    assert {k["name"]: bool(k["expires_at"]) for k in keys} == {"a": True, "b": False}
