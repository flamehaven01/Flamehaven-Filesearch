"""1.10.1: a version without fixes says so and does not open itself to others."""

import pytest
import uvicorn
from fastapi.testclient import TestClient

from flamehaven_filesearch import api, old_python

ALLOW = "FLAMEHAVEN_ALLOW_UNSUPPORTED_PYTHON"


@pytest.fixture(autouse=True)
def old(monkeypatch):
    monkeypatch.setattr(old_python, "_old", lambda: True)


@pytest.fixture
def started(monkeypatch):
    runs = []
    monkeypatch.setattr(uvicorn, "run", lambda app, **about: runs.append(about["host"]))
    monkeypatch.setattr("sys.argv", ["flamehaven-api"])
    monkeypatch.delenv("HOST", raising=False)
    monkeypatch.delenv(ALLOW, raising=False)
    return runs


@pytest.mark.parametrize("host", [None, "0.0.0.0", "::", "192.168.0.5", "a.example"])
def test_no_server_for_others(started, monkeypatch, host):
    if host:
        monkeypatch.setenv("HOST", host)
    with pytest.raises(SystemExit, match="Python 3.11 or newer"):
        api.main()
    assert started == []
    monkeypatch.setenv(ALLOW, "1")
    api.main()
    assert started == [host or "0.0.0.0"]


@pytest.mark.parametrize("host", ["127.0.0.1", "::1", "localhost"])
def test_this_computer_may_use_it(started, monkeypatch, host):
    monkeypatch.setenv("HOST", host)
    api.main()
    assert started == [host]


def test_a_newer_python_is_left_alone(started, monkeypatch, caplog):
    monkeypatch.setattr(old_python, "_old", lambda: False)
    api.main()
    old_python.warn("1.10.1")
    assert started == ["0.0.0.0"]
    assert "gets no fixes" not in caplog.text


def test_every_start_warns(caplog):
    with TestClient(api.app):
        pass
    assert "gets no fixes" in caplog.text
    assert old_python.WARNING[:20] in caplog.text


@pytest.mark.parametrize("address", ["/metrics", "/api/metrics", "/prometheus"])
def test_metrics_need_a_key_also_on_this_computer(
    key_manager, test_api_key, monkeypatch, address
):
    monkeypatch.setenv("FLAMEHAVEN_ADMIN_KEY", "admin_test_key_12345")
    local = TestClient(api.app, base_url="http://127.0.0.1", client=("127.0.0.1", 1))
    assert local.get(address).status_code == 404
    monkeypatch.setenv("FLAMEHAVEN_METRICS_ENABLED", "1")
    assert local.get(address).status_code == 403
    for key in (test_api_key, "admin_test_key_12345"):
        headers = {"Authorization": f"Bearer {key}"}
        assert local.get(address, headers=headers).status_code == 200
    monkeypatch.setenv("FLAMEHAVEN_METRICS_LOCAL_ACCESS", "1")
    assert local.get(address).status_code == 200
