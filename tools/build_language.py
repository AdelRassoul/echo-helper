"""Builds language/ar.db: which Arabic words are common, and which words follow which.

Counts only, no sentences are kept. Sources: Arabic Wikipedia and Wikisource (CC BY-SA, through
Hugging Face's wikimedia datasets) and film subtitles (OPUS OpenSubtitles). Run by GitHub:
.github/workflows/language.yml
"""
import gzip
import io
import itertools
import json
import os
import re
import sqlite3
import sys
import urllib.request
from collections import Counter, defaultdict

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from arabic import fold, normalize

TOKENS = int(os.getenv("TOKENS", "25000000"))   # from each source
SOURCES = {"speech": 0.4, "books": 0.35, "facts": 0.25}
PHRASES = {"speech": 0.45, "books": 0.5, "facts": 0.05}   # an encyclopedia's phrases are not a story's
KEEP_WORDS, NEXT, NEXT_TWO = 120000, 12, 5
PART = re.compile(r"[^\u0621-\u063a\u0641-\u064a\s]+")
ONE = re.compile(r"[\u0621-\u063a\u0641-\u064a]+")
# Words nobody wants a writing tool to offer.
UNWANTED = re.compile(r"^(ال|و|ف|ب|ل|ك)*(كس|كسم.*|طيز.*|زب|زبي|شرموط.*|عاهر.*|قحب.*|منيوك.*|نيك|ينيك.*|خرا|لعين.*|سافل.*|حقير.*)$")


def fetch(url):
    return urllib.request.urlopen(urllib.request.Request(url, headers={"User-Agent": "echo-language/1.0"}), timeout=120)


def wikimedia(repo, folder):
    import pyarrow.parquet as pq
    files = [f["path"] for f in json.load(fetch(f"https://huggingface.co/api/datasets/{repo}/tree/main/{folder}")) if f["path"].endswith(".parquet")]
    # Pages are in order of age; taking every file in turn mixes them.
    for path in files:
        table = pq.ParquetFile(io.BytesIO(fetch(f"https://huggingface.co/datasets/{repo}/resolve/main/{path}").read()))
        for batch in table.iter_batches(500, columns=["text"]):
            for page in batch.column(0).to_pylist():
                yield from page[:12000].split("\n")


def subtitles():
    for name in ("OpenSubtitles.raw.ar.gz", "ar.txt.gz"):
        try:
            source = fetch(f"https://object.pouta.csc.fi/OPUS-OpenSubtitles/v2018/mono/{name}")
        except OSError as e:
            print(name, e)
            continue
        with gzip.open(source, "rt", encoding="utf-8", errors="ignore") as lines:
            yield from lines
        return


def count(lines):
    """Words, pairs and triples. A pair never crosses punctuation."""
    one, two, three, seen = Counter(), Counter(), Counter(), 0
    for line in lines:
        for part in PART.split(normalize(line)):
            found = [sys.intern(w) for w in ONE.findall(part)]
            if not found:
                continue
            seen += len(found)
            one.update(found)
            two.update(zip(found, found[1:]))
            three.update(zip(found, found[1:], found[2:]))
        if len(three) > 14_000_000:
            three = Counter({k: n for k, n in three.items() if n > 1})
            if len(three) > 9_000_000:
                three = Counter({k: n for k, n in three.items() if n > 2})
        if len(two) > 14_000_000:
            two = Counter({k: n for k, n in two.items() if n > 1})
        if seen >= TOKENS:
            break
    return one, two, three, seen


def main(out):
    makers = {"speech": subtitles(), "books": wikimedia("wikimedia/wikisource", "20231201.ar"), "facts": wikimedia("wikimedia/wikipedia", "20231101.ar")}
    ones, twos, threes, where, bases = Counter(), Counter(), Counter(), Counter(), Counter()
    for name, lines in makers.items():
        one, two, three, seen = count(lines)
        print(name, f"{seen:,} words, {len(one):,} different, {len(two):,} pairs", flush=True)
        if seen < TOKENS / 20:
            raise SystemExit(f"{name}: too little text")
        # Per hundred million words, so a long source does not win by length.
        for total, part, least, share in ((ones, one, 3, SOURCES), (bases, one, 1, PHRASES), (twos, two, 3, PHRASES), (threes, three, 3, PHRASES)):
            weight = share[name] * 1e8 / seen
            for k, n in part.items():
                if n >= least:
                    total[k] += n * weight
        where.update(w for w, n in one.items() if n >= 3)

    # Of spellings that differ only in hamza, taa marbuta or alef maqsura, rare ones are mistakes: الى for إلى.
    groups = defaultdict(list)
    for w, n in ones.items():
        if where[w] >= 2 and not UNWANTED.match(w) and not re.search(r"(.)\1\1", w):
            groups[fold(w)].append((n, w))
    right = {}
    for same in groups.values():
        same.sort(reverse=True)
        for i, (n, w) in enumerate(same):
            # انا beside a more common أنا is a missing hamza, however often it is typed.
            full = next((x for _, x in same[:i] if len(x) == len(w) and x != w and all(a == b or (b == "ا" and a in "أإآ") for a, b in zip(x, w))), None)
            right[w] = full or (w if n >= same[0][0] * 0.2 else same[0][1])
    words, base = Counter(), Counter()
    for w, r in right.items():
        words[r] += ones[w]
        base[r] += bases[w]
    words = dict(words.most_common(KEEP_WORDS))
    ids = {w: i for i, w in enumerate(words)}

    def best(pairs, size, least):
        after = defaultdict(Counter)
        for k, n in pairs.items():
            k = tuple(right.get(w) for w in k)
            if all(w in ids for w in k):
                after[k[:-1]][k[-1]] += n
        for before, c in after.items():
            for w, n in c.most_common(size):
                if n >= least:
                    yield (*(ids[b] for b in before), ids[w], round(n))

    if os.path.exists(out):
        os.remove(out)
    os.makedirs(os.path.dirname(out), exist_ok=True)
    db = sqlite3.connect(out)
    db.executescript("""PRAGMA page_size = 4096;
        CREATE TABLE word (id INTEGER PRIMARY KEY, key TEXT NOT NULL, word TEXT NOT NULL, n INTEGER NOT NULL, base INTEGER NOT NULL);   -- base: what the pairs are a share of
        CREATE TABLE next (a INTEGER, b INTEGER, n INTEGER, PRIMARY KEY (a, b)) WITHOUT ROWID;
        CREATE TABLE next_two (a INTEGER, b INTEGER, c INTEGER, n INTEGER, PRIMARY KEY (a, b, c)) WITHOUT ROWID;""")
    db.executemany("INSERT INTO word VALUES (?, ?, ?, ?, ?)", ((ids[w], fold(w), w, max(1, round(n)), max(1, round(base[w]))) for w, n in words.items()))
    db.executemany("INSERT INTO next VALUES (?, ?, ?)", best(twos, NEXT, 12))
    db.executemany("INSERT INTO next_two VALUES (?, ?, ?, ?)", best(threes, NEXT_TWO, 14))
    db.execute("CREATE INDEX word_key ON word (key)")
    db.commit()
    db.execute("VACUUM")
    print({t: db.execute(f"SELECT count(*) FROM {t}").fetchone()[0] for t in ("word", "next", "next_two")}, os.path.getsize(out) / 1e6, "MB")
    for w in ("في", "كان", "الليل", "نظر", "لم"):
        print(w, "→", [r[0] for r in db.execute("SELECT w.word FROM next JOIN word w ON w.id = b WHERE a = ? ORDER BY next.n DESC LIMIT 8", (ids[w],))])


if __name__ == "__main__":
    main(sys.argv[1] if len(sys.argv) > 1 else "language/ar.db")
