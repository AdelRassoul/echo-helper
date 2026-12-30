"""What usually comes next in Arabic, before anything is known about the writer.

language/ar.db holds counts made from Wikipedia, Wikisource and film subtitles by
tools/build_language.py. It comes with the program; nothing is sent or downloaded.
"""
import sqlite3
import threading
from pathlib import Path

from arabic import STOP, fold

FILE = Path(__file__).resolve().parent / "language" / "ar.db"
TOTAL = 1e8             # the counts are per hundred million words
PHRASE = 0.22           # a phrase is offered when the next word is this likely
WORTH_SHOWING = 0.03    # and a next word, before any letter is typed, when the best is this likely
STOPS = STOP | set("أي أنه أنها التى به له لها لهم فيه فيها منه منها عليه عليها إليه إليها هناك هنا حيث عند ألا بأن وهو وهي وكان وفي ومن وقد فقد يا أيها".split())
LOOSE = {"ا": "أإآ", "ه": "ة", "ي": "ى", "ى": "ي"}

_lock = threading.Lock()
_db = None


def is_ready():
    return FILE.exists()


def _query(sql, *values):
    global _db
    with _lock:
        if _db is None:
            _db = sqlite3.connect(f"{FILE.as_uri()}?mode=ro&immutable=1", uri=True, check_same_thread=False)
        return _db.execute(sql, values).fetchall()


def _find(word):
    """(id, how often its pairs were counted) of a word as written, or of its usual spelling."""
    if not word:
        return None
    found = _query("SELECT id, base FROM word WHERE key = ? ORDER BY word = ? DESC, n DESC LIMIT 1", fold(word), word)
    return found[0] if found else None


def _after(two_back, one_back):
    """{id: how likely it follows}. Two words of context say more than one."""
    out = {}
    if one_back:
        for b, n in _query("SELECT b, n FROM next WHERE a = ?", one_back[0]):
            out[b] = 0.4 * n / one_back[1]
        if two_back:
            pair = _query("SELECT n FROM next WHERE a = ? AND b = ?", two_back[0], one_back[0])
            for c, n in _query("SELECT c, n FROM next_two WHERE a = ? AND b = ?", two_back[0], one_back[0]) if pair else ():
                out[c] = out.get(c, 0) + 0.6 * min(1, n / pair[0][0])
    return out


def _words(ids):
    ids = list(ids)
    return {r[0]: r[1:] for r in _query(f"SELECT id, word, n, base FROM word WHERE id IN ({','.join('?' * len(ids))})", *ids)} if ids else {}


def _phrase(before, start):
    """The word with what nearly always follows it: two words, or three around a small one."""
    chain, ids = [start], [before, _find(start)]
    while ids[-1] and (len(chain) < 2 or (len(chain) == 2 and chain[1] in STOPS and start in STOPS)):
        after = _after(ids[-2], ids[-1])
        if not after:
            break
        best = max(after, key=after.get)
        if after[best] < PHRASE:
            break
        word, _, base = _words([best])[best]
        if word in chain:
            break
        chain.append(word)
        ids.append((best, base))
    while len(chain) > 1 and chain[-1] in STOPS:
        chain.pop()
    return " ".join(chain) if len(chain) > 1 else None


def suggest(prefix, before, limit=7):
    """Words and short phrases, the likeliest first. `before` is the one or two words already written."""
    if not is_ready():
        return []
    one = _find(before[-1]) if before else None
    two = _find(before[-2]) if len(before) > 1 else None
    after = _after(two, one)
    if prefix:
        k = fold(prefix)
        near = {i: (w, n) for i, w, n in _query("SELECT id, word, n FROM word WHERE key > ? AND key < ? ORDER BY n DESC LIMIT 60", k, k + "\uffff")}
        near.update({i: v[:2] for i, v in _words(after).items() if fold(v[0]).startswith(k) and len(v[0]) > len(k)})
        ranked = sorted(near.items(), key=lambda x: -(after.get(x[0], 0) + 0.2 * x[1][1] / TOTAL))
        # A typed hamza is kept: أن does not turn into إن. A plain alef may still become أ.
        loose = {} if prefix == "ال" else LOOSE     # that is the article, not the start of إلى
        ranked.sort(key=lambda x: not all(a == b or b in loose.get(a, "") for a, b in zip(prefix, x[1][0])))
        words = [w for _, (w, _) in ranked]
        if len(words) < 3 and prefix[0] in "وف" and len(prefix) > 3:
            words += [prefix[0] + w for w in suggest(prefix[1:], [], limit) if prefix[0] + w not in words]
    else:
        if not after or max(after.values()) < WORTH_SHOWING:
            return []
        known = _words(after)
        words = [known[i][0] for i in sorted(after, key=lambda i: -after[i]) if after[i] >= WORTH_SHOWING / 4]
    out = words[:limit]
    phrases = [p for w in words[:4] if " " not in w and (p := _phrase(one, w))][:2]
    if phrases:
        out = out[:limit - len(phrases)] + phrases
    return out
