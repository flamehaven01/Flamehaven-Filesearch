"""PERSIST_PATH: an upload writes only its document, and nothing is ever lost."""

import json
import logging
import os
import sqlite3
import subprocess
import sys
import time
from contextlib import closing

import pytest

from flamehaven_filesearch import FlamehavenFileSearch
from flamehaven_filesearch.config import Config
from flamehaven_filesearch.persistence import FlamehavenPersistence


def _doc(number, text="text"):
    return {"uri": f"u{number}", "title": f"{number}.txt", "content": text}


def _atoms(number, text="part"):
    return {f"u{number}#{i}": {"content": f"{text} {i}"} for i in range(2)}


def _state(root, store="s1"):
    """What a new start reads; atoms as a list to compare their order too."""
    docs, atoms = FlamehavenPersistence(str(root)).load_store(store)
    return docs, list(atoms.items())


def _files(root):
    return sorted(p.name for p in (root / "stores").iterdir())


def _write_old(root, name, docs, atoms):
    """A store as v1.7.0 wrote it."""
    path = root / "stores" / f"{name}_docs.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    data = {"schema_version": 1, "store_name": name, "docs": docs, "atoms": atoms}
    path.write_text(json.dumps(data), encoding="utf-8")
    return path


class Spy:
    """Counts the rows that are written."""

    def __init__(self, monkeypatch):
        self.rows = 0
        real = sqlite3.connect
        spy = self

        class Connection(sqlite3.Connection):
            def close(self):
                spy.rows += self.total_changes
                super().close()

        def connect(*args, **kwargs):
            return real(*args, factory=Connection, **kwargs)

        monkeypatch.setattr(sqlite3, "connect", connect)


class TestOnlyChanges:
    def test_an_upload_writes_only_its_document(self, tmp_path, monkeypatch):
        saved = FlamehavenPersistence(str(tmp_path))
        docs = [_doc(i) for i in range(100)]
        atoms = {k: v for i in range(100) for k, v in _atoms(i).items()}
        assert saved.save_store("s1", docs, atoms)
        spy = Spy(monkeypatch)

        docs = [*docs, _doc(100)]
        atoms = {**atoms, **_atoms(100)}
        assert saved.save_store("s1", docs, atoms)
        assert 0 < spy.rows <= 6
        assert _state(tmp_path) == (docs, list(atoms.items()))

    def test_also_after_a_restart(self, tmp_path, monkeypatch):
        docs, atoms = [_doc(i) for i in range(100)], {}
        FlamehavenPersistence(str(tmp_path)).save_store("s1", docs, atoms)
        saved = FlamehavenPersistence(str(tmp_path))
        docs, atoms = saved.load_store("s1")
        spy = Spy(monkeypatch)
        assert saved.save_store("s1", [*docs, _doc(100)], _atoms(100))
        assert 0 < spy.rows <= 6
        assert _state(tmp_path) == ([*docs, _doc(100)], list(_atoms(100).items()))

    def test_replaced_and_removed_documents(self, tmp_path):
        saved = FlamehavenPersistence(str(tmp_path))
        docs = [_doc(i) for i in range(4)]
        atoms = {k: v for i in range(4) for k, v in _atoms(i).items()}
        saved.save_store("s1", docs, atoms)
        # as an upload does it: same place in the list, parts at the end
        docs = [docs[0], _doc(1, "new"), *docs[2:]]
        atoms = {k: v for k, v in atoms.items() if not k.startswith("u1#")}
        atoms.update(_atoms(1, "new"))
        saved.save_store("s1", docs, atoms)
        assert _state(tmp_path) == (docs, list(atoms.items()))
        saved.save_store("s1", docs[1:2], _atoms(1, "new"))
        assert _state(tmp_path) == (docs[1:2], list(_atoms(1, "new").items()))

    def test_old_text_is_gone_from_the_disk(self, tmp_path):
        saved = FlamehavenPersistence(str(tmp_path))
        others = [_doc(i) for i in range(5)]
        saved.save_store("s1", [_doc(9, "SECRET-1"), *others], {"a": {"c": "SECRET-1"}})
        saved.save_store("s1", [_doc(9, "public"), *others], {})
        for path in (tmp_path / "stores").iterdir():
            assert b"SECRET-1" not in path.read_bytes()


class TestNothingIsLost:
    def test_a_failed_save_is_made_up_for_by_the_next(self, tmp_path, monkeypatch):
        saved = FlamehavenPersistence(str(tmp_path))
        saved.save_store("s1", [_doc(0)], {})

        def full(*args, **kwargs):
            raise sqlite3.OperationalError("database or disk is full")

        with monkeypatch.context() as m:
            m.setattr(sqlite3, "connect", full)
            assert saved.save_store("s1", [_doc(0), _doc(1)], _atoms(1)) is False
        docs = [_doc(0), _doc(1), _doc(2)]
        assert saved.save_store("s1", docs, _atoms(1)) is True
        assert _state(tmp_path) == (docs, list(_atoms(1).items()))

    @pytest.mark.parametrize("damage", ["deleted", "destroyed", "another one"])
    def test_file_changed_while_running(self, tmp_path, damage):
        saved = FlamehavenPersistence(str(tmp_path / "a"))
        docs = [_doc(i) for i in range(3)]
        saved.save_store("s1", docs, {})
        (path,) = (tmp_path / "a" / "stores").iterdir()
        if damage == "deleted":
            path.unlink()
        elif damage == "destroyed":
            path.write_bytes(b"no database" * 1000)
        else:
            other = FlamehavenPersistence(str(tmp_path / "a"))
            other.save_store("s1", [_doc(7)], {})
        docs.append(_doc(3))
        assert saved.save_store("s1", docs, {})
        assert _state(tmp_path / "a") == (docs, [])

    def test_killed_while_saving(self, tmp_path):
        """Each start finds a complete state: all that was reported as saved."""
        code = (
            "import sys; from flamehaven_filesearch.persistence import *\n"
            "p = FlamehavenPersistence(sys.argv[1]); docs, atoms = p.load_store('s1')\n"
            "docs = list(docs); n = len(docs)\n"
            "while True:\n"
            "    docs.append({'uri': f'u{n}', 'content': 'x' * 50000})\n"
            "    atoms = {**atoms, **{f'u{n}#{i}': {'content': 'y'} for i in range(9)}}\n"
            "    assert p.save_store('s1', docs, atoms); n += 1; print(n, flush=True)\n"
        )
        reported = 0
        for pause in (0.0, 0.013, 0.031):
            child = subprocess.Popen(
                [sys.executable, "-c", code, str(tmp_path)], stdout=subprocess.PIPE
            )
            for _ in range(5):
                reported = int(child.stdout.readline())
            time.sleep(pause)
            child.kill()
            reported = max([reported, *map(int, child.stdout.read().split())])
            child.stdout.close()
            child.wait()
            docs, atoms = _state(tmp_path)
            assert len(docs) >= reported and len(atoms) == 9 * len(docs)
            assert [d["uri"] for d in docs] == [f"u{i}" for i in range(len(docs))]

    def test_store_names_that_differ_in_case_only(self, tmp_path):
        saved = FlamehavenPersistence(str(tmp_path))
        names = ["Team", "team", "TEAM", "^team", "\u00c9t\u00e9", "\u00e9t\u00e9"]
        for i, name in enumerate(names):
            saved.save_store(name, [_doc(i)], {})
        again = FlamehavenPersistence(str(tmp_path))
        assert again.list_persisted_stores() == sorted(names)
        for i, name in enumerate(names):
            assert again.load_store(name)[0] == [_doc(i)]


class TestStoresOfOlderVersions:
    def test_taken_over_once(self, tmp_path):
        docs, atoms = [_doc(0), _doc(1)], _atoms(0)
        old = _write_old(tmp_path, "s1", docs, atoms)
        assert FlamehavenPersistence(str(tmp_path)).list_persisted_stores() == ["s1"]
        assert _state(tmp_path) == (docs, list(atoms.items()))
        assert not old.exists() and len(_files(tmp_path)) == 1
        assert _state(tmp_path) == (docs, list(atoms.items()))

    def test_no_space_for_the_new_file(self, tmp_path, monkeypatch):
        old = _write_old(tmp_path, "s1", [_doc(0)], {})
        saved = FlamehavenPersistence(str(tmp_path))
        real = sqlite3.connect

        def full(*args, **kwargs):
            raise sqlite3.OperationalError("database or disk is full")

        monkeypatch.setattr(sqlite3, "connect", full)
        assert saved.load_store("s1")[0] == [_doc(0)]
        assert old.exists() and saved.has_store("s1")
        monkeypatch.setattr(sqlite3, "connect", real)
        assert _state(tmp_path)[0] == [_doc(0)]
        assert not old.exists()

    def test_written_by_an_old_version_afterwards(self, tmp_path, caplog):
        """Someone went back to v1.7.0 for a while: neither file is deleted."""
        FlamehavenPersistence(str(tmp_path)).save_store("s1", [_doc(0)], {})
        old = _write_old(tmp_path, "s1", [_doc(1)], {})
        data = old.read_bytes()
        with caplog.at_level(logging.ERROR):
            assert _state(tmp_path)[0] == [_doc(0)]
        (kept,) = [p for p in old.parent.iterdir() if p.read_bytes() == data]
        assert kept.name in caplog.text
        assert _state(tmp_path)[0] == [_doc(0)]

    @pytest.mark.parametrize("old_version", [True, False])
    def test_killed_during_the_first_save(self, tmp_path, old_version):
        """A new file without one complete save is no store."""
        stores = tmp_path / "stores"
        stores.mkdir()
        code = (
            "import os, sqlite3, sys\n"
            "db = sqlite3.connect(sys.argv[1], isolation_level=None)\n"
            "db.execute('PRAGMA cache_size = 1')\n"  # writes before the end
            "db.execute('BEGIN')\n"
            "db.execute('CREATE TABLE docs (id INTEGER PRIMARY KEY, data)')\n"
            "for i in range(500):\n"
            "    db.execute('INSERT INTO docs VALUES (?, ?)', (i, 'x' * 5000))\n"
            "os._exit(0)\n"
        )
        new = stores / "s1_docs.db"
        subprocess.run([sys.executable, "-c", code, str(new)], check=True)
        assert new.stat().st_size > 5000 and len(_files(tmp_path)) == 2
        docs = [_doc(0)] if old_version else []
        if old_version:
            _write_old(tmp_path, "s1", docs, {})
        assert _state(tmp_path) == (docs, [])
        assert _files(tmp_path) == (["s1_docs.db"] if old_version else [])

    def test_new_file_is_damaged(self, tmp_path):
        FlamehavenPersistence(str(tmp_path)).save_store("s1", [_doc(0)], {})
        (new,) = (tmp_path / "stores").iterdir()
        new.write_bytes(new.read_bytes()[:5000])
        old = _write_old(tmp_path, "s1", [_doc(1)], {})
        contents = {new.read_bytes(), old.read_bytes()}
        assert _state(tmp_path) == ([], [])
        assert {p.read_bytes() for p in old.parent.iterdir()} == contents

    def test_deleted_store_does_not_come_back(self, tmp_path):
        _write_old(tmp_path, "s1", [_doc(0)], {})
        assert FlamehavenPersistence(str(tmp_path)).delete_store("s1") is True
        assert _files(tmp_path) == []


def test_upload_search_and_restart(tmp_path):
    def start():
        config = Config(api_key=None, persist_path=str(tmp_path / "data"))
        return FlamehavenFileSearch(config=config, allow_offline=True)

    fs = start()
    for i in range(3):
        path = tmp_path / f"{i}.txt"
        path.write_text(f"Sample {i} weighs {i + 11} grams. " * 60, encoding="utf-8")
        assert fs.upload_file(str(path), "Lab")["persisted"] is True
    path.write_text("Sample 2 weighs 99 grams. " * 60, encoding="utf-8")
    fs.upload_file(str(path), "Lab")
    before = [fs.search("sample weighs", "Lab", search_mode=m) for m in ("keyword",)]
    after = [
        start().search("sample weighs", "Lab", search_mode=m) for m in ("keyword",)
    ]
    assert [a["answer"] for a in after] == [b["answer"] for b in before]
    assert "99 grams" in after[0]["answer"] and "13 grams" not in after[0]["answer"]


def test_no_open_file_is_left(tmp_path):
    saved = FlamehavenPersistence(str(tmp_path))
    saved.save_store("s1", [_doc(0)], {})
    saved.load_store("s1")
    (path,) = (tmp_path / "stores").iterdir()
    os.rename(path, path.with_name("moved.db"))  # fails on Windows if it is open
    with closing(sqlite3.connect(str(path.with_name("moved.db")))) as db:
        assert db.execute("PRAGMA integrity_check").fetchone() == ("ok",)
