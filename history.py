"""Finishes a sentence with what was already written: the writer's own sentences from every
project, and short stretches from the books in their library. Nothing leaves the computer."""
import re
from collections import OrderedDict

import mywriting
from arabic import fold, normalize, stems

TOKEN = re.compile(r"[\u0621-\u063a\u0640-\u065f\u0670-\u06d3]+|[.!?؟،؛:\n…]")
WORD = re.compile(r"[\u0621-\u06d3]")
ENDS = set(".!?؟\n…")
OWN_WORDS, BOOK_WORDS = 14, 6      # a whole sentence of theirs, but only a few words of someone else's
MIN_LETTERS = 6                    # what must match before a sentence is offered
KEPT = 3000

_lines = OrderedDict()             # text -> its words, folded for matching and as written


def _read(text):
    """(folded words as one string, tokens as written). A mark between words is kept as itself."""
    found = _lines.get(text)
    if found is None:
        raw = TOKEN.findall(text)
        found = (" " + " ".join(fold(normalize(t)) or "\u0001" for t in raw) + " ", raw)
        _lines[text] = found
        if len(_lines) > KEPT:
            _lines.popitem(last=False)
    else:
        _lines.move_to_end(text)
    return found


def _rest(raw, at, most):
    """From this word to the end of its sentence, or to the last comma that fits."""
    out, words, comma = [], 0, 0
    for t in raw[at:]:
        if t in ENDS:
            break
        if WORD.match(t) and t not in "،؛":
            if words == most:
                return out[:comma] if comma else out
            words += 1
            out.append(t)
        elif t in "،؛:" and out:
            comma = len(out)
            out[-1] += t
    return out


def _continue(text, before, prefix, most):
    """Every continuation this text has for "… before prefix"."""
    flat, raw = _read(text)
    wanted = " " + "".join(w + " " for w in before) + prefix
    at = flat.find(wanted)
    while at >= 0:
        first = flat.count(" ", 0, at + 1) - 1 + len(before)
        if first < len(raw) and WORD.match(raw[first]) and raw[first] not in "،؛":
            rest = _rest(raw, first, most)
            finished = fold(normalize(rest[0].rstrip("،؛:"))) == prefix if rest else True
            if len(rest) >= (3 if finished and prefix else 2):
                yield " ".join(rest).rstrip("،؛: ")
        at = flat.find(wanted, at + 1)


def finish(conn, user_id, project_id, before, prefix, after="", limit=3):
    """[{text, source, from}], the closest first. The text starts with the word being typed."""
    before, prefix = [fold(normalize(w)) for w in before][-4:], fold(normalize(prefix))
    ahead = fold(normalize(after)).strip()
    found, seen = [], []

    def add(text, source, place):
        k = fold(normalize(text))
        # What already stands after the caret is not news, and the same start is offered once.
        if ahead and (ahead.startswith(k[:20]) or k.startswith(ahead[:20])):
            return
        item = {"text": text, "source": source, "from": place}
        for i, s in enumerate(seen):
            if s.startswith(k):
                return
            if k.startswith(s):      # the fuller of the two, such as a sentence and its half-typed copy
                seen[i], found[i] = k, item
                return
        seen.append(k)
        found.append(item)

    places = mywriting.places(conn, user_id)
    places.sort(key=lambda p: p.project_id != project_id)       # this project first; the rest stay by date
    for size in range(len(before), 0, -1):
        words = before[-size:]
        if sum(map(len, words)) + len(prefix) < MIN_LETTERS or (size == 1 and len(prefix) < 2):
            continue
        for p in places:
            for text in _continue(p.paragraph.text, words, prefix, OWN_WORDS):
                add(text, "history", p.name if p.project_id == project_id else f"{p.project_title} · {p.name}")
            if len(found) >= limit:
                return found
        if size >= 2:
            terms = stems(" ".join(words))
            if terms:
                rows = conn.execute(
                    """SELECT c.text, b.title FROM library_words JOIN library_chunk c ON c.lib_chunk_id = library_words.rowid
                       JOIN library_book b USING (lib_book_id) WHERE library_words MATCH ? AND b.user_id = ? LIMIT 200""",
                    ('"' + " ".join(terms) + '"', user_id)).fetchall()
                for r in rows:
                    for text in _continue(r["text"], words, prefix, BOOK_WORDS):
                        add(text, "echo", r["title"])
                    if len(found) >= limit:
                        return found
    return found


# ---------- what the writer picks ----------

def remember(conn, user_id, before, text):
    conn.execute(
        """INSERT INTO word_choice (user_id, before, text, used, last_used) VALUES (?, ?, ?, 1, strftime('%Y-%m-%dT%H:%M:%SZ', 'now'))
           ON CONFLICT (user_id, before, text) DO UPDATE SET used = used + 1, last_used = excluded.last_used""",
        (user_id, fold(normalize(before)), text))
    conn.commit()


def picked(conn, user_id, before, prefix, limit=2):
    """Picked twice, or once after this same word: it comes first from now on."""
    if not prefix and not before:
        return []
    here, k = fold(normalize(before)), fold(normalize(prefix))
    score = {}
    for r in conn.execute("SELECT before, text, used FROM word_choice WHERE user_id = ?", (user_id,)):
        same = bool(here) and r["before"] == here
        if (k and fold(r["text"]).startswith(k) and len(r["text"]) > len(k)) or (not k and same):
            score[r["text"]] = score.get(r["text"], 0) + r["used"] * (3 if same else 1)
    return [t for t, n in sorted(score.items(), key=lambda x: -x[1]) if n >= 2][:limit]
