"""Help while writing: word suggestions and self-echo. Nothing here leaves the computer."""
import bisect
import hashlib
import re
import threading
from collections import Counter, defaultdict
from typing import List

from fastapi import APIRouter
from pydantic import BaseModel, Field

import embedding
from arabic import fold as key, normalize
from database import get_db_connection
from library import fail

router = APIRouter()

WORD = re.compile(r"[\u0621-\u063a\u0641-\u064a\u0671-\u06d3]+")
PROJECT_WEIGHT = 50     # a name from this project beats a common word from the library
MIN_ECHO_LETTERS = 40
ECHO_SIMILARITY = 0.70  # bge-m3 gives unrelated texts about 0.35, and rarely above 0.51
ECHO_LEAD = 0.20        # and it must stand out from the writer's other paragraphs
NEW_VECTORS_PER_CALL = 8
MAX_CACHED_VECTORS = 50000


def words(text):
    return WORD.findall(normalize(text))


# ---------- word suggestions ----------

class Vocabulary:
    def __init__(self, texts):
        self.counts, pairs = Counter(), defaultdict(Counter)
        for text in texts:
            found = words(text)
            self.counts.update(found)
            for a, b in zip(found, found[1:]):
                pairs[key(a)][b] += 1
        # One-off pairs are noise and take most of the memory.
        self.next = {a: kept for a, c in pairs.items() if (kept := {b: n for b, n in c.items() if n > 1})}


class Index:
    """The user's library and one project, sorted so a prefix is found at once."""
    def __init__(self, library, project):
        self.library, self.project = library, project
        # A word seen once in the project may be half typed when it was autosaved.
        own = {w: n for w, n in project.counts.items() if n > 1 or w in library.counts}
        score = Counter({w: n for w, n in library.counts.items() if n > 1})
        for w, n in own.items():
            score[w] += n * PROJECT_WEIGHT
        self.entries = sorted((key(w), w, s) for w, s in score.items() if len(w) > 2)

    def following(self, previous):
        out = Counter()
        for vocabulary, weight in ((self.library, 1), (self.project, PROJECT_WEIGHT)):
            for word, n in vocabulary.next.get(key(previous), {}).items():
                out[word] += n * weight
        return out

    def suggest(self, prefix, previous, limit=3):
        after = self.following(previous) if previous else Counter()
        if not prefix:
            total = sum(after.values())
            return [w for w, n in after.most_common(limit) if n >= 3 and n >= total * 0.1]
        k = key(prefix)
        start = bisect.bisect_left(self.entries, (k,))
        end = bisect.bisect_left(self.entries, (k + "\uffff",))
        found = [(s + after[w] * 1000, w) for ek, w, s in self.entries[start:end] if len(ek) > len(k) + 1]
        return [w for _, w in sorted(found, key=lambda x: (-x[0], len(x[1]), x[1]))[:limit]]


_lock = threading.Lock()
_libraries = {}   # user_id -> (signature, Vocabulary)
_indexes = {}     # (user_id, project_id) -> (signature, Index)
_building = set()


def _library_vocabulary(user_id, signature):
    """Reading a whole library takes seconds, so it happens aside and typing never waits."""
    def build():
        conn = get_db_connection()
        try:
            rows = conn.execute("SELECT c.text FROM library_chunk c JOIN library_book b USING (lib_book_id) WHERE b.user_id = ?", (user_id,))
            built = Vocabulary(r["text"] for r in rows)
            with _lock:
                _libraries[user_id] = (signature, built)
        finally:
            conn.close()
            with _lock:
                _building.discard(user_id)

    with _lock:
        have = _libraries.get(user_id)
        if (not have or have[0] != signature) and user_id not in _building:
            _building.add(user_id)
            threading.Thread(target=build, daemon=True, name="vocabulary").start()
    return have or (None, Vocabulary([]))


class SuggestBody(BaseModel):
    user_id: int
    project_id: int
    prefix: str = Field(default="", max_length=60)
    previous: str = Field(default="", max_length=60)


@router.post("/writing/suggest")
def suggest(body: SuggestBody):
    prefix, previous = "".join(words(body.prefix)), "".join(words(body.previous))
    if len(prefix) < 2 and (prefix or not previous):
        return {"words": []}
    conn = get_db_connection()
    try:
        project = conn.execute("SELECT updated_at FROM project WHERE project_id = ? AND user_id = ?", (body.project_id, body.user_id)).fetchone()
        if not project:
            fail(404, "not_found", "Project not found")
        size = tuple(conn.execute("SELECT COUNT(*), MAX(lib_chunk_id) FROM library_chunk c JOIN library_book b USING (lib_book_id) WHERE b.user_id = ?", (body.user_id,)).fetchone())
        library_signature, library = _library_vocabulary(body.user_id, size)
        signature = (library_signature, project["updated_at"])
        cached = _indexes.get((body.user_id, body.project_id))
        if not cached or cached[0] != signature:
            texts = [r["content"] for r in conn.execute("SELECT content FROM node WHERE project_id = ? AND content IS NOT NULL", (body.project_id,))]
            cached = (signature, Index(library, Vocabulary(texts)))
            _indexes.clear()  # only the open project is worth keeping
            _indexes[(body.user_id, body.project_id)] = cached
        return {"words": cached[1].suggest(prefix, previous)}
    finally:
        conn.close()


# ---------- self-echo: has the writer already written something like this? ----------

def _digest(text):
    return hashlib.sha256(normalize(text).encode("utf-8", "replace")).hexdigest()


def _long_enough(text):
    return sum(ch.isalpha() for ch in text) >= MIN_ECHO_LETTERS


class EchoBody(BaseModel):
    user_id: int
    node_id: int
    paragraphs: List[str] = Field(max_length=5000)


@router.post("/writing/echoes")
def echoes(body: EchoBody):
    if not embedding.is_ready():
        fail(409, "model_missing", "The search model is not installed yet")
    import numpy as np
    conn = get_db_connection()
    try:
        here = conn.execute(
            "SELECT n.name, p.title FROM node n JOIN project p USING (project_id) WHERE n.node_id = ? AND p.user_id = ?", (body.node_id, body.user_id)).fetchone()
        if not here:
            fail(404, "not_found", "Node not found")
        # This file comes from the editor, not the database, so a paragraph is
        # never matched with its own older saved version.
        places = [(body.node_id, here["name"], here["title"], i, t) for i, t in enumerate(body.paragraphs) if _long_enough(t)]
        mine = len(places)
        for n in conn.execute(
            """SELECT n.node_id, n.name, n.content, p.title FROM node n JOIN project p USING (project_id)
               WHERE p.user_id = ? AND n.node_id != ? AND n.content IS NOT NULL ORDER BY p.updated_at DESC""", (body.user_id, body.node_id)):
            places += [(n["node_id"], n["name"], n["title"], i, t) for i, t in enumerate(re.split(r"\n+", n["content"])) if _long_enough(t)]
        if not mine or len(places) < 2:
            return {"echoes": [], "pending": 0}

        digests = [_digest(p[4]) for p in places]
        known = {}
        wanted = list(dict.fromkeys(digests))
        for i in range(0, len(wanted), 500):
            part = wanted[i:i + 500]
            for r in conn.execute(f"SELECT hash, vector FROM paragraph_vector WHERE model = ? AND hash IN ({','.join('?' * len(part))})", (embedding.MODEL_ID, *part)):
                known[r["hash"]] = np.frombuffer(r["vector"], dtype="<f4")
        text_of = dict(zip(digests, (p[4] for p in places)))
        missing = [d for d in wanted if d not in known]
        now = missing[:NEW_VECTORS_PER_CALL]
        for i in range(0, len(now), embedding.BATCH):
            part = now[i:i + embedding.BATCH]
            # Comparing like with like: e5 wants the same prefix on both sides.
            for d, v in zip(part, embedding.embed([text_of[d] for d in part], query=True)):
                known[d] = v
        if now:
            if conn.execute("SELECT COUNT(*) FROM paragraph_vector").fetchone()[0] > MAX_CACHED_VECTORS:
                conn.execute("DELETE FROM paragraph_vector")
            conn.executemany("INSERT OR REPLACE INTO paragraph_vector (hash, model, vector) VALUES (?, ?, ?)",
                             [(d, embedding.MODEL_ID, known[d].astype("<f4").tobytes()) for d in now])
            conn.commit()

        rows = [i for i, d in enumerate(digests) if d in known]
        matrix = np.array([known[digests[i]] for i in rows])
        out = []
        for at, i in enumerate(rows):
            if i >= mine:
                break
            scores = matrix @ matrix[at]
            scores[at] = -1
            best = int(scores.argmax())
            usual = float(np.median(np.delete(scores, at))) if len(rows) >= 10 else 0
            if scores[best] >= ECHO_SIMILARITY and scores[best] - usual >= ECHO_LEAD:
                node_id, name, title, index, text = places[rows[best]]
                out.append({"paragraph": places[i][3], "node_id": node_id, "name": name, "project_title": title, "index": index,
                            "text": text[:2000], "similarity": round(min(1.0, float(scores[best])), 4)})
        return {"echoes": out, "pending": len(missing) - len(now)}
    finally:
        conn.close()
