"""The pages in frontend/dashboard, as the server hands them out."""

import re
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1] / "frontend" / "dashboard"
PAGES = sorted(ROOT.glob("*.html"))
SCRIPTS = sorted(ROOT.glob("assets/*.js"))
WRITTEN = [*PAGES, *SCRIPTS, *ROOT.glob("assets/*.css"), *ROOT.glob("assets/*.svg")]


def _text(path):
    return path.read_text(encoding="utf-8")


def _named(paths):
    return pytest.mark.parametrize("path", paths, ids=lambda path: path.name)


def test_the_address_in_the_readme_opens_the_search(client):
    page = client.get("/dashboard/")
    assert page.status_code == 200
    assert 'id="search"' in page.text


@pytest.mark.parametrize(
    "old, new",
    [
        ("/dashboard/search.html", "/dashboard/"),
        ("/dashboard/upload.html", "/dashboard/documents.html"),
        ("/dashboard/landing.html", "/dashboard/server.html"),
        ("/dashboard/cache.html", "/dashboard/server.html"),
        ("/dashboard/metrics.html", "/dashboard/server.html"),
        ("/dashboard/admin.html", "/dashboard/keys.html"),
        ("/admin/dashboard", "/dashboard/keys.html"),
        ("/admin/health-check", "/dashboard/server.html"),
    ],
)
def test_old_addresses_lead_to_the_new_pages(client, old, new):
    page = client.get(old)
    assert page.status_code == 200
    assert page.url.path == new


@_named(WRITTEN)
def test_nothing_comes_from_another_server(path):
    found = re.findall(r"(?:https?:)?//[\w-]+\.[\w.-]+", _text(path))
    assert set(found) <= {"http://www.w3.org"}  # the name of the SVG format


def test_the_browser_refuses_other_servers_and_inline_scripts(client):
    policy = client.get("/dashboard/").headers["Content-Security-Policy"]
    assert policy == "default-src 'self'; frame-ancestors 'none';"


@_named(PAGES)
def test_pages_work_under_that_policy(path):
    text = _text(path)
    assert (
        re.findall(r"<style|\sstyle=|\son\w+=|<script(?! type=.module. src=)", text)
        == []
    )


@_named(PAGES)
def test_every_file_of_a_page_is_there(client, path):
    links = set(re.findall(r'(?:href|src)="([^"#]+)', _text(path)))
    assert len(links) > 8
    missing = [
        link
        for link in links
        if client.get(link if link[0] == "/" else f"/dashboard/{link}").status_code
        == 404
    ]
    # /prometheus answers 404 unless metrics are switched on
    assert set(missing) <= {"/prometheus"}


def test_every_icon_is_in_the_file():
    drawn = set(re.findall(r'<symbol id="(\w+)"', _text(ROOT / "assets/icons.svg")))
    used = set()
    for path in [*PAGES, *SCRIPTS]:
        used.update(re.findall(r'icons\.svg#(\w+)|\bicon\("(\w+)"\)', _text(path)))
    assert {a or b for a, b in used} == drawn


def test_icon_files_are_well_formed():
    from xml.etree import ElementTree

    for path in ROOT.glob("assets/*.svg"):
        ElementTree.parse(path)


@_named(SCRIPTS)
def test_names_from_users_never_become_html(path):
    assert not re.search(r"innerHTML|outerHTML|insertAdjacentHTML", _text(path))


def test_every_address_a_script_calls_exists():
    from flamehaven_filesearch.api import app

    routes = {re.sub(r"\{.*?\}", "*", path) for path in app.openapi()["paths"]}
    routes.add("/api/metrics")  # the same as /metrics, left out of the API docs
    called = set()
    for path in SCRIPTS:
        text = re.sub(r"\$\{[^}]*\}", "*", _text(path))
        called.update(re.findall(r'["`](/(?:api/|health|metrics)[^"`?]*)', text))
    assert len(called) > 12
    assert sorted(called - routes) == []
