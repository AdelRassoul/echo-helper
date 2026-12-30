"""Builds language/spelling.db from the Ayaspell dictionary (as LibreOffice ships it), and uses
it to clean the suggestions in language/ar.db: a word people often misspell is not offered.

    python tools/build_spelling.py ar.aff ar.dic
"""
import itertools
import os
import re
import shutil
import sqlite3
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
FOLDER = os.path.join(ROOT, "language")


def stems(aff, dic):
    out = os.path.join(FOLDER, "spelling.db")
    if os.path.exists(out):
        os.remove(out)
    if os.path.abspath(aff) != os.path.join(FOLDER, "ar.aff"):
        shutil.copy(aff, os.path.join(FOLDER, "ar.aff"))
    marks = {ord(c): None for c in "ًٌٍَُِّْـٰ"}      # the dictionary's own IGNORE line
    found = set()
    with open(dic, encoding="utf-8") as f:
        next(f)
        for line in f:
            word, _, flags = line.rstrip("\n").split("\t")[0].partition("/")
            word = word.translate(marks).strip()
            if word:
                found.add((word, flags.split()[0] if flags.split() else ""))
    db = sqlite3.connect(out)
    db.execute("CREATE TABLE stem (word TEXT NOT NULL, flags TEXT NOT NULL, PRIMARY KEY (word, flags)) WITHOUT ROWID")
    db.executemany("INSERT INTO stem VALUES (?, ?)", sorted(found))
    db.commit()
    db.execute("VACUUM")
    db.close()
    print(f"{len(found):,} stems, {os.path.getsize(out) / 1e6:.1f} MB")


def spelled(word, right, counts):
    """The word as the dictionary has it: a needless hamza dropped (إذهب), a final yaa dotted (سيدى).
    Anything bolder must already be the commoner word, or names would be bent into others."""
    if "شئ" in word:
        w = word.replace("شئ", "شيء")
        return w if right(w) else None
    w = word[:-1] + "ي" if word.endswith("ى") else word
    start = 2 if w.startswith("ال") else 0
    for option in (w, w[:start] + re.sub("[إأ]", "ا", w[start:])):
        if option != word and right(option):
            return option
    places = [i for i, c in enumerate(word) if i >= start and (c in "اأإآ" or (i == len(word) - 1 and c in "هة"))][:4]
    options = []
    for letters in itertools.product(*("اأإآ" if word[i] in "اأإآ" else "هة" for i in places)):
        w = list(word)
        for i, c in zip(places, letters):
            w[i] = c
        w = "".join(w)
        if w != word and counts.get(w, 0) > counts[word] and right(w):
            options.append((-counts[w], w))
    return min(options)[1] if options else None


def clean():
    import spelling
    db = sqlite3.connect(os.path.join(FOLDER, "ar.db"))
    ids = {w: (i, n, base) for i, w, n, base in db.execute("SELECT id, word, n, base FROM word")}
    wrong = [w for w in ids if not spelling.in_dictionary(w)]
    counts = {w: v[1] for w, v in ids.items()}
    moved, gone = {}, set()
    for w in wrong:
        better = spelled(w, spelling.in_dictionary, counts)
        if better:
            moved[w] = better
        elif w.startswith("ما") and len(w) > 4 and not w.startswith("ماز") and spelling.in_dictionary(w[2:]):
            gone.add(w)          # ماهذا: two words
    from arabic import fold
    for w, better in moved.items():
        i, n, base = ids[w]
        if better in ids:
            j = ids[better][0]
            db.execute("UPDATE word SET n = n + ?, base = base + ? WHERE id = ?", (n, base, j))
            db.execute("DELETE FROM word WHERE id = ?", (i,))
            gone.add((i, j))
        else:
            db.execute("UPDATE word SET word = ?, key = ? WHERE id = ?", (better, fold(better), i))
            ids[better] = (i, n, base)
    swap = dict(x for x in gone if isinstance(x, tuple))
    drop = {ids[w][0] for w in gone if isinstance(w, str)}
    for table, size in (("next", 2), ("next_two", 3)):
        merged = {}
        for *k, n in db.execute(f"SELECT * FROM {table}"):
            k = tuple(swap.get(i, i) for i in k)
            if not drop.intersection(k):
                merged[k] = merged.get(k, 0) + n
        db.execute(f"DELETE FROM {table}")
        db.executemany(f"INSERT INTO {table} VALUES ({', '.join('?' * (size + 1))})", ((*k, n) for k, n in merged.items()))
    db.executemany("DELETE FROM word WHERE id = ?", ((i,) for i in drop))
    db.commit()
    db.execute("VACUUM")
    print(f"{len(moved):,} misspellings corrected, {len(drop):,} joined words dropped, {len(wrong) - len(moved) - len(drop):,} names and rare words kept")
    print(list(moved.items())[:40])


if __name__ == "__main__":
    stems(*sys.argv[1:3])
    clean()
