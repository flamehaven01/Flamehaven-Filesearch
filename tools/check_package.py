#!/usr/bin/env python3
"""
Use a built package, or a running server, the way a new user does.

    python tools/check_package.py wheel dist/*.whl     install, serve, upload, restart
    python tools/check_package.py upgrade dist/*.whl   from the newest version on PyPI
    python tools/check_package.py fill URL             upload to a server (ADMIN_KEY)
    python tools/check_package.py find URL             ... and find it, e.g. after a restart
"""

import json
import os
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
import venv
from pathlib import Path

ADMIN = os.environ.get("ADMIN_KEY", "admin-key-of-the-package-check")
TEXT = "The Lindholm bridge was opened in 1907 and is 412 metres long."
QUESTION = "When was the Lindholm bridge opened?"
DOCX = """
import docx
d = docx.Document(); d.add_paragraph({text!r}); d.save({path!r})
"""
OLD = """
import sys
from flamehaven_filesearch import Config, FlamehavenFileSearch
fs = FlamehavenFileSearch(config=Config(persist_path=sys.argv[1]), allow_offline=True)
for path in sys.argv[2:]:
    assert fs.upload_file(path, store_name="bridges")["status"] == "success"
"""
NEW = """
import sys
from flamehaven_filesearch import Config, FlamehavenFileSearch
for start in (1, 2):
    config = Config(persist_path=sys.argv[1])
    fs = FlamehavenFileSearch(config=config, allow_offline=True)
    titles = sorted(d["title"] for d in fs._local_store_docs["bridges"])
    assert titles == sorted(sys.argv[3:]), titles
    for mode in ("keyword", "semantic", "hybrid"):
        found = fs.search(sys.argv[2], store_name="bridges", search_mode=mode)
        assert "1907" in found["answer"], (start, mode, found)
"""


def call(url, path, key=ADMIN, body=None, kind="application/json"):
    data = json.dumps(body).encode() if isinstance(body, dict) else body
    headers = {"Authorization": f"Bearer {key}", "Content-Type": kind}
    request = urllib.request.Request(url + path, data, headers)
    with urllib.request.urlopen(request, timeout=60) as answer:
        return json.loads(answer.read())


def wait_for(url, process=None):
    for _ in range(120):
        try:
            return call(url, "/health")
        except (OSError, ValueError):
            if process and process.poll() is not None:
                break
            time.sleep(0.5)
    raise SystemExit("the server did not start")


def user_key(url):
    body = {"name": "check", "permissions": ["upload", "search", "stores"]}
    return call(url, "/api/admin/keys", body=body)["key"]


def fill(url, files):
    key = user_key(url)
    call(url, "/api/stores", key, {"name": "bridges"})
    for path in files:
        head = 'Content-Disposition: form-data; name="{}"'
        body = (
            f"--X\r\n{head.format('store')}\r\n\r\nbridges\r\n"
            f"--X\r\n{head.format('file')}; filename=\"{path.name}\"\r\n\r\n"
        ).encode() + path.read_bytes()
        kind = "multipart/form-data; boundary=X"
        got = call(url, "/api/upload/single", key, body + b"\r\n--X--\r\n", kind)
        assert got["status"] == "success" and got["persisted"], got


def find(url, count):
    key = user_key(url)
    for mode in ("keyword", "semantic", "hybrid"):
        body = {"query": QUESTION, "store_name": "bridges", "search_mode": mode}
        got = call(url, "/api/search", key, body)
        assert "1907" in got["answer"] and len(got["sources"]) == count, got


def environment(folder, *packages):
    venv.create(folder, with_pip=True)
    scripts = folder / ("Scripts" if os.name == "nt" else "bin")
    install(scripts, *packages)
    return scripts


def install(scripts, *packages):
    command = [str(scripts / "python"), "-m", "pip", "install", "-q", *packages]
    subprocess.run(command, check=True)


def documents(folder, scripts):
    text, word = folder / "bridge.txt", folder / "bridge.docx"
    text.write_text(TEXT, encoding="utf-8")
    code = DOCX.format(text=f"{TEXT} It has two towers.", path=str(word))
    subprocess.run([str(scripts / "python"), "-c", code], check=True)
    return [text, word]


def check_wheel(wheel, folder):
    scripts = environment(folder / "venv", f"{wheel}[api,parsers]")
    files = documents(folder, scripts)
    url = "http://127.0.0.1:8765"
    env = {k: v for k, v in os.environ.items() if not k.endswith("_API_KEY")}
    env.pop("LLM_PROVIDER", None)
    env.update(HOST="127.0.0.1", PORT="8765", FLAMEHAVEN_ADMIN_KEY=ADMIN)
    env.update(PERSIST_PATH=str(folder / "index"))
    for start in (1, 2):
        command = [str(scripts / "flamehaven-api")]
        server = subprocess.Popen(command, cwd=str(folder), env=env)
        try:
            version = wait_for(url, server)["version"]
            assert f"-{version}-" in wheel.name, (version, wheel.name)
            if start == 1:
                fill(url, files)
            find(url, len(files))
        finally:
            stop(server)


def stop(server):
    if os.name == "nt":  # flamehaven-api.exe starts Python as a second process
        command = ["taskkill", "/T", "/F", "/PID", str(server.pid)]
        subprocess.run(command, stdout=subprocess.DEVNULL)
    server.kill()
    server.wait()


def check_upgrade(wheel, folder):
    scripts = environment(folder / "venv", "flamehaven-filesearch[parsers]", "numpy")
    files = documents(folder, scripts)
    python, index = str(scripts / "python"), str(folder / "index")
    old = [python, "-c", OLD, index, *map(str, files)]
    subprocess.run(old, check=True, cwd=str(folder))
    install(scripts, f"{wheel}[parsers]")
    new = [python, "-c", NEW, index, QUESTION, *(path.name for path in files)]
    subprocess.run(new, check=True, cwd=str(folder))


def main():
    if len(sys.argv) != 3 or sys.argv[1] not in ("wheel", "upgrade", "fill", "find"):
        raise SystemExit(__doc__)
    what, target = sys.argv[1:]
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as name:
        folder = Path(name).resolve()
        if what == "wheel":
            check_wheel(Path(target).resolve(), folder)
        elif what == "upgrade":
            check_upgrade(Path(target).resolve(), folder)
        else:
            wait_for(target)
            text = folder / "bridge.txt"
            text.write_text(TEXT, encoding="utf-8")
            if what == "fill":
                fill(target, [text])
            find(target, 1)
    print(f"{what}: ok")


if __name__ == "__main__":
    main()
