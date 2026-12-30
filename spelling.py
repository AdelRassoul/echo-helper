"""Arabic spelling, on this computer. The rules and the 466,000 stems are Ayaspell's; the
stems stay on disk and are looked up one by one, because in memory they take half a gigabyte."""
import re
import sqlite3
import threading
from functools import lru_cache
from pathlib import Path

import language
from arabic import fold

FOLDER = Path(__file__).resolve().parent / "language"
LETTERS = "ابتثجحخدذرزسشصضطظعغفقكلمنهويءأإآؤئىة"
# Letters that sound or look alike, so people exchange them: ضهر for ظهر, لاكن for لكن.
ALIKE = [set(g) for g in ("ضظ", "ذزظ", "ذد", "تط", "ةه", "ةت", "سص", "ثس", "قغ", "كق", "ىي", "ىا", "اأإآ", "ءئؤ", "ئي", "ؤو", "ضد")]
COMMON = 300        # per hundred million words: a word met this often is a word, or a well-known name
SHOWN = 4
FAR_COMMONER = 40   # أنت is met this many times more than انت, which the dictionary also allows
# Allowed by the dictionary as rare words, but nearly always slips.
SLIPS = {"ذالك": "ذلك", "شكرن": "شكرا", "عفون": "عفوا", "جدن": "جدا", "ايضن": "أيضا", "أيضن": "أيضا", "امراءة": "امرأة", "انشاءالله": "إن شاء الله", "إنشاءالله": "إن شاء الله"}
MODERN = set("فيسبوك إنستغرام انستغرام واتساب يوتيوب تويتر غوغل جوجل تيك توك إنترنت الإنترنت موبايل الموبايل لابتوب اللابتوب كوفيد بودكاست".split())

_lock = threading.Lock()
_lookup = None


class _Stems:
    """What spylls asks of its dictionary, answered from the file."""
    def __init__(self, parse):
        self.db = sqlite3.connect(f"{(FOLDER / 'spelling.db').as_uri()}?mode=ro&immutable=1", uri=True, check_same_thread=False)
        self.parse = parse

    def homonyms(self, stem, *, ignorecase=False):
        return _homonyms(self, stem)

    def has_flag(self, stem, flag, *, for_all=False):
        found = self.homonyms(stem)
        return bool(found) and (all if for_all else any)(flag in w.flags for w in found)


@lru_cache(20000)
def _homonyms(stems, stem):
    from spylls.hunspell.algo.capitalization import Type
    from spylls.hunspell.data.dic import Word
    return [Word(stem=stem, flags={*stems.parse(flags)}, data={}, alt_spellings=[], captype=Type.NO)
            for flags, in stems.db.execute("SELECT flags FROM stem WHERE word = ?", (stem,))]


def is_ready():
    return (FOLDER / "spelling.db").exists() and language.is_ready()


@lru_cache(50000)
def in_dictionary(word):
    global _lookup
    with _lock:
        if _lookup is None:
            from spylls.hunspell import readers
            from spylls.hunspell.algo.lookup import Lookup
            from spylls.hunspell.readers.file_reader import FileReader
            aff, context = readers.read_aff(FileReader(str(FOLDER / "ar.aff")))
            _lookup = Lookup(aff, _Stems(context.parse_flags))
        return _lookup(word)


def _common(words):
    """{word: how common} for those the language data knows."""
    words, out = list(words), {}
    for i in range(0, len(words), 500):
        part = words[i:i + 500]
        out.update(language._query(f"SELECT word, n FROM word WHERE key IN ({','.join('?' * len(part))})", *{fold(w): 0 for w in part}, *[""] * (len(part) - len({fold(w) for w in part}))))
    wanted = set(words)
    return {w: n for w, n in out.items() if w in wanted}


def _usual(word):
    """The far commoner word this one is with a hamza left out or ه and ة exchanged: أنت for انت.
    Never the other way: أبدأ and أبى are words of their own beside أبدا and أبي."""
    same = {w: n for w, n in language._query("SELECT word, n FROM word WHERE key = ?", fold(word))
            if w == word or all(a == b or (a == "ا" and b in "أإآ") or (a in "هة" and b in "هة") for a, b in zip(word, w))}
    best = max(same, key=same.get, default=None)
    return best if best and best != word and same[best] >= 1500 and same[best] > FAR_COMMONER * (same.get(word, 0) + 5) else None


@lru_cache(20000)
def is_right(word):
    if len(word) < 2 or word in MODERN:
        return True
    if word in SLIPS or re.search(r"(.)\1\1", word):
        return False
    if in_dictionary(word):
        return _usual(word) is None
    # The dictionary misses some long forms behind و and ف: وسيكتبونها.
    if word[0] in "وف" and len(word) > 5:
        rest = word[1:]
        if in_dictionary(rest):
            return _usual(rest) is None
        if rest[0] == "س" and rest[1] in "أيتن":
            rest = rest[1:]
        ending = re.match(r"(.+)(هما|ها|هم|هن|ني|نا|كم|ه|ك)$", rest)
        if in_dictionary(rest) or ending and (in_dictionary(ending[1]) if ending[1].endswith("ون") else ending[1].endswith("و") and in_dictionary(ending[1] + "ا")):
            return True
    return _common([word]).get(word, 0) >= COMMON


def _alike(a, b):
    return any(a in g and b in g for g in ALIKE)


def _near(word):
    """{candidate: how believable the slip is}, one slip away."""
    out = {}

    def add(w, weight):
        if w != word and len(w) > 1:
            out[w] = max(out.get(w, 0), weight)

    for i in range(len(word) + 1):
        a, b = word[:i], word[i:]
        if b:
            # A long vowel written for a short one (لاكن, هاذا), or a doubled letter.
            add(a + b[1:], 12 if b[0] in "اوي" else 8 if a[-1:] == b[0] else 1)
            for c in LETTERS:
                add(a + c + b[1:], 25 if _alike(b[0], c) else 1)
        if len(b) > 1:
            add(a + b[1] + b[0] + b[2:], 4)
        for c in LETTERS:
            add(a + c + b, 5 if c in "اويءى" else 3 if a[-1:] == c else 1)
    if word.endswith("و"):
        add(word + "ا", 15)             # تكتبو
    if word.endswith("ئ"):
        add(word[:-1] + "يء", 25)       # شئ
    if word.endswith("أ"):
        add(word[:-1] + "اء", 15)
    # Two or three hamzas or endings at once: الاصدقاء, مسؤليه.
    for w in list(out):
        if out[w] >= 25 or word[:-1] + "ة" == w:
            for i, c in enumerate(w):
                for d in "اأإآةهىي":
                    if c != d and _alike(c, d):
                        add(w[:i] + d + w[i + 1:], 15)
    if word.endswith("ه") and len(word) < 14:
        for w in _inserted(word[:-1] + "ة"):
            add(w, 4)
    return out


def _inserted(word):
    return {word[:i] + c + word[i:] for i in range(1, len(word)) for c in "اويء"}


def corrections(word, before=()):
    """The likeliest meant words, best first."""
    if word in SLIPS:
        return [SLIPS[word]]
    short = re.sub(r"(.)\1{2,}", r"\1", word)       # جدااااا
    if short != word and len(short) > 1 and is_right(short):
        return [short]
    near = _near(word)
    known = _common(near)
    after = {}
    if before:
        one, two = language._find(before[-1]), language._find(before[-2]) if len(before) > 1 else None
        chances = language._after(two, one)
        after = {v[0]: chances[i] for i, v in language._words(chances).items()}
    score = {w: near[w] * (n + 2) ** 0.6 * (1 + 40 * after.get(w, 0)) for w, n in known.items() if in_dictionary(w)}
    if usual := _usual(word):
        score[usual] = 1e9
    if not score:               # forms too rare for the counts, only for the most believable slips
        for w, weight in near.items():
            if weight >= 12 and (w[:2] == "ال" or word[:2] != "ال") and in_dictionary(w):
                score[w] = weight
    # Two words without their space: ماهذا, فيالبيت.
    halves = {(word[:i], word[i:]) for i in range(2, len(word) - 1)}
    parts = _common({p for h in halves for p in h})
    for a, b in halves:
        n = min(parts.get(a, 0), parts.get(b, 0))
        if n > 4000 and in_dictionary(a) and in_dictionary(b):
            score[f"{a} {b}"] = (40 if b[:2] == "ال" else 6) * n ** 0.6
    if len(score) < 2 and word[0] in "وف" and len(word) > 4 and not is_right(word[1:]):
        for i, w in enumerate(corrections(word[1:])):
            score[word[0] + w] = max(score.get(word[0] + w, 0), (max(score.values(), default=1) + 1) / (2 * i + 1))
    return sorted(score, key=score.get, reverse=True)[:SHOWN]
