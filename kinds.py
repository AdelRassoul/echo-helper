"""The classifier's part in the search.

Every passage of the library and every paragraph of the projects is read once by the writer's
classifier, in the background, and its scores are kept beside the text. When the writer looks for
passages like their own, meaning (the search model) decides most of the order and the kind of text
(type and genres) decides WEIGHT of it: between two passages that say the same, the one written
like the writer's own comes first.
"""
import classifier
import mywriting

WEIGHT = 0.2
MIN_LETTERS = 70     # the classifier guesses confidently and wrongly on less
BATCH = 8
MAX_KEPT = 50000


def letters(text):
    return sum(ch.isalpha() for ch in text)


def _pack(row):
    return row.astype("<f2").tobytes()


def unpack(blob):
    import numpy as np
    return np.frombuffer(blob, dtype="<f2").astype("f4")


def _n_types():
    return len(classifier._load()[0]["type"])


def read(texts):
    """One row per text: the type scores, then the genre scores."""
    import numpy as np
    return np.hstack([classifier.classify(texts, "type"), classifier.classify(texts, "genre")])


def known(conn, digests):
    out, wanted = {}, list(dict.fromkeys(digests))
    for i in range(0, len(wanted), 500):
        part = wanted[i:i + 500]
        for r in conn.execute(f"SELECT hash, scores FROM paragraph_scores WHERE model = ? AND hash IN ({','.join('?' * len(part))})", (classifier.MODEL_ID, *part)):
            out[r["hash"]] = unpack(r["scores"])
    return out


def of(conn, texts):
    """The scores of these texts, in order; each different one is read once and remembered."""
    marks = [mywriting.digest(t) for t in texts]
    have = known(conn, marks)
    missing = {d: t for d, t in zip(marks, texts) if d not in have}
    if missing:
        rows = dict(zip(missing, read(list(missing.values()))))
        if conn.execute("SELECT COUNT(*) FROM paragraph_scores").fetchone()[0] > MAX_KEPT:
            conn.execute("DELETE FROM paragraph_scores")
        conn.executemany("INSERT OR REPLACE INTO paragraph_scores (hash, model, scores) VALUES (?, ?, ?)", [(d, classifier.MODEL_ID, _pack(r)) for d, r in rows.items()])
        conn.commit()
        have.update(rows)
    return [have[d] for d in marks]


def closeness(a, b):
    """0 to 1: half from the types the two share, half from their genres."""
    import numpy as np
    n = _n_types()
    types = float(np.minimum(a[:n], b[:n]).sum())
    size = float(np.linalg.norm(a[n:]) * np.linalg.norm(b[n:]))
    genres = float(a[n:] @ b[n:]) / size if size else 0.0
    return max(0.0, min(1.0, (types + genres) / 2))


def rerank(score, mine, kind_of):
    """`score` holds the search's own points by key. A passage not read yet counts as average."""
    if mine is None or not score:
        return sorted(score, key=score.get, reverse=True), {}
    near = {k: closeness(mine, kind_of[k]) for k in score if kind_of.get(k) is not None}
    usual = sum(near.values()) / len(near) if near else 0
    top = max(score.values())
    total = {k: (1 - WEIGHT) * s / top + WEIGHT * near.get(k, usual) for k, s in score.items()}
    return sorted(total, key=total.get, reverse=True), near


def describe(row, names):
    """Scores in words: up to three likely types, and the genres over the classifier's own threshold."""
    labels, n = classifier._load()[0], _n_types()
    types, genres = row[:n], row[n:]
    say = lambda name, s: {"name": names.get(name, name), "score": round(float(s), 3), "certainty": classifier.certainty(s)}
    return {"types": [say(labels["type"][i], types[i]) for i in types.argsort()[::-1][:3] if types[i] >= 0.05],
            "genres": [say(labels["genre"][i], genres[i]) for i in genres.argsort()[::-1][:4] if genres[i] >= labels["genre_threshold"]]}


def prepare(conn):
    """Reads the next few passages, the writer's own first. True while there is more to do."""
    if not classifier.is_ready():
        return False
    own = {}
    for r in conn.execute("SELECT DISTINCT user_id FROM project").fetchall():
        own.update({p.paragraph.digest: p.paragraph.text for p in mywriting.places(conn, r["user_id"]) if letters(p.paragraph.text) >= MIN_LETTERS})
    have = known(conn, own)
    missing = [t for d, t in own.items() if d not in have]
    if missing:
        of(conn, missing[:BATCH])
        return True
    rows = conn.execute("""SELECT c.lib_chunk_id, c.text FROM library_chunk c JOIN library_book b USING (lib_book_id)
                           WHERE c.scores IS NULL AND b.status = 'ready' ORDER BY c.lib_book_id, c.position LIMIT ?""", (BATCH,)).fetchall()
    if rows:
        conn.executemany("UPDATE library_chunk SET scores = ? WHERE lib_chunk_id = ?", [(_pack(s), r["lib_chunk_id"]) for s, r in zip(read([r["text"] for r in rows]), rows)])
        conn.commit()
    return bool(rows)


_books = {}   # (book, passages read) -> its kinds


def of_book(conn, book_id, n_read, names):
    """What a whole book is, from all its passages together."""
    key = (book_id, n_read)
    if key not in _books:
        import numpy as np
        rows = [unpack(r["scores"]) for r in conn.execute("SELECT scores FROM library_chunk WHERE lib_book_id = ? AND scores IS NOT NULL", (book_id,))]
        if not rows:
            return None
        for old in [k for k in _books if k[0] == book_id]:
            del _books[old]
        _books[key] = describe(np.mean(rows, axis=0), names)
    return _books[key]
