"""
Measure this checkout, or an older version with --ref, and record the result.

    python benchmarks/run.py accuracy            right document for known questions
    python benchmarks/run.py paths               the answer, on every way to search
    python benchmarks/run.py speed               upload and search times
    python benchmarks/run.py dogfood [FOLDER]    a real server, used over HTTP
    python benchmarks/run.py attacks             known attacks on a real server
    python benchmarks/run.py tests               the whole test suite, in parallel
    python benchmarks/run.py show                what has been recorded

Every run adds one line to benchmarks/history.jsonl. See benchmarks/README.md.
"""

import argparse
import hashlib
import io
import json
import logging
import os
import random
import re
import shutil
import socket
import statistics
import subprocess
import sys
import tarfile
import tempfile
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from http.client import HTTPConnection, HTTPException
from pathlib import Path
from urllib import parse

import history

ROOT = history.ROOT
MODES = ("keyword", "semantic", "hybrid")
QUESTIONS = ROOT / "benchmarks" / "questions.json"


def percent(part, total):
    return round(100 * part / total, 1) if total else None


def times(seconds):
    """Median and slowest twentieth, in milliseconds."""
    ordered = sorted(s * 1000 for s in seconds)
    p95 = ordered[min(len(ordered) - 1, int(len(ordered) * 0.95))]
    return {"p50_ms": round(statistics.median(ordered), 1), "p95_ms": round(p95, 1)}


def file_of(source):
    """Name of the uploaded file a search result points to."""
    path = parse.unquote(source["uri"].split("#")[0].split("/", 3)[-1])
    return path.replace("\\", "/").rsplit("/", 1)[-1]


def files_of(result):
    return list(dict.fromkeys(file_of(s) for s in result.get("sources") or []))


def offline_search(**settings):
    from flamehaven_filesearch import Config, FlamehavenFileSearch

    settings.setdefault("embedding_provider", os.getenv("EMBEDDING_PROVIDER", "dsp"))
    settings.setdefault(
        "ollama_embedding_model",
        os.getenv("OLLAMA_EMBEDDING_MODEL", "embeddinggemma"),
    )
    return FlamehavenFileSearch(config=Config(**settings), allow_offline=True)


def name_of_vectors(searcher):
    """To tell runs with EMBEDDING_PROVIDER=ollama from the others."""
    vectors = searcher.embedding_generator
    return vectors.MODEL_ID if vectors.vector_dim != 1000 else "built-in"


# --------------------------------------------------------------------- accuracy


def accuracy(args, work):
    raw = QUESTIONS.read_bytes().replace(b"\r\n", b"\n")
    data = json.loads(raw.decode("utf-8"))
    for part in ("documents", "questions"):
        data[part] = [x for x in data[part] if x["set"] in args.sets]
    searcher = offline_search()
    for doc in data["documents"]:
        path = work / doc["name"]
        path.write_text(doc["text"], encoding="utf-8")
        answer = searcher.upload_file(str(path), store_name="bench")
        assert answer["status"] == "success", answer

    result, misses = {}, []
    for mode in MODES:
        ranks = {}
        unsure = {}
        missing = {}
        for item in data["questions"]:
            answer = searcher.search(
                item["question"], store_name="bench", search_mode=mode
            )
            found = files_of(answer)
            wanted = item["documents"]
            if wanted:
                places = [n for n, name in enumerate(found, 1) if name in wanted]
                rank = min(places, default=0)
            else:
                rank = 0 if found else 1  # right = nothing found
            groups = [item["set"] + "/" + item["kind"]]
            if wanted:
                groups.append(item["set"])
            for group in groups:
                ranks.setdefault(group, []).append(rank)
            flag = bool(answer.get("low_confidence"))
            named = bool(answer.get("missing_words"))
            state = "right" if wanted and rank == 1 else "wrong"
            for group in (state, f"{item['set']}/{state}"):
                unsure.setdefault(group, []).append(flag)
                missing.setdefault(group, []).append(named)
            if not wanted:
                unsure.setdefault(groups[0], []).append(flag)
                missing.setdefault(groups[0], []).append(named)
            if rank != 1:
                misses.append((mode, item, found[:3]))
        result[mode] = {
            group: {
                "questions": len(r),
                "first": percent(sum(x == 1 for x in r), len(r)),
                "top3": percent(sum(0 < x <= 3 for x in r), len(r)),
            }
            for group, r in sorted(ranks.items())
        }
        # a useful flag marks few right answers and most of the others; "wrong"
        # includes the questions that no document answers
        for name, flags in (("low_confidence", unsure), ("missing_words", missing)):
            name += "" if mode == "hybrid" else "_" + mode
            result[name] = {
                k: percent(sum(v), len(v)) for k, v in sorted(flags.items())
            }
    if args.misses:
        for mode, item, found in misses:
            print(mode, item["kind"], item["question"], item["documents"], found)
    return result, {
        "sets": args.sets,
        "vectors": name_of_vectors(searcher),
        "questions": hashlib.sha256(raw).hexdigest()[:12],
    }


# ------------------------------------------------------------------------ paths


class Reader:
    """In place of a language model: keeps what it was given to read."""

    provider_name = "reader"
    given = ""

    def generate(self, prompt, max_tokens, temperature):
        self.given = prompt.split("\n\nThe documents end here")[0]
        return "read"

    def stream(self, prompt, max_tokens, temperature):
        yield self.generate(prompt, max_tokens, temperature)


def paths(args, work):
    """
    Whether the sentence with the answer is in what each way to search hands over.

    The same long documents and questions for all: an answer without a model, what a
    model gets to read, and passages for an agent. EMBEDDING_PROVIDER=ollama measures
    the vectors of a model, if Ollama runs here.
    """
    folder = ROOT / "benchmarks" / "long"
    data = json.loads((folder / "questions.json").read_text(encoding="utf-8"))
    files = sorted(p for p in folder.iterdir() if p.suffix in (".md", ".txt"))
    asked = [(q["kind"], q["question"], q["answer"]) for q in data]
    for sentence, words in half_sentences(files, 150):
        asked.append(("half_remembered", words, sentence))
    # Given by hand, as the server does it: LLM_PROVIDER would need a real one
    searcher = offline_search()
    for path in files:
        assert searcher.upload_file(str(path), "bench")["status"] == "success"
    reader = searcher._llm_provider = Reader()

    def without_model(question, mode):
        searcher._use_provider_rag = False
        found = searcher.search(question, "bench", search_mode=mode)
        return " ".join(part["text"] for part in found.get("passages") or [])

    def for_model(question, mode):
        searcher._use_provider_rag = True
        if mode == "stream":
            list(searcher.search_stream(question, "bench"))
        else:
            searcher.search(question, "bench", search_mode=mode)
        return reader.given

    def for_agent(question, count):
        found = searcher.find_passages(question, "bench")["passages"]
        return " ".join(part["text"] for part in found[:count])

    ways = {f"no model, {mode}": (without_model, mode) for mode in MODES}
    ways.update({f"model, {m}": (for_model, m) for m in (*MODES, "stream")})
    ways.update({f"agent, first {n}": (for_agent, n) for n in (5, 20)})
    result = {}
    for name, (way, argument) in ways.items():
        shown, signs = {}, []
        for kind, question, answer in asked:
            text = " ".join(way(question, argument).split())
            signs.append(len(text))
            shown.setdefault(kind, []).append(" ".join(answer.split()) in text)
            if args.misses and not shown[kind][-1] and kind != "half_remembered":
                print(name, "|", kind, "|", question)
        result[name] = {kind: percent(sum(v), len(v)) for kind, v in shown.items()}
        result[name]["signs"] = round(statistics.mean(signs))
        print(name, result[name])
    return result, {
        "vectors": name_of_vectors(searcher),
        "questions": hashlib.sha256(repr(asked).encode()).hexdigest()[:12],
    }


def half_sentences(files, count):
    """(a random sentence, six of its words in order)."""
    rng = random.Random(5)
    sentences = []
    for path in files:
        text = path.read_text(encoding="utf-8")
        parts = re.split(r"(?<=[.!?])\s+", text)
        sentences += [s for s in parts if 8 <= len(s.split()) < 40]
    for sentence in rng.sample(sentences, count):
        words = sentence.split()
        chosen = sorted(rng.sample(range(len(words)), 6))
        yield sentence, " ".join(words[i] for i in chosen)


# ------------------------------------------------------------------------ speed


def made_up_documents(count, folder):
    """The same text on every machine: 200 words each, common ones more often."""
    rng = random.Random(3)
    parts = "ka lo mi ter ran su vel dor pin gra sto fer lan qui bro ne tal wen".split()
    words = [
        "".join(rng.choice(parts) for _ in range(rng.randint(2, 4)))
        for _ in range(6000)
    ]
    weights = [1 / (i + 5) for i in range(len(words))]
    files = []
    for number in range(count):
        path = folder / f"doc{number:05d}.txt"
        path.write_text(f"doc{number} " + " ".join(rng.choices(words, weights, k=200)))
        files.append(path)
    return files, lambda: " ".join(rng.choices(words[50:], k=3))


def speed(args, work):
    folder = work / "docs"
    folder.mkdir()
    files, question = made_up_documents(args.documents, folder)
    saved = str(work / "index")
    searcher = offline_search(persist_path=saved)

    def timed(call, *a, **k):
        start = time.perf_counter()
        answer = call(*a, **k)
        assert not isinstance(answer, dict) or answer["status"] == "success", answer
        return time.perf_counter() - start

    uploads = [
        timed(searcher.upload_file, str(path), store_name="bench") for path in files
    ]
    tail = max(10, len(files) // 10)
    result = {
        "upload_first_tenth": times(uploads[:tail]),
        "upload_last_tenth": times(uploads[-tail:]),
        "first_search_ms": round(
            1000 * timed(searcher.search, question(), store_name="bench"), 1
        ),
    }
    for mode in MODES:
        result[mode] = times(
            [
                timed(searcher.search, question(), store_name="bench", search_mode=mode)
                for _ in range(40)
            ]
        )
    result["restart_s"] = round(timed(offline_search, persist_path=saved), 2)
    return result, {"documents": args.documents}


# ---------------------------------------------------------------------- dogfood


class Server:
    """The real API server in its own process, folder and settings."""

    KEY = "sk_live_" + "benchmark-user-key-0001"  # v1.6.5 needs this beginning

    def __init__(self, work, **settings):
        self.work = work
        self.settings = settings
        self.connection = None
        with socket.socket() as sock:
            sock.bind(("127.0.0.1", 0))
            self.port = sock.getsockname()[1]
        self.start()

    def start(self):
        env = {
            **os.environ,
            "FAS_API_KEY": self.KEY,
            "PERSIST_PATH": str(self.work / "index"),
            "FLAMEHAVEN_DB_PATH": str(self.work / "keys.db"),
            "FLAMEHAVEN_USAGE_DB_PATH": str(self.work / "usage.db"),
            # documented settings: the defaults stop after 10 uploads a minute
            "UPLOAD_RATE_LIMIT": "100000/minute",
            "SEARCH_RATE_LIMIT": "100000/minute",
        }
        for name in ("GEMINI_API_KEY", "GOOGLE_API_KEY", "LLM_PROVIDER"):
            env.pop(name, None)
        env.update(self.settings)
        command = [sys.executable, "-m", "uvicorn", "flamehaven_filesearch.api:app"]
        self.log = open(self.work / "server.log", "ab")
        self.process = subprocess.Popen(
            command + ["--host", "127.0.0.1", "--port", str(self.port)],
            cwd=str(self.work),
            env=env,
            stdout=self.log,
            stderr=self.log,
        )
        for _ in range(240):
            try:
                if self.call("GET", "/health")[0] == 200:
                    return
            except OSError:
                pass
            if self.process.poll() is not None:
                break
            time.sleep(0.25)
        tail = (self.work / "server.log").read_text(errors="replace")[-2000:]
        raise RuntimeError("the server did not start:\n" + tail)

    def stop(self):
        self.hang_up()
        self.process.terminate()
        self.process.wait(30)
        self.log.close()

    def call(self, method, path, body=None, headers=None, key=KEY):
        headers = {"Authorization": "Bearer " + key, **(headers or {})}
        if isinstance(body, dict):
            body = json.dumps(body).encode()
            headers["Content-Type"] = "application/json"
        # One open connection, as browsers and HTTP libraries use it. On Windows a
        # connection that the server closes is sometimes reset before the answer.
        if self.connection is None:
            self.connection = HTTPConnection("127.0.0.1", self.port, timeout=120)
        try:
            self.connection.request(method, path, body, headers)
            answer = self.connection.getresponse()
            return answer.status, json.loads(answer.read() or b"{}")
        except (OSError, HTTPException):
            self.hang_up()
            raise

    def hang_up(self):
        if self.connection is not None:
            self.connection.close()
            self.connection = None

    def upload(self, name, content, store="dogfood"):
        mark = uuid.uuid4().hex
        head = 'Content-Disposition: form-data; name="{}"'
        body = (
            (
                f"--{mark}\r\n{head.format('store')}\r\n\r\n{store}\r\n"
                f"--{mark}\r\n{head.format('file')}; filename=\"{name}\"\r\n"
                "Content-Type: application/octet-stream\r\n\r\n"
            ).encode("utf-8")
            + content
            + f"\r\n--{mark}--\r\n".encode()
        )
        kind = {"Content-Type": f"multipart/form-data; boundary={mark}"}
        return self.call("POST", "/api/upload/single", body, kind)

    def search(self, question, mode="hybrid", store="dogfood", **more):
        body = {"query": question, "store_name": store, "search_mode": mode, **more}
        return self.call("POST", "/api/search", body)


def half_remembered(files, count):
    """
    Questions nobody chose by hand: six words, in order, from one random
    sentence. Every file with that sentence counts as a right answer.
    """
    rng = random.Random(11)
    texts = {}
    for path in files:
        if path.suffix.lower() in (".md", ".txt"):
            texts[path.name] = " ".join(
                path.read_text(encoding="utf-8", errors="ignore").split()
            )
    sentences = []
    for name, text in sorted(texts.items()):
        found = [s for s in re.split(r"(?<=[.!?])\s", text) if 8 <= len(s.split()) < 40]
        sentences.append(found)
    sentences = [s for s in sentences if s]
    for _ in range(count if sentences else 0):
        sentence = rng.choice(rng.choice(sentences))
        words = sentence.split()
        chosen = sorted(rng.sample(range(len(words)), 6))
        right = {name for name, text in texts.items() if sentence in text}
        yield " ".join(words[i] for i in chosen), right


def workflow(server):
    """The documented steps with small files. Returns {step: passed}."""
    done = {}

    def says(store, question, text, mode="hybrid"):
        status, answer = server.search(question, mode, store)
        return status == 200 and text in str(answer.get("answer"))

    old = b"The deposit for a rental bike is 40 euro."
    new = b"The deposit for a rental bike is 65 euro."
    status, answer = server.upload("bikes.txt", old, "shop")
    done["upload"] = status == 200 and answer.get("status") == "success"
    done["search finds it"] = says("shop", "deposit rental bike", "40 euro")
    server.upload("bikes.txt", new, "shop")
    done["changed file replaces the old one"] = says(
        "shop", "deposit rental bike", "65 euro"
    ) and not says("shop", "deposit rental bike", "40 euro")
    data = json.loads(QUESTIONS.read_text(encoding="utf-8"))
    item = [q for q in data["questions"] if q["kind"] == "korean"][-1]
    doc = [d for d in data["documents"] if d["name"] == item["documents"][0]][0]
    server.upload(doc["name"], doc["text"].encode("utf-8"), "shop")
    status, answer = server.search(item["question"], store="shop")
    done["korean file name and text"] = files_of(answer)[:1] == [doc["name"]]
    batch = {"queries": [{"query": "deposit rental bike", "store": "shop"}]}
    status, answer = server.call("POST", "/api/batch-search", batch)
    done["batch search"] = status == 200 and answer.get("successful") == 1
    done["unknown store is 404"] = server.search("x", store="typo")[0] == 404
    done["wrong key is 401"] = server.call("GET", "/api/stores", key="wrong")[0] == 401
    done["hidden file is refused"] = server.upload(".env", b"A=1", "shop")[0] == 400
    server.stop()
    server.start()
    done["survives a restart"] = says("shop", "deposit rental bike", "65 euro")
    status, _ = server.call("DELETE", "/api/stores/shop")
    done["deleted store is gone"] = (
        status == 200 and server.search("deposit", store="shop")[0] == 404
    )
    return done


def dogfood(args, work):
    folder = Path(args.folder).resolve() if args.folder else ROOT / "docs"
    if os.name == "nt":
        folder = Path("\\\\?\\" + str(folder))  # paths of more than 260 letters
    files = []
    for place, folders, names in os.walk(folder):
        # neither tool folders such as .git nor installed packages are documents
        folders[:] = sorted(
            f for f in folders if f[0] != "." and f not in ("node_modules", "venv")
        )
        files += [Path(place, name) for name in sorted(names)]
    if not args.folder:
        files += sorted(ROOT.glob("*.md"))
    from flamehaven_filesearch.engine.file_parser import SUPPORTED_EXTENSIONS

    files = [p for p in files if p.suffix.lower() in SUPPORTED_EXTENSIONS]
    server = Server(work)
    try:
        steps = workflow(server)
        taken, refused = [], {}
        for path in files:
            start = time.perf_counter()
            status, answer = server.upload(path.name, path.read_bytes())
            taken.append(time.perf_counter() - start)
            if status != 200:
                reason = f"{path.suffix.lower()} {status}"
                refused[reason] = refused.get(reason, 0) + 1
                print("not taken:", path.name, status, str(answer)[:200])
        result = {
            "steps": steps,
            "files": len(files),
            "files_refused": refused,
            "upload": times(taken) if taken else None,
        }
        questions = list(half_remembered(files, args.questions))
        for mode in MODES if questions else ():
            first = top3 = failed = 0
            taken = []
            for question, right in questions:
                start = time.perf_counter()
                status, answer = server.search(question, mode)
                taken.append(time.perf_counter() - start)
                failed += status != 200
                found = files_of(answer) if status == 200 else []
                first += bool(right & set(found[:1]))
                top3 += bool(right & set(found[:3]))
                if args.misses and not right & set(found[:1]):
                    print(mode, "|", question, "|", sorted(right)[:2], found[:3])
            total = len(questions)
            result[mode] = {
                "questions": total,
                "first": percent(first, total),
                "top3": percent(top3, total),
                "failed": failed,
                **times(taken),
            }
    finally:
        server.stop()
    # the names of other people's folders do not belong into the record
    return result, {"folder": "docs" if not args.folder else "other"}


# ---------------------------------------------------------------------- attacks


def attacks(args, work):
    import attacks as catalogue

    model = catalogue.Model()
    server = Server(work, **model.settings())
    try:
        result = catalogue.run_all(server, model, args.only)
    finally:
        server.stop()
    every = [stopped for group in result.values() for stopped in group.values()]
    counts = {"stopped": every.count(True), "succeeded": every.count(False)}
    return {**counts, "not_made": every.count(None), "attacks": result}, {}


# ------------------------------------------------------------------------ tests


def tests(args, work):
    """Each test file in its own process, on a copy, with its own home folder."""
    copy = work / "copy"
    listed = subprocess.run(
        ["git", "ls-files", "-z", "-co", "--exclude-standard"],
        cwd=str(ROOT),
        capture_output=True,
        check=True,
    ).stdout.decode("utf-8")
    for name in filter(None, listed.split("\0")):
        source, target = ROOT / name, copy / name
        if source.is_file():
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(source, target)

    def run(name):
        home = work / ("home-" + name)
        home.mkdir()
        env = {
            **os.environ,
            "HOME": str(home),
            "USERPROFILE": str(home),
            "PYTHONPATH": str(copy),
            "PYTHONDONTWRITEBYTECODE": "1",
            "FLAMEHAVEN_BENCH_HISTORY": str(home / "line.jsonl"),
        }
        command = [sys.executable, "-m", "pytest", "tests/" + name, "-q", "--no-cov"]
        done = subprocess.run(
            command + ["-p", "no:cacheprovider"],
            cwd=str(copy),
            env=env,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
        )
        text = done.stdout.decode("utf-8", "replace")
        line = home / "line.jsonl"
        counts = json.loads(line.read_text())["result"] if line.exists() else {}
        if done.returncode not in (0, 5):
            print(f"--- {name} (exit {done.returncode})\n{text[-3000:]}")
            if not counts.get("failed"):
                counts["did_not_run"] = 1
        print(name, {k: v for k, v in counts.items() if v}, flush=True)
        return counts

    names = sorted(p.name for p in (copy / "tests").glob("test_*.py"))
    # these compare times, so nothing else may run beside them
    timed = [n for n in names if "performance" in n or n == "test_api_integration.py"]
    big = sorted(
        set(names) - set(timed), key=lambda n: -(copy / "tests" / n).stat().st_size
    )
    start = time.perf_counter()
    with ThreadPoolExecutor(args.jobs) as pool:
        counts = list(pool.map(run, big))
    counts += [run(name) for name in timed]
    keys = ("passed", "failed", "skipped", "did_not_run")
    result = {key: sum(c.get(key, 0) for c in counts) for key in keys}
    result["seconds"] = round(time.perf_counter() - start)
    result["failed_tests"] = [t for c in counts for t in c.get("failed_tests", [])]
    return result, {"run": "all"}


# ------------------------------------------------------------------------- show


def show(kind):
    for line in history.read():
        if kind and line["kind"] != kind:
            continue
        result = line["result"]
        parts = []
        for mode in MODES:
            if line["kind"] == "accuracy":
                sets = [k for k in result[mode] if "/" not in k]
                parts.append(
                    mode
                    + " "
                    + " ".join(f"{s} {result[mode][s]['first']}%" for s in sets)
                )
            elif mode in result:
                right = result[mode].get("first")
                parts.append(
                    f"{mode} "
                    + (f"{right}% " if right is not None else "")
                    + f"{result[mode]['p50_ms']} ms"
                )
        if "steps" in result:
            passed = sum(result["steps"].values())
            parts.insert(0, f"steps {passed}/{len(result['steps'])}")
        if not parts:
            shown = {k: v for k, v in result.items() if k != "attacks"}
            parts = [f"{k} {v}" for k, v in shown.items() if v or k == "failed"]
        code = line["commit"] or "unknown version"
        if line["uncommitted"]:
            code += "+" + line["code"][:4]  # changes that are not committed
        if line["kind"] == "paths":
            parts = [f"{w} {r['other_words']}%" for w, r in result.items()]
        if "low_confidence" in result:
            unsure = result["low_confidence"]
            parts.append(f"unsure: right {unsure['right']}% wrong {unsure['wrong']}%")
        about = line.get("documents") or line.get("folder") or line.get("run") or ""
        note = line.get("note")
        print(line["time"][:16], line["kind"], about, code, "|", ", ".join(parts))
        if note:
            print("   ", note)


# ------------------------------------------------------------------------- main


def with_old_code(ref, argv, work):
    """Run this same program with the package as it was at `ref`."""
    archive = subprocess.run(
        ["git", "archive", ref, "flamehaven_filesearch"],
        cwd=str(ROOT),
        capture_output=True,
        check=True,
    ).stdout
    with tarfile.open(fileobj=io.BytesIO(archive)) as tar:
        tar.extractall(work)
    version = json.dumps(history.code_version(work, ref))
    env = {**os.environ, "PYTHONPATH": str(work), "BENCH_VERSION": version}
    return subprocess.run([sys.executable, __file__, *argv], env=env).returncode


def options():
    parser = argparse.ArgumentParser(description=(__doc__ or "").strip().split("\n")[0])
    sub = parser.add_subparsers(dest="kind", required=True)
    for name in ("accuracy", "paths", "speed", "dogfood", "attacks", "tests"):
        part = sub.add_parser(name)
        part.add_argument("--note", help="a remark to keep with the result")
        if name != "tests":
            part.add_argument("--ref", help="measure this commit or tag instead")
        if name in ("accuracy", "paths", "dogfood"):
            part.add_argument("--misses", action="store_true", help="print them")
        if name == "accuracy":
            sets = ["first", "second", "third", "fourth", "spacing"]
            part.add_argument("--sets", nargs="+", choices=sets, default=sets)
        if name == "speed":
            part.add_argument("--documents", type=int, default=1000)
        if name == "dogfood":
            part.add_argument(
                "folder", nargs="?", help="default: docs/ of this project"
            )
            part.add_argument("--questions", type=int, default=100)
        if name == "attacks":
            part.add_argument("--only", nargs="+", help="names of functions")
        if name == "tests":
            jobs = max(1, (os.cpu_count() or 2) - 2)
            part.add_argument("--jobs", type=int, default=jobs)
    kinds = ["accuracy", "paths", "speed", "dogfood", "attacks", "tests", "probe"]
    sub.add_parser("show").add_argument("kind_shown", nargs="?", choices=kinds)
    return parser.parse_args()


def main():
    args = options()
    if args.kind == "show":
        show(args.kind_shown)
        return 0
    work = Path(tempfile.mkdtemp(prefix="filesearch-bench-"))
    try:
        ref = getattr(args, "ref", None)
        if ref:
            argv = sys.argv[1:]
            if "--ref" in argv:
                del argv[argv.index("--ref") : argv.index("--ref") + 2]
            argv = [a for a in argv if not a.startswith("--ref=")]
            return with_old_code(ref, argv, work)
        if not os.getenv("BENCH_VERSION"):
            sys.path.insert(0, str(ROOT))
            os.environ["PYTHONPATH"] = str(ROOT)
        logging.disable(logging.CRITICAL)
        measure = {"accuracy": accuracy, "speed": speed}
        measure.update(paths=paths, dogfood=dogfood, attacks=attacks, tests=tests)
        result, about = measure[args.kind](args, work)
        if args.note:
            about["note"] = args.note
        line = history.record(args.kind, result, **about)
        print(json.dumps(line, indent=1, ensure_ascii=False))
        failures = ("failed", "did_not_run", "succeeded", "not_made")
        bad = any(result.get(name) for name in failures)
        return 1 if bad or not all(result.get("steps", {}).values()) else 0
    finally:
        shutil.rmtree(work, ignore_errors=True)


if __name__ == "__main__":
    sys.exit(main())
