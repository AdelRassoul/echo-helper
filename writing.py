"""Help while writing: word suggestions and self-echo. Nothing here leaves the computer."""
import bisect
import re
import threading
from collections import Counter, defaultdict
from typing import List

from fastapi import APIRouter
from pydantic import BaseModel, Field

import embedding
import history
import language
import mywriting
import spelling
from arabic import fold as key, normalize
from database import get_db_connection
from library import fail

router = APIRouter()

WORD = re.compile(r"[\u0621-\u063a\u0641-\u064a\u0671-\u06d3]+")
SHOWN, OWN_PLACES = 8, 2
PROJECT_WEIGHT = 50     # a name from this project beats a common word from the library
ECHO_SIMILARITY = 0.70  # bge-m3 gives unrelated texts about 0.35, and rarely above 0.51
ECHO_LEAD = 0.20        # and it must stand out from the writer's other paragraphs
NEW_VECTORS_PER_CALL = 8


def words(text):
    return WORD.findall(normalize(text))


# ---------- word suggestions ----------

class Vocabulary:
    def __init__(self, texts):
        self.counts, pairs, self.last = Counter(), defaultdict(Counter), set()
        for text in texts:
            self.last.update(found[-1] for line in text.split("\n") if (found := words(line)))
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
        # A word seen once, at the end of its line, may be half typed when it was autosaved.
        own = {w: n for w, n in project.counts.items() if n > 1 or w in library.counts or w not in project.last}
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


def _build_index(user_id, project_id, signature, library):
    conn = get_db_connection()
    try:
        texts = [r["content"] for r in conn.execute(
            "SELECT content FROM node JOIN project USING (project_id) WHERE user_id = ? AND content IS NOT NULL", (user_id,))]
    finally:
        conn.close()
    built = (signature, Index(library, Vocabulary(texts)))
    _indexes.clear()  # only the open project is worth keeping
    _indexes[(user_id, project_id)] = built
    return built


def _rebuild(*what):
    try:
        _build_index(*what)
    finally:
        with _lock:
            _building.discard("index")


def blend(picks, usual, own, sentences, index):
    """What they pick again and again, the language, their other words, then ways to finish the
    sentence. Their words and sentences always keep some of the places."""
    shown = min(SHOWN - len(sentences), 5 if sentences else SHOWN)
    # The word their own sentence goes on with is the best guess for this one.
    led = [w for s in sentences if s["source"] == "history" and (w := words(s["text"])[0]) not in picks][:1]
    usual = [w for w in usual if w not in picks and w not in led]
    own = led + [w for w in own if w not in usual and w not in picks and w not in led]
    usual = usual[:shown - len(picks) - min(len(own), OWN_PLACES)]
    mine = lambda w: {"text": w, "source": "project" if w in index.project.counts or w in led else "library"}
    items = [{"text": w, "source": "picked"} for w in picks] + [mine(w) for w in led] + [{"text": w, "source": "language"} for w in usual]
    items += [mine(w) for w in own[len(led):][:max(0, shown - len(items))]]
    items += sentences
    return {"items": items, "words": [i["text"] for i in items][:3]}   # "words" is what versions of the site before 1.1 read


class SuggestBody(BaseModel):
    user_id: int
    project_id: int
    prefix: str = Field(default="", max_length=60)
    previous: str = Field(default="", max_length=60)
    before: str = Field(default="", max_length=150)   # the words before, in the same sentence
    after: str = Field(default="", max_length=100)     # what already follows the caret


@router.post("/writing/suggest")
def suggest(body: SuggestBody):
    prefix = "".join(words(body.prefix))
    before = (words(body.before) or words(body.previous))[-4:]
    previous = before[-1] if before else ""
    if len(prefix) < 2 and (prefix or not previous):
        return {"words": [], "items": []}
    conn = get_db_connection()
    try:
        project = conn.execute("SELECT updated_at FROM project WHERE project_id = ? AND user_id = ?", (body.project_id, body.user_id)).fetchone()
        if not project:
            fail(404, "not_found", "Project not found")
        size = tuple(conn.execute("SELECT COUNT(*), MAX(lib_chunk_id) FROM library_chunk c JOIN library_book b USING (lib_book_id) WHERE b.user_id = ?", (body.user_id,)).fetchone())
        library_signature, library = _library_vocabulary(body.user_id, size)
        signature = (library_signature, project["updated_at"])
        cached = _indexes.get((body.user_id, body.project_id))
        if not cached:
            cached = _build_index(body.user_id, body.project_id, signature, library)
        elif cached[0] != signature:
            # Every save changes the project. The words known a moment ago answer now, the new ones follow.
            with _lock:
                start = "index" not in _building
                _building.add("index")
            if start:
                threading.Thread(target=_rebuild, args=(body.user_id, body.project_id, signature, library), daemon=True, name="words").start()
        index = cached[1]
        out = blend(history.picked(conn, body.user_id, previous, prefix), language.suggest(prefix, before[-2:]),
                    index.suggest(prefix, previous, SHOWN), history.finish(conn, body.user_id, body.project_id, before, prefix, body.after), index)
        # A word nothing begins with is probably a slip: the same list offers the right one.
        if len(prefix) >= 3 and len(out["items"]) < 3 and _questioned(conn, body.user_id, body.project_id, [prefix]):
            have = {i["text"] for i in out["items"]}
            out["items"] = [{"text": w, "source": "spelling"} for w in spelling.corrections(prefix, before[-2:]) if w not in have] + out["items"]
        return out
    finally:
        conn.close()


def _questioned(conn, user_id, project_id, found):
    """Those of the words that look misspelled. A name the writer keeps using is not."""
    if not spelling.is_ready():
        return []
    own = {r["word"] for r in conn.execute("SELECT word FROM user_word WHERE user_id = ?", (user_id,))}
    index = _indexes.get((user_id, project_id))
    used = index[1].project.counts if index else {}
    wrong = []
    for w in found:
        if w in own or (w[0] in "وفبلك" and w[1:] in own) or spelling.is_right(w):
            continue
        if used.get(w, 0) >= 3 and not spelling.in_dictionary(w):
            near = spelling.corrections(w)
            if not near or key(near[0]) != key(w) and w not in spelling.SLIPS:
                if used[w] >= 5 or not near:
                    continue
        wrong.append(w)
    return wrong


class SpellingBody(BaseModel):
    user_id: int
    project_id: int
    words: List[str] = Field(max_length=3000)


@router.post("/writing/spelling")
def check_spelling(body: SpellingBody):
    """Which of these words look misspelled. The page sends each different word once, not the text."""
    if not spelling.is_ready():
        fail(503, "spelling_missing", "The dictionary is not here")
    asked = {w: clean[0] for w in body.words if len(w) <= 40 and len(clean := words(w)) == 1}
    conn = get_db_connection()
    try:
        wrong = set(_questioned(conn, body.user_id, body.project_id, list(dict.fromkeys(asked.values()))))
        return {"wrong": [w for w, clean in asked.items() if clean in wrong]}
    finally:
        conn.close()


class CorrectionBody(BaseModel):
    word: str = Field(min_length=1, max_length=40)
    before: str = Field(default="", max_length=150)


@router.post("/writing/corrections")
def correct_spelling(body: CorrectionBody):
    found = words(body.word)
    return {"items": spelling.corrections(found[0], words(body.before)[-2:]) if found and spelling.is_ready() else []}


class OwnWordBody(BaseModel):
    user_id: int
    word: str = Field(min_length=1, max_length=40)


@router.post("/writing/dictionary")
def add_word(body: OwnWordBody):
    found = words(body.word)
    if len(found) != 1:
        fail(422, "not_a_word", "One Arabic word is expected")
    conn = get_db_connection()
    try:
        conn.execute("INSERT OR IGNORE INTO user_word VALUES (?, ?)", (body.user_id, found[0]))
        conn.commit()
        return {"word": found[0]}
    finally:
        conn.close()


@router.get("/writing/dictionary")
def own_words(user_id: int):
    conn = get_db_connection()
    try:
        return {"words": [r["word"] for r in conn.execute("SELECT word FROM user_word WHERE user_id = ? ORDER BY word", (user_id,))]}
    finally:
        conn.close()


@router.delete("/writing/dictionary")
def remove_word(user_id: int, word: str):
    conn = get_db_connection()
    try:
        conn.execute("DELETE FROM user_word WHERE user_id = ? AND word = ?", (user_id, word))
        conn.commit()
        return {"word": word}
    finally:
        conn.close()


class ChosenBody(BaseModel):
    user_id: int
    before: str = Field(default="", max_length=60)
    text: str = Field(min_length=1, max_length=80)


@router.post("/writing/chosen")
def chosen(body: ChosenBody):
    """A suggestion was taken. Only the word before it and the words themselves are kept, on this computer."""
    found = words(body.text)
    if not 1 <= len(found) <= 3:
        return {"kept": False}
    conn = get_db_connection()
    try:
        history.remember(conn, body.user_id, (words(body.before) or [""])[-1], " ".join(found))
        return {"kept": True}
    finally:
        conn.close()


@router.get("/writing/learned")
def learned(user_id: int):
    conn = get_db_connection()
    try:
        return {"picked": conn.execute("SELECT count(DISTINCT text) FROM word_choice WHERE user_id = ?", (user_id,)).fetchone()[0]}
    finally:
        conn.close()


@router.delete("/writing/learned")
def forget_learned(user_id: int):
    conn = get_db_connection()
    try:
        conn.execute("DELETE FROM word_choice WHERE user_id = ?", (user_id,))
        conn.commit()
        return {"picked": 0}
    finally:
        conn.close()


# ---------- self-echo: has the writer already written something like this? ----------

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
        places = [(body.node_id, here["name"], here["title"], i, t) for i, t in enumerate(body.paragraphs) if mywriting.long_enough(t)]
        mine = len(places)
        places += [(p.node_id, p.name, p.project_title, p.paragraph.index, p.paragraph.text)
                   for p in mywriting.places(conn, body.user_id, body.node_id) if mywriting.long_enough(p.paragraph.text)]
        if not mine or len(places) < 2:
            return {"echoes": [], "pending": 0}

        digests = [mywriting.digest(p[4]) for p in places]
        text_of = dict(zip(digests, (p[4] for p in places)))
        known = mywriting.known_vectors(conn, digests)
        missing = [d for d in text_of if d not in known]
        now = missing[:NEW_VECTORS_PER_CALL]
        known.update(mywriting.add_vectors(conn, text_of, now))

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
