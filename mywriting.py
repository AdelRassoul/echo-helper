"""The writer's own projects as a searchable collection, next to the library.

Nothing is copied: paragraphs are read from the files as they are now, so an edit or
a deletion counts at once. Only their vectors are remembered, by the paragraph's hash.
"""
import hashlib
import re
from collections import namedtuple

import embedding
from arabic import normalize, stems

MIN_LETTERS = 40            # shorter paragraphs say too little to compare by meaning
MAX_CACHED_VECTORS = 50000
MAX_CACHED_FILES = 2000

Paragraph = namedtuple("Paragraph", "index text digest stems")
Place = namedtuple("Place", "node_id name project_id project_title paragraph")
_files = {}   # node_id -> (hash of the text, its paragraphs)


def digest(text):
    return hashlib.sha256(normalize(text).encode("utf-8", "replace")).hexdigest()


def long_enough(text):
    return sum(ch.isalpha() for ch in text) >= MIN_LETTERS


def _paragraphs(node_id, content):
    mark = hash(content)
    cached = _files.get(node_id)
    if not cached or cached[0] != mark:
        if len(_files) >= MAX_CACHED_FILES:
            _files.clear()
        cached = (mark, [Paragraph(i, t, digest(t), frozenset(stems(t))) for i, t in enumerate(re.split(r"\n+", content)) if t.strip()])
        _files[node_id] = cached
    return cached[1]


def places(conn, user_id, exclude_node=None):
    """Every paragraph this user has written, latest project first."""
    out = []
    for n in conn.execute(
        """SELECT n.node_id, n.name, n.content, p.project_id, p.title FROM node n JOIN project p USING (project_id)
           WHERE p.user_id = ? AND n.node_id IS NOT ? AND n.content IS NOT NULL
           ORDER BY p.updated_at DESC, n.updated_at DESC""", (user_id, exclude_node)):
        out += [Place(n["node_id"], n["name"], n["project_id"], n["title"], p) for p in _paragraphs(n["node_id"], n["content"])]
    return out


def known_vectors(conn, digests):
    import numpy as np
    known = {}
    wanted = list(dict.fromkeys(digests))
    for i in range(0, len(wanted), 500):
        part = wanted[i:i + 500]
        for r in conn.execute(f"SELECT hash, vector FROM paragraph_vector WHERE model = ? AND hash IN ({','.join('?' * len(part))})", (embedding.MODEL_ID, *part)):
            known[r["hash"]] = np.frombuffer(r["vector"], dtype="<f4")
    return known


def add_vectors(conn, text_of, digests):
    """Computes and remembers these paragraphs' vectors."""
    out = {}
    for i in range(0, len(digests), embedding.BATCH):
        part = digests[i:i + embedding.BATCH]
        out.update(zip(part, embedding.embed([text_of[d] for d in part], query=True)))
    if out:
        if conn.execute("SELECT COUNT(*) FROM paragraph_vector").fetchone()[0] > MAX_CACHED_VECTORS:
            conn.execute("DELETE FROM paragraph_vector")
        conn.executemany("INSERT OR REPLACE INTO paragraph_vector (hash, model, vector) VALUES (?, ?, ?)",
                         [(d, embedding.MODEL_ID, v.astype("<f4").tobytes()) for d, v in out.items()])
        conn.commit()
    return out


def _missing(conn, user_id):
    text_of = {p.paragraph.digest: p.paragraph.text for p in places(conn, user_id) if long_enough(p.paragraph.text)}
    known = known_vectors(conn, text_of)
    return text_of, [d for d in text_of if d not in known]


def prepare(conn, user_id):
    """Computes the next few missing vectors; True when there is more to do."""
    text_of, missing = _missing(conn, user_id)
    add_vectors(conn, text_of, missing[:embedding.BATCH])
    return len(missing) > embedding.BATCH


def search(conn, user_id, text, vector, limit, exclude_node=None):
    """(places by key, [(key, similarity)], [keys holding the words], paragraphs without a vector yet)"""
    found, seen = {}, set()
    for p in places(conn, user_id, exclude_node):
        if p.paragraph.digest not in seen:   # the same paragraph in two files is one result
            seen.add(p.paragraph.digest)
            found[("writing", p.node_id, p.paragraph.index)] = p

    by_meaning, pending = [], 0
    if vector is not None:
        long = {k: p.paragraph.digest for k, p in found.items() if long_enough(p.paragraph.text)}
        known = known_vectors(conn, long.values())
        by_meaning = [(k, float(known[d] @ vector)) for k, d in long.items() if d in known]
        by_meaning.sort(key=lambda x: -x[1])
        pending = len(long) - len(by_meaning)

    terms = set(stems(text))
    shared = {k: len(terms & p.paragraph.stems) for k, p in found.items()}
    needed = len(terms) if by_meaning else 1   # see library.match_terms
    by_word = sorted((k for k, n in shared.items() if terms and n >= needed), key=lambda k: (-shared[k], len(found[k].paragraph.text)))
    return found, by_meaning[:limit], by_word[:limit], pending
