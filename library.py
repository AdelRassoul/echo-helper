"""Library endpoints and the background worker that prepares books for search."""
import hashlib
import itertools
import logging
import os
import queue
import sqlite3
import threading
import uuid
from itertools import zip_longest
from pathlib import Path
from typing import List, Literal, Optional

from fastapi import APIRouter, File, Form, HTTPException, UploadFile
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field

import classifier
import embedding
import extract
import kinds
import mywriting
import vectors
from arabic import stems
from database import ECHO_DIR, get_db_connection

logger = logging.getLogger("echo_helper")
router = APIRouter()

BOOKS_DIR = ECHO_DIR / "library"
GENRE_NAMES = {"poetry": "شعر"}
MAX_BOOK_BYTES = 200 * 1024 * 1024
MEDIA_TYPES = {
    "pdf": "application/pdf", "txt": "text/plain; charset=utf-8", "md": "text/plain; charset=utf-8",
    "docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document", "epub": "application/epub+zip"
}

BOOK_SQL = """SELECT b.lib_book_id AS book_id, b.title, b.author, b.kind, b.size_bytes, b.n_words, b.status, b.error_code, b.added_at,
    (SELECT COUNT(*) FROM library_chunk c WHERE c.lib_book_id = b.lib_book_id) AS passage_count,
    (SELECT COUNT(*) FROM library_chunk c WHERE c.lib_book_id = b.lib_book_id AND c.vector_ref IS NOT NULL) AS passages_done,
    (SELECT COUNT(*) FROM library_chunk c WHERE c.lib_book_id = b.lib_book_id AND c.scores IS NOT NULL) AS passages_classified
    FROM library_book b"""


def fail(status, code, detail, **extra):
    raise HTTPException(status_code=status, detail={"detail": detail, "code": code, **extra})


def save_upload(upload, target, limit):
    """Streams to disk and returns (size, sha256); never leaves a partial file."""
    target.parent.mkdir(parents=True, exist_ok=True)
    size, sha = 0, hashlib.sha256()
    try:
        with open(target, "wb") as f:
            while block := upload.file.read(1024 * 1024):
                size += len(block)
                if size > limit:
                    fail(413, "payload_too_large", f"File exceeds {limit // (1024 * 1024)}MB limit")
                sha.update(block)
                f.write(block)
    except BaseException:
        target.unlink(missing_ok=True)
        raise
    return size, sha.hexdigest()


# ---------- background worker: one book at a time ----------

BOOK, WRITING, KINDS = 0, 1, 2     # the order of work: search first, then what the classifier adds
_queue = queue.PriorityQueue()
_turn = itertools.count()          # first come, first served within one kind of work
_worker = None
ONE_BATCH = False   # in a phone's browser a book is prepared a little at a time, between requests
_writers = set()   # users whose own writing is waiting to be prepared
_reading = threading.Event()   # the classifier is already reading, or about to


def enqueue(book_id):
    _queue.put((BOOK, next(_turn), book_id))


def enqueue_writing(user_id):
    if embedding.is_ready() and user_id not in _writers:
        _writers.add(user_id)
        _queue.put((WRITING, next(_turn), user_id))


def enqueue_kinds():
    if classifier.is_ready() and not _reading.is_set():
        _reading.set()
        _queue.put((KINDS, next(_turn), None))


def _prepare_kinds(_=None):
    """A few passages at a time, so a new book never waits for the classifier."""
    _reading.clear()
    conn = get_db_connection()
    try:
        if kinds.prepare(conn):
            enqueue_kinds()
    finally:
        conn.close()


def _prepare_writing(user_id):
    """A few paragraphs at a time, so a long novel does not hold up a new book."""
    _writers.discard(user_id)
    conn = get_db_connection()
    try:
        if mywriting.prepare(conn, user_id):
            enqueue_writing(user_id)
    finally:
        conn.close()


def _set_status(conn, book_id, status, error=None):
    conn.execute("UPDATE library_book SET status = ?, error_code = ? WHERE lib_book_id = ?", (status, error, book_id))
    conn.commit()


def add_passages(conn, book_id, passages):
    """Stores the text and its word index; returns the new ids in order."""
    ids = []
    for i, (chapter, text) in enumerate(passages):
        ids.append(conn.execute(
            "INSERT INTO library_chunk (lib_book_id, chapter, position, n_words, text) VALUES (?, ?, ?, ?, ?)",
            (book_id, chapter, i, len(text.split()), text)).lastrowid)
        conn.execute("INSERT INTO library_words (rowid, stems) VALUES (?, ?)", (ids[-1], " ".join(stems(text))))
    return ids


def _prepare(book_id):
    conn = get_db_connection()
    try:
        book = conn.execute("SELECT * FROM library_book WHERE lib_book_id = ?", (book_id,)).fetchone()
        if not book or book["status"] == "ready":
            return
        if not conn.execute("SELECT 1 FROM library_chunk WHERE lib_book_id = ? LIMIT 1", (book_id,)).fetchone():
            _set_status(conn, book_id, "extracting")
            passages = extract.make_passages(extract.read_book(book["file_path"], book["kind"]))
            add_passages(conn, book_id, passages)
            conn.execute("UPDATE library_book SET n_words = ? WHERE lib_book_id = ?", (sum(len(t.split()) for _, t in passages), book_id))
            conn.commit()

        if not embedding.is_ready():
            _set_status(conn, book_id, "waiting_model")
            if not embedding.is_ready():
                return  # model_ready() queues it again
        _set_status(conn, book_id, "embedding")
        while True:
            rows = conn.execute(
                "SELECT lib_chunk_id, text FROM library_chunk WHERE lib_book_id = ? AND vector_ref IS NOT ? ORDER BY position LIMIT ?",
                (book_id, embedding.MODEL_ID, embedding.BATCH)
            ).fetchall()
            if not rows:
                break
            batch = embedding.embed([r["text"] for r in rows])
            ids = [r["lib_chunk_id"] for r in rows]
            with vectors.lock:  # so a book deleted meanwhile leaves no vectors behind
                if not conn.execute("SELECT 1 FROM library_book WHERE lib_book_id = ?", (book_id,)).fetchone():
                    return
                vectors.add(book["user_id"], book_id, ids, batch)
                conn.executemany("UPDATE library_chunk SET vector_ref = ? WHERE lib_chunk_id = ?", [(embedding.MODEL_ID, i) for i in ids])
                conn.commit()
            if ONE_BATCH:
                enqueue(book_id)
                return
        _set_status(conn, book_id, "ready")
        enqueue_kinds()
    except extract.ExtractError as e:
        conn.rollback()
        _set_status(conn, book_id, "failed", e.code)
    except sqlite3.IntegrityError:
        conn.rollback()  # deleted while it was being read
    except Exception:
        logger.exception("Preparing book %s failed", book_id)
        conn.rollback()
        _set_status(conn, book_id, "failed", "internal_error")
    finally:
        conn.close()


def work_once():
    job = _queue.get()
    try:
        {BOOK: _prepare, WRITING: _prepare_writing, KINDS: _prepare_kinds}[job[0]](job[2])
    except Exception:
        logger.exception("Library worker error on %s", job)
    finally:
        _queue.task_done()


def _run():
    while True:
        work_once()


def start():
    """Picks up whatever was unfinished when the helper last closed."""
    global _worker
    if _worker is None:
        _worker = threading.Thread(target=_run, daemon=True, name="library-worker")
        _worker.start()
    conn = get_db_connection()
    try:
        done = conn.execute("SELECT COUNT(*) FROM library_chunk WHERE vector_ref IS NOT NULL").fetchone()[0]
        if done and vectors.count() < done:  # the chroma folder was deleted or restored from an old copy
            conn.execute("UPDATE library_chunk SET vector_ref = NULL")
        # Books prepared with an earlier search model are prepared again.
        conn.execute("UPDATE library_chunk SET vector_ref = NULL WHERE vector_ref != ?", (embedding.MODEL_ID,))
        conn.execute("""UPDATE library_book SET status = 'queued' WHERE status = 'ready' AND EXISTS
                        (SELECT 1 FROM library_chunk c WHERE c.lib_book_id = library_book.lib_book_id AND c.vector_ref IS NULL)""")
        conn.commit()
        for row in conn.execute("SELECT lib_book_id FROM library_book WHERE status NOT IN ('ready','failed') ORDER BY lib_book_id").fetchall():
            enqueue(row["lib_book_id"])
        _enqueue_all_writing(conn)
        enqueue_kinds()
    finally:
        conn.close()


def _enqueue_all_writing(conn):
    for row in conn.execute("SELECT DISTINCT user_id FROM project").fetchall():
        enqueue_writing(row["user_id"])


def model_ready():
    conn = get_db_connection()
    try:
        _enqueue_all_writing(conn)
        for row in conn.execute("SELECT lib_book_id FROM library_book WHERE status = 'waiting_model' ORDER BY lib_book_id").fetchall():
            enqueue(row["lib_book_id"])
    finally:
        conn.close()


# ---------- books ----------

def book_or_404(conn, book_id):
    row = conn.execute(BOOK_SQL + " WHERE b.lib_book_id = ?", (book_id,)).fetchone()
    if not row:
        fail(404, "not_found", "Book not found")
    return dict(row)


@router.get("/library")
def list_books(user_id: int):
    conn = get_db_connection()
    try:
        enqueue_writing(user_id)
        enqueue_kinds()
        rows = conn.execute(BOOK_SQL + " WHERE b.user_id = ? ORDER BY b.added_at DESC, b.lib_book_id DESC", (user_id,)).fetchall()
        ready = classifier.is_ready()
        return {"books": [{**dict(r), "kinds": kinds.of_book(conn, r["book_id"], r["passages_classified"], GENRE_NAMES) if ready and r["passages_classified"] else None} for r in rows],
                "classifier": ready}
    finally:
        conn.close()


@router.post("/library")
def add_book(user_id: int = Form(...), file: UploadFile = File(...), title: Optional[str] = Form(None), author: Optional[str] = Form(None)):
    name = Path((file.filename or "").replace("\\", "/")).name
    kind = Path(name).suffix.lower().lstrip(".")
    if kind not in extract.READERS:
        fail(400, "unsupported_file_type", "Supported books: txt, md, docx, pdf, epub")

    path = BOOKS_DIR / f"{uuid.uuid4()}.{kind}"
    size, sha = save_upload(file, path, MAX_BOOK_BYTES)
    conn = get_db_connection()
    try:
        if not extract.looks_like(path, kind):
            fail(400, "unsupported_file_type", f"The file is not a valid {kind}")
        existing = conn.execute("SELECT lib_book_id FROM library_book WHERE user_id = ? AND sha256 = ?", (user_id, sha)).fetchone()
        if existing:
            fail(409, "duplicate_book", "This file is already in the library", book_id=existing["lib_book_id"])
        found_title, found_author = extract.epub_metadata(path) if kind == "epub" else (None, None)
        title = ((title or "").strip() or found_title or Path(name).stem.strip() or "كتاب")[:200]
        author = ((author or "").strip() or found_author or "")[:200] or None
        cursor = conn.execute(
            "INSERT INTO library_book (user_id, title, author, file_path, kind, size_bytes, sha256) VALUES (?, ?, ?, ?, ?, ?, ?)",
            (user_id, title, author, str(path), kind, size, sha)
        )
        conn.commit()
        book = book_or_404(conn, cursor.lastrowid)
    except sqlite3.IntegrityError:
        path.unlink(missing_ok=True)
        fail(400, "validation_error", "Unknown user, or the same file was just added")
    except BaseException:
        path.unlink(missing_ok=True)
        raise
    finally:
        conn.close()
    enqueue(book["book_id"])
    return book


class SearchBody(BaseModel):
    user_id: int
    text: str = Field(min_length=1, max_length=5000)
    limit: int = Field(default=8, ge=1, le=50)
    book_ids: Optional[List[int]] = None          # books only
    sources: List[Literal["books", "writing"]] = ["books"]
    exclude_node_id: Optional[int] = None         # writing only: the file being written now


RANK_SMOOTHING = 60


def match_terms(text, every):
    """The word query. With the search model at work, only passages holding every
    word count (a name, a phrase): sharing one common word pushed better results
    down, 28 to 21 right of 40 in compare_models.py."""
    terms = list(dict.fromkeys(stems(text)))[:40]
    return (" AND " if every else " OR ").join(f'"{t}"' for t in terms)


def points(by_meaning, by_word):
    """The two searches score on different scales, so only the order in each counts."""
    score = {}
    for ranking in (by_meaning, by_word):
        for rank, i in enumerate(ranking):
            score[i] = score.get(i, 0) + 1 / (RANK_SMOOTHING + rank)
    return score


def combine(by_meaning, by_word):
    """Ids, best first."""
    score = points(by_meaning, by_word)
    return sorted(score, key=score.get, reverse=True)


def _kinds_of(conn, keys, found):
    """What the classifier said of these results, for those it has read."""
    ids = [k[1] for k in keys if k[0] == "book"]
    out = {("book", r["lib_chunk_id"]): kinds.unpack(r["scores"]) for r in conn.execute(
        f"SELECT lib_chunk_id, scores FROM library_chunk WHERE scores IS NOT NULL AND lib_chunk_id IN ({','.join('?' * len(ids))})", ids)}
    own = {k: found[k].paragraph.digest for k in keys if k[0] != "book"}
    known = kinds.known(conn, own.values())
    out.update({k: known[d] for k, d in own.items() if d in known})
    return out


def _word_search(conn, body, limit, every):
    """Passage ids, best first, by the words they share with the text (BM25)."""
    match = match_terms(body.text, every)
    if not match:
        return []
    sql = """SELECT library_words.rowid AS id FROM library_words JOIN library_chunk c ON c.lib_chunk_id = library_words.rowid
             JOIN library_book b USING (lib_book_id) WHERE library_words MATCH ? AND b.user_id = ?"""
    params = [match, body.user_id]
    if body.book_ids is not None:
        sql += f" AND b.lib_book_id IN ({','.join('?' * len(body.book_ids))})"
        params += body.book_ids
    return [r["id"] for r in conn.execute(sql + " ORDER BY bm25(library_words) LIMIT ?", (*params, limit))]


@router.post("/library/search")
def search(body: SearchBody):
    if not body.text.strip():
        fail(422, "invalid_body", "Search text is empty")
    ready = embedding.is_ready()
    vector = embedding.embed([body.text], query=True) if ready else None
    pool = max(30, body.limit * 3)
    meaning, by_word, found, pending = [], [[], []], {}, 0
    conn = get_db_connection()
    try:
        if "books" in body.sources and body.book_ids != []:
            if ready:
                meaning += [(("book", i), s) for i, s in vectors.search(body.user_id, vector, pool, body.book_ids)]
            by_word[0] = [("book", i) for i in _word_search(conn, body, pool, every=bool(meaning))]
        if "writing" in body.sources:
            found, mine, by_word[1], pending = mywriting.search(
                conn, body.user_id, body.text, vector[0] if ready else None, pool, body.exclude_node_id)
            meaning += mine
            if pending:
                enqueue_writing(body.user_id)
        # Similarity means the same in both collections, so they form one list.
        meaning.sort(key=lambda x: -x[1])
        similarity = dict(meaning)
        words = [key for pair in zip_longest(*by_word) for key in pair if key]

        # The kind of text has its share in the order, when there is enough text to tell.
        score = points(similarity, words)
        kind_of, mine = {}, None
        if classifier.is_ready():
            kind_of = _kinds_of(conn, score, found)
            if kinds.letters(body.text) >= kinds.MIN_LETTERS:
                mine = kinds.of(conn, [body.text])[0]
            enqueue_kinds()
        order, near = kinds.rerank(score, mine, kind_of)

        results = []
        for key in order:
            row = _book_result(conn, key[1], body.user_id) if key[0] == "book" else _writing_result(found[key])
            if row:
                results.append({**row, "similarity": round(max(0.0, min(1.0, similarity[key])), 4) if key in similarity else None,
                                "kind": kinds.describe(kind_of[key], GENRE_NAMES) if key in kind_of else None,
                                "kind_match": round(near[key], 4) if key in near else None})
            if len(results) == body.limit:
                break
        return {"results": results, "by_meaning": ready, "writing_pending": pending}
    finally:
        conn.close()


def _book_result(conn, chunk_id, user_id):
    row = conn.execute(
        """SELECT 'book' AS source, c.lib_chunk_id AS passage_id, b.lib_book_id AS book_id, b.title, b.author, c.chapter, c.position, c.text
           FROM library_chunk c JOIN library_book b ON b.lib_book_id = c.lib_book_id
           WHERE c.lib_chunk_id = ? AND b.user_id = ?""", (chunk_id, user_id)).fetchone()
    return dict(row) if row else None


def _writing_result(place):
    return {"source": "writing", "node_id": place.node_id, "name": place.name, "project_id": place.project_id,
            "project_title": place.project_title, "index": place.paragraph.index, "text": place.paragraph.text[:5000]}


@router.get("/library/{book_id}")
def get_book(book_id: int):
    conn = get_db_connection()
    try:
        return book_or_404(conn, book_id)
    finally:
        conn.close()


class BookUpdate(BaseModel):
    title: Optional[str] = Field(default=None, max_length=200)
    author: Optional[str] = Field(default=None, max_length=200)


@router.put("/library/{book_id}")
def update_book(book_id: int, body: BookUpdate):
    conn = get_db_connection()
    try:
        book = book_or_404(conn, book_id)
        title = body.title.strip() if body.title is not None else book["title"]
        if not title:
            fail(422, "invalid_body", "Title cannot be empty")
        author = ((body.author or "").strip() or None) if "author" in body.model_fields_set else book["author"]
        conn.execute("UPDATE library_book SET title = ?, author = ? WHERE lib_book_id = ?", (title, author, book_id))
        conn.commit()
        return book_or_404(conn, book_id)
    finally:
        conn.close()


@router.delete("/library/{book_id}")
def delete_book(book_id: int):
    conn = get_db_connection()
    try:
        with vectors.lock:
            row = conn.execute("SELECT file_path FROM library_book WHERE lib_book_id = ?", (book_id,)).fetchone()
            if not row:
                fail(404, "not_found", "Book not found")
            has_vectors = conn.execute("SELECT 1 FROM library_chunk WHERE lib_book_id = ? AND vector_ref IS NOT NULL LIMIT 1", (book_id,)).fetchone()
            conn.execute("DELETE FROM library_book WHERE lib_book_id = ?", (book_id,))
            conn.commit()
            if has_vectors:
                vectors.remove_book(book_id)
    finally:
        conn.close()
    try:
        os.remove(row["file_path"])
    except OSError:
        logger.warning("Could not remove file %s", row["file_path"])
    return {"message": "Book deleted"}


@router.post("/library/{book_id}/retry")
def retry_book(book_id: int):
    conn = get_db_connection()
    try:
        if book_or_404(conn, book_id)["status"] == "failed":
            _set_status(conn, book_id, "queued")
            enqueue(book_id)
        return book_or_404(conn, book_id)
    finally:
        conn.close()


@router.get("/library/{book_id}/passages")
def get_passages(book_id: int, offset: int = 0, limit: int = 50):
    conn = get_db_connection()
    try:
        book = book_or_404(conn, book_id)
        rows = conn.execute(
            "SELECT lib_chunk_id AS passage_id, chapter, position, text FROM library_chunk WHERE lib_book_id = ? ORDER BY position LIMIT ? OFFSET ?",
            (book_id, max(1, min(limit, 200)), max(0, offset))
        ).fetchall()
        return {"total": book["passage_count"], "passages": [dict(r) for r in rows]}
    finally:
        conn.close()


@router.get("/library/{book_id}/file")
def get_book_file(book_id: int):
    conn = get_db_connection()
    try:
        row = conn.execute("SELECT kind, file_path FROM library_book WHERE lib_book_id = ?", (book_id,)).fetchone()
    finally:
        conn.close()
    if not row or not os.path.exists(row["file_path"]):
        fail(404, "not_found", "Book file not found")
    return FileResponse(row["file_path"], media_type=MEDIA_TYPES[row["kind"]])


# ---------- search model ----------

@router.get("/models/embedding")
def model_status():
    return embedding.status()


@router.post("/models/embedding/download")
def model_download():
    embedding.start_download(model_ready)
    return embedding.status()
