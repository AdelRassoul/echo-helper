"""The same helper inside a phone's browser (Pyodide), for people who cannot install it.

Nothing about the writing changes: projects, books and snapshots are in the same SQLite file, kept by
the browser on the phone. What a browser cannot do is replaced here, before main.py is imported:
threads (work is done in small steps between requests), ChromaDB (a small table of vectors), and the
two models, which answer from the free Space. A passage is sent there, answered, and not kept.
"""
import base64
import collections
import json
import os
import sys
import threading
import time

os.environ["ECHO_DATA_DIR"] = "/data/Echo"
os.environ["HOME"] = "/data"
os.makedirs("/data/Echo", exist_ok=True)

# ---------- no threads: what a server thread would do runs in place, the rest waits for step() ----------
import anyio.to_thread

_later = collections.deque()


async def _here(function, *args, **kwargs):
    for name in ("limiter", "cancellable", "abandon_on_cancel"):
        kwargs.pop(name, None)
    return function(*args, **kwargs)

anyio.to_thread.run_sync = _here
threading.Thread.start = lambda self: None if self.name == "library-worker" else _later.append(self)

# ---------- the models, asked over the internet ----------
SPACE = ""
_failed_at = 0
_online = lambda: True


def configure(space, online):
    global SPACE, _online
    SPACE, _online = space.rstrip("/"), online


def available():
    """No internet, or no answer a moment ago: the search goes on by words alone."""
    return bool(SPACE) and bool(_online()) and time.time() - _failed_at > 60


MOST = {"embed": 16, "classify": 8}      # passages in one question
_answers = collections.OrderedDict()     # question -> its rows
_wanted = None                           # the question the page should ask next


class Waiting(BaseException):
    """A model has to answer first. Not an Exception, so nobody on the way takes it for a failure:
    the piece of work stops, the page asks over the internet, and the same work runs again with the
    answer in hand. Meanwhile everything else, saving above all, goes on."""


def ask(what, texts, *more):
    global _wanted
    import numpy as np
    out = []
    for i in range(0, len(texts), MOST[what]):
        key = (what, tuple(texts[i:i + MOST[what]]), *more)
        if key not in _answers:
            _wanted = key
            raise Waiting()
        _answers.move_to_end(key)
        out.append(_answers[key])
    return np.vstack(out)


def question(wanted):
    """What to ask: (address, body)."""
    what, texts, *more = wanted
    return f"{SPACE}/gradio_api/call/{what}", json.dumps({"data": [list(texts), *more]})


def answered(key, text):
    """Rows come back as 16-bit numbers. No text means the Space did not answer: words alone, for a minute."""
    global _failed_at
    import numpy as np
    try:
        event, _, rest = text.rpartition("event: ")[2].partition("\n")
        if event.strip() != "complete":
            raise ValueError
        rows, raw = json.loads(rest.strip().removeprefix("data:"))[0].split(":", 1)
        _answers[key] = np.frombuffer(base64.b64decode(raw), dtype="<f2").astype("f4").reshape(int(rows), -1)
        while len(_answers) > 60:
            _answers.popitem(last=False)
    except Exception:
        _failed_at = time.time()


import embedding

embedding.is_ready = available
embedding.status = lambda: {"id": embedding.MODEL_ID, "state": "ready", "dim": embedding.DIM, "downloaded_bytes": 1, "total_bytes": 1, "error": None}
embedding.start_download = lambda on_ready: None


def _embed(texts, query=False):
    import numpy as np
    rows = ask("embed", list(texts), len(texts) > 1)
    return (rows / np.linalg.norm(rows, axis=1, keepdims=True)).astype(np.float32)


embedding.embed = _embed

import classifier

LABELS = {"type": ["رواية", "سيناريو ومسرح", "شعر", "مقال", "خبر صحفي", "مدونة", "سيرة ومذكرات", "نص ديني"],
          "genre": ["poetry", "أدبي", "أطفال", "أكاديمي", "اجتماعي", "اقتصادي", "تاريخي", "ثقافي", "جريمة", "خيال علمي", "دراما", "ديني", "رعب",
                    "رومانسية", "سياسي", "شخصي", "فانتازيا", "فلسفية", "كوميديا", "مغامرة", "واقعية"], "genre_threshold": 0.4}
def _classify(texts, what):
    """Both answers come together, so the second question costs nothing."""
    rows, n = ask("classify", [t[:600] for t in texts]), len(LABELS["type"])
    return rows[:, :n] if what == "type" else rows[:, n:]


classifier.is_ready = available
classifier.status = lambda: {"state": "ready", "downloaded_bytes": 1, "total_bytes": 1}
classifier.start_download = lambda: None
classifier._load = lambda: (LABELS, None, None)
classifier.classify = _classify

# ---------- the vectors, in a file of their own ----------
import sqlite3
import types


class _Vectors(types.ModuleType):
    lock = threading.RLock()

    def _db(self):
        if not hasattr(self, "_connection"):
            db = sqlite3.connect("/data/Echo/vectors.db")
            db.execute("CREATE TABLE IF NOT EXISTS vector (chunk INTEGER PRIMARY KEY, user INTEGER NOT NULL, book INTEGER NOT NULL, model TEXT NOT NULL, v BLOB NOT NULL)")
            db.execute("CREATE INDEX IF NOT EXISTS vector_book ON vector (book)")
            db.execute("DELETE FROM vector WHERE model != ?", (embedding.MODEL_ID,))
            db.commit()
            self._connection, self._matrix = db, {}
        return self._connection

    def add(self, user_id, book_id, chunk_ids, vectors):
        db = self._db()
        db.executemany("INSERT OR REPLACE INTO vector VALUES (?, ?, ?, ?, ?)", [(int(i), user_id, book_id, embedding.MODEL_ID, v.astype("<f2").tobytes()) for i, v in zip(chunk_ids, vectors)])
        db.commit()
        self._matrix.clear()

    def remove_book(self, book_id):
        db = self._db()
        db.execute("DELETE FROM vector WHERE book = ?", (book_id,))
        db.commit()
        self._matrix.clear()

    def get(self, chunk_ids):
        import numpy as np
        ids = [int(i) for i in chunk_ids]
        out = {}
        for i in range(0, len(ids), 500):
            part = ids[i:i + 500]
            for chunk, v in self._db().execute(f"SELECT chunk, v FROM vector WHERE chunk IN ({','.join('?' * len(part))})", part):
                out[chunk] = np.frombuffer(v, dtype="<f2").astype("f4")
        return out

    def _all(self, user_id):
        import numpy as np
        db = self._db()
        if user_id not in self._matrix:
            rows = db.execute("SELECT chunk, book, v FROM vector WHERE user = ?", (user_id,)).fetchall()
            matrix = np.frombuffer(b"".join(r[2] for r in rows), dtype="<f2").astype("f4").reshape(len(rows), -1) if rows else np.zeros((0, embedding.DIM), "f4")
            self._matrix = {user_id: ([r[0] for r in rows], np.array([r[1] for r in rows]), matrix)}
        return self._matrix[user_id]

    def search(self, user_id, vector, limit, book_ids=None):
        import numpy as np
        ids, books, matrix = self._all(user_id)
        if not ids:
            return []
        scores = matrix @ np.asarray(vector).reshape(-1)
        if book_ids is not None:
            scores = np.where(np.isin(books, book_ids), scores, -2)
        best = np.argsort(-scores)[:limit]
        return [(ids[i], float(scores[i])) for i in best if scores[i] > -2]

    def count(self):
        return self._db().execute("SELECT COUNT(*) FROM vector").fetchone()[0]


sys.modules["vectors"] = _Vectors("vectors")

# ---------- the helper itself ----------
import kinds
import library
import main
import transfer
import update

update.can_update = lambda: False
main.logger.addFilter(lambda record: _wanted is None)     # a request that stopped to ask a model is not an error
library.ONE_BATCH = True
kinds.BATCH = 4       # short questions, so a search never waits long behind them
transfer.clean_old_imports()
library.start()
_had_models = available()


def busy():
    return bool(_later) or not library._queue.empty() or (available() and not _had_models)


def internet_back():
    """Books that waited for the models are put back in line."""
    global _failed_at
    _failed_at = 0
    if available():
        library.model_ready()
        library.enqueue_kinds()


def step():
    """One small piece of the waiting work. Gives back the question it stopped at, if any."""
    global _had_models, _wanted
    _wanted = None
    now = available()
    if now and not _had_models:       # the internet is back: what waited for the models goes on
        library.model_ready()
        library.enqueue_kinds()
    _had_models = now
    if _later:
        _later.popleft().run()
    elif not library._queue.empty():
        job = library._queue.queue[0]
        try:
            library.work_once()
        except Waiting:
            library._queue.put(job)
            return _wanted
    return None


async def call(method, path, headers, body):
    """One request, exactly as the installed helper would receive it."""
    global _wanted
    _wanted = None
    path, _, query = path.partition("?")
    from urllib.parse import unquote
    out, sent = {"status": 500, "headers": [], "body": []}, False

    async def receive():
        nonlocal sent
        if sent:
            return {"type": "http.disconnect"}
        sent = True
        return {"type": "http.request", "body": body, "more_body": False}

    async def send(message):
        if message["type"] == "http.response.start":
            out["status"], out["headers"] = message["status"], [(k.decode(), v.decode("latin-1")) for k, v in message["headers"]]
        else:
            out["body"].append(message.get("body", b""))

    try:
        await main.app({
            "type": "http", "asgi": {"version": "3.0"}, "http_version": "1.1", "method": method, "path": unquote(path), "raw_path": path.encode(),
            "query_string": query.encode(), "root_path": "", "scheme": "http", "client": ("phone", 1), "server": ("127.0.0.1", 8731), "state": {},
            "headers": [(b"host", b"127.0.0.1"), (b"content-length", str(len(body)).encode()), *((k.lower().encode(), v.encode("latin-1")) for k, v in headers)]
        }, receive, send)
    except BaseException:             # Waiting, alone or wrapped in a group by the web framework
        if _wanted is None:
            raise
    if _wanted is not None:
        return 0, _wanted, b""        # ask this, then send the same request again
    return out["status"], out["headers"], b"".join(out["body"])
