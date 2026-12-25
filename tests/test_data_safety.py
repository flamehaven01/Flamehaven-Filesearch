"""Saved stores survive bad files and odd names; updates leave no old text."""

import hashlib
import json
import logging
import sqlite3
from contextlib import closing

import pytest

from flamehaven_filesearch import FlamehavenFileSearch
from flamehaven_filesearch.config import Config
from flamehaven_filesearch.engine.embedding_generator import EmbeddingGenerator
from flamehaven_filesearch.persistence import FlamehavenPersistence

LONG = "The parking garage on Elm street closes at nine every evening. " * 30


def _open(root):
    """A searcher as it is after a (re)start with this data folder."""
    return FlamehavenFileSearch(
        config=Config(api_key=None, persist_path=str(root)), allow_offline=True
    )


def _write(folder, name, text):
    path = folder / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return str(path)


def _old_store(docs):
    """Content of a store's file of v1.7.0 or older."""
    return json.dumps({"schema_version": 1, "docs": docs, "atoms": {}})


def _titles(fs, store="default"):
    return sorted(d["title"] for d in fs._local_store_docs[store])


class TestSnapshots:
    @pytest.mark.parametrize("damage", ["truncated", "newer version"])
    def test_unreadable_snapshot_is_kept(self, tmp_path, damage, caplog):
        root = tmp_path / "data"
        fs = _open(root)
        for i in range(3):
            fs.upload_file(_write(tmp_path, f"old{i}.txt", f"text number {i}"), "s1")
        snapshot = root / "stores" / "s1_docs.db"
        if damage == "truncated":
            snapshot.write_bytes(snapshot.read_bytes()[:-5000])
        else:
            with closing(sqlite3.connect(str(snapshot))) as db, db:
                db.execute("UPDATE state SET version = 2")
        before = snapshot.read_bytes()

        with caplog.at_level(logging.ERROR):
            fs = _open(root)
        fs.upload_file(_write(tmp_path, "new.txt", "a new file"), "s1")

        kept = [p for p in snapshot.parent.iterdir() if p.read_bytes() == before]
        assert len(kept) == 1
        assert kept[0].name in caplog.text
        assert _titles(_open(root), "s1") == ["new.txt"]

    @pytest.mark.parametrize(
        "name",
        ["../../../victim", "team/hr", "a\\b", "50%", "a:b*?", "\ubb38\uc11c", ".."],
    )
    def test_any_store_name_is_saved_inside_the_folder(self, tmp_path, name):
        victim = tmp_path / "victim_docs.json"
        victim.write_text("keep me")
        root = tmp_path / "x" / "data"
        fs = _open(root)
        fs.upload_file(_write(tmp_path, "a.txt", "some text"), name)
        assert victim.read_text() == "keep me"

        fs = _open(root)
        assert _titles(fs, name) == ["a.txt"]
        fs.delete_store(name)
        assert name not in _open(root).stores
        assert victim.read_text() == "keep me"

    def test_file_saved_under_an_older_name_scheme_is_found(self, tmp_path):
        _write(tmp_path, "stores/50%_docs.json", _old_store([{"title": "t"}]))
        again = FlamehavenPersistence(str(tmp_path))
        assert again.list_persisted_stores() == ["50%"]
        assert again.load_store("50%")[0] == [{"title": "t"}]

    def test_upload_says_when_it_could_not_be_saved(self, tmp_path, monkeypatch):
        fs = _open(tmp_path / "data")
        path = _write(tmp_path, "a.txt", "some text")
        assert fs.upload_file(path)["persisted"] is True

        def full(*args, **kwargs):
            raise sqlite3.OperationalError("database or disk is full")

        monkeypatch.setattr("flamehaven_filesearch.persistence.sqlite3.connect", full)
        result = fs.upload_file(path)
        assert result["persisted"] is False
        assert "not saved" in result["message"]

    def test_batch_upload_saves_once(self, tmp_path, monkeypatch):
        fs = _open(tmp_path / "data")
        fs.create_store("s1")
        saves = []
        real = fs._persistence.save_store
        monkeypatch.setattr(
            fs._persistence,
            "save_store",
            lambda *args: saves.append(args[0]) or real(*args),
        )
        files = [_write(tmp_path, f"{i}.txt", f"text number {i}") for i in range(4)]
        assert fs.upload_files(files, "s1")["success"] == 4
        assert saves == ["s1"]
        assert len(_titles(_open(tmp_path / "data"), "s1")) == 4


class TestUpdates:
    @pytest.mark.parametrize("restart", [False, True])
    @pytest.mark.parametrize("new", ["Garage is open.", LONG.replace("nine", "ten")])
    def test_no_old_text_after_an_update(self, tmp_path, new, restart):
        fs = _open(tmp_path / "data")
        path = _write(tmp_path, "garage.txt", LONG)
        fs.upload_file(path)
        fs.search("garage", search_mode="hybrid")  # fill caches
        if restart:
            fs = _open(tmp_path / "data")
        _write(tmp_path, "garage.txt", new)
        fs.upload_file(path)

        assert _titles(fs) == ["garage.txt"]
        assert all("nine" not in a["content"] for a in _atoms(fs))
        grid = fs.chronos_grid
        assert grid.total_lore_essences == 1 + len(_atoms(fs))
        assert len(grid._vector_essences) == 1 + len(_atoms(fs))
        for mode in ("keyword", "semantic", "hybrid"):
            assert "nine" not in fs.search("garage", search_mode=mode)["answer"]

    def test_same_file_in_two_stores(self, tmp_path):
        fs = _open(tmp_path / "data")
        path = _write(tmp_path, "garage.txt", LONG)
        fs.upload_file(path, "a")
        fs.upload_file(path, "a/b")
        for store in ("a", "a/b"):
            hits = fs.search("garage", store, search_mode="semantic")
            assert {h[0]["store"] for h in hits["semantic_results"]} == {store}
        fs.delete_store("a")
        assert fs.search("garage", "a/b", search_mode="semantic")["semantic_results"]
        assert {e["store"] for _, e in _essences(fs)} == {"a/b"}

    def test_source_path_is_the_identity(self, tmp_path):
        """Uploads over HTTP come from a new temporary folder every time."""
        fs = _open(tmp_path / "data")
        for folder, text in (("t1", "three days"), ("t2", "one day")):
            path = _write(tmp_path / folder, "policy.txt", f"Refunds take {text}.")
            result = fs.upload_file(path, source_path="policy.txt")
            assert result["file"] == "policy.txt"
        assert _titles(fs) == ["policy.txt"]
        assert "one day" in fs.search("refunds")["answer"]

    def test_update_to_the_text_of_another_copy(self, tmp_path):
        fs = _open(tmp_path / "data")
        _write(tmp_path, "a/note.txt", "first text")
        second = _write(tmp_path, "b/note.txt", "second text")
        fs.upload_file(str(tmp_path / "a" / "note.txt"))
        fs.upload_file(second)
        _write(tmp_path, "b/note.txt", "first text")
        fs.upload_file(second)
        contents = [d["content"] for d in fs._local_store_docs["default"]]
        assert contents == ["first text", "first text"]


def _atoms(fs, store="default"):
    return list(fs._atom_store_docs.get(store, {}).values())


def _essences(fs):
    return [pair for shard in fs.chronos_grid._time_shards for pair in shard]


def test_grid_removes_a_vector_and_keeps_the_others():
    from flamehaven_filesearch.engine import ChronosGrid

    grid = ChronosGrid()
    axes = {name: [float(i == j) for j in range(4)] for i, name in enumerate("abcd")}
    for name, vector in axes.items():
        grid.inject_essence(name, name, vector)
    for gone in "ad":
        assert grid.seek_resonance(gone) == gone
        grid.remove_essence(gone)
        grid.remove_essence(gone)  # already gone: no effect
        assert grid.seek_resonance(gone) is None
    assert grid.total_lore_essences == 2
    for name in "bc":
        assert grid.seek_vector_resonance(axes[name], top_k=1)[0][0] == name
    only_b = grid.seek_vector_resonance(axes["c"], accept=lambda g: g == "b")
    assert [essence for essence, _ in only_b] == ["b"]


def test_grid_update_is_visible_after_a_read():
    from flamehaven_filesearch.engine import ChronosGrid

    grid = ChronosGrid()
    grid.inject_essence("a", "old")
    assert grid.seek_resonance("a") == "old"
    grid.inject_essence("a", "new")
    assert grid.seek_resonance("a") == "new"


def test_searches_during_uploads(tmp_path):
    """The API runs both in worker threads."""
    from concurrent.futures import ThreadPoolExecutor

    fs = _open(tmp_path / "data")
    fs.upload_file(_write(tmp_path, "first.txt", LONG), "s1")
    paths = [_write(tmp_path, f"f{i}.txt", f"{LONG} number {i}") for i in range(24)]

    def search(i):
        mode = ("keyword", "semantic", "hybrid")[i % 3]
        return fs.search(f"garage {i}", "s1", search_mode=mode)["status"]

    with ThreadPoolExecutor(8) as pool:
        uploads = [pool.submit(fs.upload_file, p, "s1") for p in paths]
        searches = [pool.submit(search, i) for i in range(120)]
        assert {u.result()["status"] for u in uploads} == {"success"}
        assert {s.result() for s in searches} == {"success"}
    assert len(_titles(_open(tmp_path / "data"), "s1")) == 25


def test_old_file_name_with_percent_does_not_replace_another_store(tmp_path):
    for name, content in (("a b", "one"), ("a%20b", "two")):
        old = _old_store([{"uri": name, "content": content}])
        _write(tmp_path, f"stores/{name}_docs.json", old)

    for _ in range(2):  # the second start must not rename again
        opened = FlamehavenPersistence(str(tmp_path))
        assert sorted(opened.list_persisted_stores()) == ["a b", "a%20b"]
        assert opened.load_store("a b")[0][0]["content"] == "one"
        assert opened.load_store("a%20b")[0][0]["content"] == "two"


class TestVectorsAfterRestart:
    """A restart reads the vectors instead of computing them again."""

    TEXT = "Paper {0}: the detector was cooled to {0} kelvin during the run. "

    def _filled(self, tmp_path):
        fs = _open(tmp_path / "data")
        for i in range(3):
            text = self.TEXT.format(i) * 40
            fs.upload_file(_write(tmp_path, f"paper{i}.txt", text), "s1")
        return fs

    def _restart(self, tmp_path, monkeypatch):
        """The searcher after a restart and the texts it computed vectors for."""
        computed = []
        real = EmbeddingGenerator.generate

        def generate(self, text, importance=None):
            computed.append(text)
            return real(self, text, importance)

        with monkeypatch.context() as m:
            m.setattr(EmbeddingGenerator, "generate", generate)
            fs = _open(tmp_path / "data")
        return fs, computed

    @staticmethod
    def _found(fs):
        got = fs.search("detector cooled 2 kelvin", "s1", search_mode="semantic")
        return got["answer"], got["sources"]

    def _file(self, tmp_path):
        (path,) = (tmp_path / "data").glob("vectors-*.bin")
        return path

    def test_nothing_is_computed_again(self, tmp_path, monkeypatch):
        before = self._found(self._filled(tmp_path))
        fs, computed = self._restart(tmp_path, monkeypatch)
        assert computed == []
        assert self._found(fs) == before

    def test_vectors_are_the_same_as_before(self, tmp_path):
        """To the last bit: the file holds what the index in memory does."""
        before = self._filled(tmp_path).chronos_grid
        after = _open(tmp_path / "data").chronos_grid
        for glyph, i in before._vector_index.items():
            j = after._vector_index[glyph]
            assert (before._vector_essences[i] == after._vector_essences[j]).all()

    @pytest.mark.parametrize("damage", ["missing", "cut off", "other model", "v1.8.0"])
    def test_a_bad_file_only_costs_time(self, tmp_path, monkeypatch, damage):
        before = self._found(self._filled(tmp_path))
        path = self._file(tmp_path)
        if damage == "cut off":
            path.write_bytes(path.read_bytes()[:-10])
        elif damage == "v1.8.0":  # four bytes a value, the same model
            model = EmbeddingGenerator.MODEL_ID
            path.rename(path.with_name(f"vectors-{model}.bin"))
        else:
            path.rename(path.with_name("vectors-other.bin"))
            if damage == "missing":
                path.with_name("vectors-other.bin").unlink()
        fs, computed = self._restart(tmp_path, monkeypatch)
        assert len(computed) == (1 if damage == "cut off" else len(set(computed)))
        assert computed and self._found(fs) == before
        _, computed = self._restart(tmp_path, monkeypatch)
        assert computed == []
        assert self._file(tmp_path) == path

    def test_deleted_text_leaves_no_vector(self, tmp_path, monkeypatch):
        fs = self._filled(tmp_path)
        size = self._file(tmp_path).stat().st_size
        fs.delete_store("s1")
        self._restart(tmp_path, monkeypatch)
        assert size > 0
        assert self._file(tmp_path).stat().st_size == 0

    def test_model_id_changes_with_the_vectors(self):
        """If this fails, change MODEL_ID: saved vectors would be mixed with others."""
        text = "Caf\u00e9 prices, \ud55c\uad6d\uc5b4 and 3.14 in one_line/path. " * 20
        vector = EmbeddingGenerator().generate(text)
        digest = hashlib.sha256((vector * 1000).round().astype("<i4").tobytes())
        assert (EmbeddingGenerator.MODEL_ID, digest.hexdigest()[:16]) == (
            "dsp3-1000",
            "754068989ccfe918",
        )
