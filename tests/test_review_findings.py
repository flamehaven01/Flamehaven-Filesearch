"""
What a review of v1.12.0 found: links that passed the filter, archives that were
unpacked unchecked, documents without text, two programs in one PERSIST_PATH, and
tokens that were meant for another program.
"""

import importlib.util
import os
import subprocess
import sys
import textwrap
import zipfile
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock

import jwt
import pytest

import flamehaven_filesearch.core as core
from flamehaven_filesearch.auth import OIDCIAMProvider
from flamehaven_filesearch.config import Config
from flamehaven_filesearch.core import FlamehavenFileSearch
from flamehaven_filesearch.guard import AnswerFilter
from flamehaven_filesearch.oauth import oauth_permissions, validate_oauth_token
from flamehaven_filesearch.persistence import (
    FlamehavenPersistence,
    PersistPathInUse,
    get_persistence,
)

# ---------------------------------------------------------------- links in answers


@pytest.mark.parametrize(
    "answer",
    [
        "_https://evil.test/?d=SECRET_",
        "__www.evil.test/SECRET__",
        "내용https://evil.test/?d=SECRET",
        "1https://evil.test/?d=SECRET",
        "_mailto:SECRET@evil.test_",
        "xmpp:SECRET@evil.test",
        "write to SECRET@evil.test.",
        "evil.com/https://evil.test/?d=SECRET",
        "evil.com//evil.test/?d=SECRET",
    ],
)
def test_no_way_around_the_link_filter(answer):
    assert "SECRET" not in AnswerFilter([]).whole(answer)
    assert "SECRET" not in "".join(AnswerFilter([]).stream(answer))


@pytest.mark.parametrize("before", ["", "내용", "("])
def test_host_without_protocol_is_cut_off_from_what_follows(before):
    answer = f"{before}evil.com/?d=x and evil.com:80/x"
    assert AnswerFilter([]).whole(answer) == (
        f"{before}evil.com /?d=x and evil.com:80 /x"
    )


@pytest.mark.parametrize(
    "answer",
    [
        "see _https://ok.test/a_ or 내용https://ok.test/a",
        "https://ok.test/b?u=other.com/x",
        "_Kim@corp.test_ and kim@CORP.test",
        "docs.ok.com/guide#top and ok.test/a",
        # no links
        "Node.js/Express, docs/a.md#b, 10.0.0.0/8, 1.12/1.11, 있다.그리고/또는",
        "[more](README.md#more)",
    ],
)
def test_addresses_of_the_documents_and_plain_text_stay(answer):
    document = (
        "https://ok.test/a https://ok.test/b?u=other.com/x kim@corp.test "
        "docs.ok.com/guide#top"
    )
    assert AnswerFilter([document]).whole(answer) == answer


# ----------------------------------------------------------------- archives, Gemini


@pytest.fixture
def gemini(monkeypatch):
    monkeypatch.setattr(core, "google_genai", MagicMock())
    searcher = FlamehavenFileSearch(config=Config(api_key="k", max_unpacked_size_mb=1))
    send = searcher.client.file_search_stores.upload_to_file_search_store
    send.return_value = SimpleNamespace(done=True)
    return searcher, send


def test_gemini_mode_refuses_an_archive_bomb(gemini, tmp_path):
    searcher, send = gemini
    bomb = tmp_path / "bomb.docx"
    with zipfile.ZipFile(bomb, "w", zipfile.ZIP_DEFLATED) as archive:
        archive.writestr("word/document.xml", b"a" * 3_000_000)
    result = searcher.upload_file(str(bomb))
    assert result["status"] == "error" and "MAX_UNPACKED_SIZE_MB" in result["message"]
    send.assert_not_called()


def test_gemini_mode_leaves_other_formats_to_google(gemini, tmp_path):
    searcher, send = gemini
    (tmp_path / "a.hwp").write_bytes(b"\xd0\xcf\x11\xe0\0\0\0")
    (tmp_path / "scan.pdf").write_bytes(b"%PDF-1.4 for Google to read")
    for name in ("a.hwp", "scan.pdf"):
        assert searcher.upload_file(str(tmp_path / name))["status"] == "success"
    assert send.call_count == 2


@pytest.mark.parametrize("mode", ["gemini", "postgres"])
def test_folder_that_is_not_used_is_not_locked(tmp_path, monkeypatch, mode):
    monkeypatch.setenv("PERSIST_PATH", str(tmp_path / "unused"))  # as in the image
    monkeypatch.setattr(core, "google_genai", MagicMock())
    database = MagicMock()
    database.list_store_names.return_value = []
    monkeypatch.setattr(core, "create_metadata_store", lambda config: database)
    config = Config(api_key="k", postgres_enabled=mode == "postgres")
    searcher = FlamehavenFileSearch(config=config, allow_offline=mode == "postgres")
    assert searcher._persistence is None and not (tmp_path / "unused").exists()


# ------------------------------------------------------------ documents without text


@pytest.fixture
def searcher():
    return FlamehavenFileSearch(config=Config(), allow_offline=True)


def _refused(searcher, path, word):
    result = searcher.upload_file(str(path))
    assert result["status"] == "error" and word in result["message"]
    assert "pip install" not in result["message"]
    assert searcher.search("anything", search_mode="hybrid")["sources"] == []


def test_pdf_without_text_is_refused_with_the_reason(searcher, tmp_path):
    pymupdf = pytest.importorskip("pymupdf")
    document = pymupdf.open()
    document.new_page()
    document.save(tmp_path / "scan.pdf")
    _refused(searcher, tmp_path / "scan.pdf", "OCR")
    document.save(
        tmp_path / "secret.pdf",
        encryption=pymupdf.PDF_ENCRYPT_AES_256,
        user_pw="a",
        owner_pw="b",
    )
    _refused(searcher, tmp_path / "secret.pdf", "password")
    (tmp_path / "broken.pdf").write_bytes(b"%PDF-1.4 not really")
    _refused(searcher, tmp_path / "broken.pdf", "damaged")


def test_pdf_reasons_without_pymupdf(searcher, tmp_path, monkeypatch):
    pypdf = pytest.importorskip("pypdf")
    monkeypatch.setitem(sys.modules, "pymupdf", None)
    writer = pypdf.PdfWriter()
    writer.add_blank_page(100, 100)
    writer.write(tmp_path / "scan.pdf")
    _refused(searcher, tmp_path / "scan.pdf", "OCR")
    (tmp_path / "broken.pdf").write_bytes(b"%PDF-1.4 not really")
    _refused(searcher, tmp_path / "broken.pdf", "damaged")


@pytest.mark.parametrize(
    "name, module",
    [("a.docx", "docx"), ("a.xlsx", "openpyxl"), ("a.pptx", "pptx")],
)
def test_broken_office_file_is_refused(searcher, tmp_path, name, module):
    pytest.importorskip(module)
    (tmp_path / name).write_bytes(b"PK garbage")
    _refused(searcher, tmp_path / name, "damaged")
    (tmp_path / name).write_bytes(b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1 encrypted")
    _refused(searcher, tmp_path / name, "password")


def test_broken_version_does_not_replace_the_good_one(searcher, tmp_path):
    docx = pytest.importorskip("docx")
    path = tmp_path / "a.docx"
    document = docx.Document()
    document.add_paragraph("Apples are red.")
    document.save(path)
    assert searcher.upload_file(str(path))["status"] == "success"
    path.write_bytes(b"PK half of it")
    assert searcher.upload_file(str(path))["status"] == "error"
    assert "Apples" in searcher.search("apples")["answer"]


def test_missing_parser_is_still_named(searcher, tmp_path, monkeypatch):
    monkeypatch.setitem(sys.modules, "docx", None)
    (tmp_path / "a.docx").write_bytes(b"PK anything")
    result = searcher.upload_file(str(tmp_path / "a.docx"))
    assert result["status"] == "success" and "pip install" in result["message"]


def test_watcher_does_not_send_a_refused_file_again_and_again(tmp_path, monkeypatch):
    requests = pytest.importorskip("requests")
    path = Path(__file__).parent.parent / "tools" / "watch_ingest.py"
    spec = importlib.util.spec_from_file_location("watch_ingest", path)
    watcher = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(watcher)
    (tmp_path / "scan.pdf").write_bytes(b"%PDF")
    sent = []

    def post(*args, **kwargs):
        sent.append(1)
        return SimpleNamespace(status_code=400, text="no text")

    monkeypatch.setattr(requests, "post", post)
    for _ in range(2):
        files = {tmp_path / "scan.pdf"}
        assert watcher._flush("http://x", "k", "s", tmp_path, files) == set()
    assert len(sent) == 1


@pytest.mark.parametrize("mode", ["keyword", "hybrid", "semantic"])
@pytest.mark.parametrize("question", ["holiday", "holiday picture of the beach"])
def test_answer_says_that_there_is_no_text(searcher, tmp_path, mode, question):
    (tmp_path / "holiday.txt").write_bytes(b"")
    searcher.upload_file(str(tmp_path / "holiday.txt"))
    result = searcher.search(question, search_mode=mode)
    assert result["answer"].startswith("No text could be read") or not result["sources"]
    assert "fusion" not in result["answer"]


# ------------------------------------------------------------ one process per folder

_OTHER = """
import sys
from flamehaven_filesearch.persistence import FlamehavenPersistence, PersistPathInUse
try:
    kept = FlamehavenPersistence(sys.argv[1])
except PersistPathInUse as exc:
    print("refused", exc)
else:
    print("open", flush=True)
    if len(sys.argv) > 2:
        input()
"""


def _other_process(folder):
    command = [sys.executable, "-c", _OTHER, str(folder)]
    return subprocess.run(command, capture_output=True, text=True, timeout=60).stdout


def test_folder_is_for_one_process(tmp_path):
    mine = FlamehavenPersistence(str(tmp_path))
    told = _other_process(tmp_path)
    assert told.startswith("refused") and f"process {os.getpid()}" in told
    again = FlamehavenPersistence(str(tmp_path))  # the same process may
    mine.release()
    assert _other_process(tmp_path).startswith("refused")
    again.release()
    again.release()  # does nothing
    assert _other_process(tmp_path).startswith("open")


def test_lock_ends_with_a_killed_process(tmp_path):
    command = [sys.executable, "-c", _OTHER, str(tmp_path), "stay"]
    pipes = {"stdin": subprocess.PIPE, "stdout": subprocess.PIPE, "text": True}
    with subprocess.Popen(command, **pipes) as other:
        assert other.stdout.readline() == "open\n"
        with pytest.raises(PersistPathInUse):
            get_persistence(str(tmp_path))
        other.kill()
        other.wait()
    assert (tmp_path / ".lock").exists()
    get_persistence(str(tmp_path)).release()


def test_closed_searcher_frees_the_folder(tmp_path):
    config = Config(persist_path=str(tmp_path))
    searcher = FlamehavenFileSearch(config=config, allow_offline=True)
    assert _other_process(tmp_path).startswith("refused")
    searcher.close()
    assert _other_process(tmp_path).startswith("open")


@pytest.mark.skipif(not hasattr(os, "fork"), reason="needs fork")
def test_forked_child_does_not_keep_the_lock(tmp_path):
    script = textwrap.dedent(
        """
        import os, sys, time
        from flamehaven_filesearch.persistence import *
        mine = FlamehavenPersistence(sys.argv[1])
        child = os.fork()
        if child:
            os.waitpid(child, 0)
        else:
            try:
                FlamehavenPersistence(sys.argv[1])
            except PersistPathInUse:
                print("refused", flush=True)
            os._exit(0)
        """
    )
    command = [sys.executable, "-c", script, str(tmp_path)]
    done = subprocess.run(command, capture_output=True, text=True, timeout=60)
    assert done.stdout == "refused\n"


@pytest.mark.skipif(os.name == "nt", reason="flock")
def test_file_system_without_locks_works_as_before(tmp_path, monkeypatch, caplog):
    import errno
    import fcntl

    def flock(*args):
        raise OSError(errno.ENOLCK, "No locks available")

    monkeypatch.setattr(fcntl, "flock", flock)
    store = FlamehavenPersistence(str(tmp_path))
    assert store.save_store("a", [{"uri": "x"}], {})
    assert "is not locked" in caplog.text


def test_lock_of_another_user_is_respected(tmp_path, monkeypatch):
    def denied(path, *args):
        raise PermissionError(13, "Permission denied")

    (tmp_path / "stores").mkdir()
    monkeypatch.setattr(os, "open", denied)
    FlamehavenPersistence(str(tmp_path)).release()  # only the folder is read-only
    (tmp_path / ".lock").write_bytes(b"")
    with pytest.raises(PersistPathInUse, match="another user"):
        FlamehavenPersistence(str(tmp_path))


def test_server_waits_for_the_folder_and_then_stops(tmp_path, monkeypatch):
    from flamehaven_filesearch import api

    config = Config(persist_path=str(tmp_path))
    real, calls = api.FlamehavenFileSearch, []

    def busy_once(**kwargs):
        calls.append(1)
        if len(calls) == 1:
            raise PersistPathInUse("busy")
        return real(**kwargs)

    monkeypatch.setattr(api, "FlamehavenFileSearch", busy_once)
    api._open_searcher(config).close()
    assert len(calls) == 2

    monkeypatch.setattr(api, "_FOLDER_WAIT_SEC", 0)
    calls.clear()
    with pytest.raises(PersistPathInUse):
        api._init_searcher(config)


# ------------------------------------------------------------------- OAuth and OIDC

SECRET = "a-shared-secret-that-is-long-enough-for-hs256"


def _token(**claims):
    return jwt.encode({"sub": "eve", "roles": ["admin"], **claims}, SECRET, "HS256")


def _config(**settings):
    return Config(oauth_enabled=True, oauth_jwt_secret=SECRET, **settings)


@pytest.mark.parametrize("audience", [None, ""])
def test_token_for_another_program_is_refused(audience, caplog):
    config = _config(oauth_audience=audience)
    assert validate_oauth_token(_token(aud="other-app"), config) is None
    assert "OAUTH_AUDIENCE" in caplog.text and "other-app" in caplog.text
    assert validate_oauth_token(_token(), config).subject == "eve"


def test_audience_that_is_set_is_required():
    config = _config(oauth_audience="filesearch")
    assert validate_oauth_token(_token(aud=["filesearch", "b"]), config)
    assert validate_oauth_token(_token(aud="other-app"), config) is None
    assert validate_oauth_token(_token(), config) is None


def test_oidc_admin_token_for_another_program_is_refused(caplog):
    provider = OIDCIAMProvider(SECRET, None, None)
    assert provider.validate_admin_token(_token(aud="other-app")) is None
    assert "FLAMEHAVEN_OIDC_AUDIENCE" in caplog.text
    assert provider.validate_admin_token(_token()) == "eve"


@pytest.mark.parametrize("role", ["admin", "filesearch-admin", "fs-admin"])
def test_only_the_configured_roles_are_admin(monkeypatch, role):
    info = validate_oauth_token(_token(roles=[role]), _config())
    monkeypatch.delenv("OAUTH_REQUIRED_ROLES", raising=False)
    assert oauth_permissions(info, Config.from_env()) == ["admin"]
    for roles in ("ops", ""):
        monkeypatch.setenv("OAUTH_REQUIRED_ROLES", roles)
        assert oauth_permissions(info, Config.from_env()) == []


# ------------------------------------------------------------------- default model


def test_default_model_of_ollama_exists():
    # https://ollama.com/library/gemma4/tags has no 27b
    assert Config().local_model == Config.from_env().local_model == "gemma4:26b"
