"""The documentation fits the code: links lead somewhere, versions agree."""

import importlib.util
import re
from pathlib import Path

import pytest

from flamehaven_filesearch import __version__

ROOT = Path(__file__).parent.parent
PAGES = [
    *(ROOT / f"{name}.md" for name in ("README", "CHANGELOG", "CONTRIBUTING")),
    *(ROOT / f"{name}.md" for name in ("SECURITY", "ROADMAP")),
    *(ROOT / f"{name}/README.md" for name in ("benchmarks", "examples")),
    ROOT / "docs" / "PGVECTOR_TUNING.md",
    *sorted((ROOT / "docs" / "wiki").glob("*.md")),
]


def _text(path):
    return path.read_text(encoding="utf-8")


def _without_code(text):
    return re.sub(r"^ *```.*?^ *```", "", text, flags=re.S | re.M)


def _anchors(page):
    """The anchors that GitHub gives to the headings of a page."""
    found = set()
    for title in re.findall(r"^#+ +(.+?) *$", _without_code(_text(page)), re.M):
        title = re.sub(r"\[([^]]*)\]\([^)]*\)", r"\1", title).lower()
        found.add(re.sub(r"[^\w\- ]", "", title).replace(" ", "-"))
    return found


@pytest.mark.parametrize("page", PAGES, ids=lambda p: p.name)
def test_links_lead_somewhere(page):
    broken = []
    links = re.findall(r"\]\(([^)\s]+)\)|(?:src|href)=\"([^\"]+)\"", _text(page))
    for link in (a or b for a, b in links):
        if re.match(r"[a-z]+:", link):
            continue
        name, _, anchor = link.partition("#")
        target = (page.parent / name) if name else page
        if not target.exists():
            broken.append(link)
        elif anchor and target.suffix == ".md" and anchor not in _anchors(target):
            broken.append(link)
    assert broken == []


def test_versions_agree():
    places = {
        "pyproject.toml": r'^version = "([^"]+)"',
        "Dockerfile": r'^LABEL version="([^"]+)"',
        "CHANGELOG.md": r"^## \[(\d[^]]*)\]",
        "docs/wiki/API_Reference.md": r'"version": "([^"]+)"',
        "docs/wiki/Architecture.md": r"as of \*\*v([^*]+)\*\*",
        "docs/wiki/Production_Deployment.md": r"flamehaven-filesearch:([\d.]+)",
    }
    for page in (ROOT / "frontend" / "dashboard").glob("*.html"):
        places[f"frontend/dashboard/{page.name}"] = r">v(\d[^<]+)<"
    found = {
        name: re.search(pattern, _text(ROOT / name), re.M)
        for name, pattern in places.items()
    }
    assert {name: m and m.group(1) for name, m in found.items()} == {
        name: __version__ for name in places
    }


def test_every_setting_is_documented():
    settings = set()
    for path in (ROOT / "flamehaven_filesearch").rglob("*.py"):
        found = re.findall(r'(?:getenv|environ\.get)\(\s*"([A-Z0-9_]+)"', _text(path))
        settings.update(found)
    settings.discard("PYTEST_CURRENT_TEST")
    assert len(settings) > 50  # the pattern still finds them
    page = _text(ROOT / "docs" / "wiki" / "Configuration.md")
    assert sorted(name for name in settings if f"`{name}`" not in page) == []


def test_every_route_is_documented():
    pytest.importorskip("fastapi")
    from flamehaven_filesearch.api import app

    routes = [path for path in app.openapi()["paths"] if path.startswith("/api/")]
    assert len(routes) > 20
    page = _text(ROOT / "docs" / "wiki" / "API_Reference.md")
    assert sorted(path for path in routes if path not in page) == []


def test_no_hype():
    path = ROOT / "tools" / "slop_detector.py"
    spec = importlib.util.spec_from_file_location("slop_detector", path)
    detector = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(detector)
    found = [f for page in PAGES for f in detector._scan_single_file(page, ROOT, True)]
    assert [f for f in found if f["severity"] == "error"] == []
