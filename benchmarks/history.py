"""One line of JSON per run, appended to benchmarks/history.jsonl."""

import hashlib
import json
import os
import platform
import subprocess
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def history_file() -> Path:
    default = ROOT / "benchmarks" / "history.jsonl"
    return Path(os.getenv("FLAMEHAVEN_BENCH_HISTORY") or default)


def _git(*args):
    try:
        done = subprocess.run(
            ["git", *args], cwd=str(ROOT), capture_output=True, text=True, timeout=30
        )
    except (OSError, subprocess.SubprocessError):
        return ""
    return done.stdout.strip() if done.returncode == 0 else ""


def code_version(root: Path = ROOT, ref: str = "") -> dict:
    """Which code ran. `code` tells uncommitted states of one commit apart."""
    digest = hashlib.sha256()
    for path in sorted((root / "flamehaven_filesearch").rglob("*.py")):
        digest.update(path.relative_to(root).as_posix().encode())
        digest.update(path.read_bytes().replace(b"\r\n", b"\n"))
    return {
        "commit": _git("rev-parse", "--short", (ref or "HEAD") + "^{commit}"),
        "uncommitted": not ref
        and bool(_git("status", "--porcelain", "--", "flamehaven_filesearch")),
        "code": digest.hexdigest()[:12],
    }


def machine() -> dict:
    try:
        import numpy

        numpy_version = numpy.__version__
    except ImportError:
        numpy_version = None
    return {
        "python": platform.python_version(),
        "numpy": numpy_version,
        "system": f"{platform.system()} {platform.release()}",
        "cpus": os.cpu_count(),
    }


def record(kind: str, result: dict, **about) -> dict:
    version = json.loads(os.getenv("BENCH_VERSION") or "null")
    line = {
        "time": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "kind": kind,
        **(version or code_version()),
        **machine(),
        **about,
        "result": result,
    }
    path = history_file()
    with open(path, "a", encoding="utf-8", newline="\n") as handle:
        handle.write(json.dumps(line, ensure_ascii=False) + "\n")
    return line


def read() -> list:
    path = history_file()
    if not path.exists():
        return []
    with open(path, encoding="utf-8") as handle:
        return [json.loads(line) for line in handle if line.strip()]
