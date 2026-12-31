"""Paragraph labels and the project analysis page. The labels come from the writer's own
classifier; the style numbers are plain counting."""
import re
from collections import Counter

from fastapi import APIRouter
from pydantic import BaseModel, Field
from typing import List

import classifier
import embedding
import mywriting
import vectors
from arabic import WORD, fold, normalize, stem
from database import get_db_connection
from library import fail

router = APIRouter()

GROUP_LETTERS = 600     # what the classifier was trained on
SHORT = 160             # verses and lines of dialogue are judged together with their neighbours
MIN_LETTERS = 70        # it guesses confidently and wrongly on a single short sentence
MIN_VERSE_LETTERS = 40  # but three short lines together already look like what they are
NEW_LABELS_PER_CALL = 8
SAMPLE = 40             # passages read for a project, spread evenly over it
MIN_PASSAGES = 3
# The types it is reliable at. The others are mixed up too often to mark a writer's text with.
SHOWN_TYPES = {"شعر", "نص ديني", "سيناريو ومسرح", "رواية"}
GENRE_NAMES = {"poetry": "شعر"}


def letters(text):
    return sum(ch.isalpha() for ch in text)


def groups(paragraphs):
    """[(paragraph numbers, text)]: short neighbours are joined, up to 600 characters."""
    out, numbers, lines, size = [], [], [], 0

    def close():
        nonlocal numbers, lines, size
        if numbers and letters("".join(lines)) >= (MIN_VERSE_LETTERS if len(lines) >= 3 else MIN_LETTERS):
            out.append((numbers, "\n".join(lines)))
        numbers, lines, size = [], [], 0

    for i, text in enumerate(paragraphs):
        text = text.strip()
        if not text:
            continue
        if len(text) > SHORT:
            close()
            out.append(([i], text))
            continue
        if size + len(text) > GROUP_LETTERS:
            close()
        numbers.append(i)
        lines.append(text)
        size += len(text) + 1
    close()
    return out


class LabelsBody(BaseModel):
    user_id: int
    node_id: int
    paragraphs: List[str] = Field(max_length=5000)


@router.get("/models/classifier")
def classifier_status():
    return classifier.status()


@router.post("/models/classifier/download")
def classifier_download():
    classifier.start_download()
    return classifier.status()


@router.post("/writing/labels")
def paragraph_labels(body: LabelsBody):
    if not classifier.is_ready():
        fail(409, "classifier_missing", "The classifier is not installed yet")
    conn = get_db_connection()
    try:
        if not conn.execute("SELECT 1 FROM node n JOIN project p USING (project_id) WHERE n.node_id = ? AND p.user_id = ?", (body.node_id, body.user_id)).fetchone():
            fail(404, "not_found", "Node not found")
        types = classifier._load()[0]["type"]
        model_id = conn.execute("SELECT model_id FROM MODEL WHERE name = ?", (classifier.MODEL_ID,)).fetchone()["model_id"]
        found = [(numbers, text, mywriting.digest(text)) for numbers, text in groups(body.paragraphs)]
        known = {r["para_hash"]: (r["type_id"] - 1, r["confidence"]) for r in conn.execute(
            "SELECT para_hash, type_id, confidence FROM paragraph_label WHERE node_id = ? AND model_id = ? AND type_id IS NOT NULL", (body.node_id, model_id))}
        missing = list({d: t for _, t, d in found if d not in known}.items())
        now = missing[:NEW_LABELS_PER_CALL]
        if now:
            for (d, _), row in zip(now, classifier.classify([t for _, t in now], "type")):
                known[d] = (int(row.argmax()), min(1.0, float(row.max())))
        rows = [(i, d) for numbers, _, d in found if d in known for i in numbers]
        conn.execute("DELETE FROM paragraph_label WHERE node_id = ?", (body.node_id,))
        conn.executemany(
            "INSERT INTO paragraph_label (node_id, para_index, para_hash, type_id, confidence, certainty, model_id) VALUES (?, ?, ?, ?, ?, ?, ?)",
            [(body.node_id, i, d, known[d][0] + 1, known[d][1], classifier.certainty(known[d][1]), model_id) for i, d in rows])
        conn.commit()
        return {"labels": [
            {"paragraph": i, "type": types[known[d][0]], "confidence": round(known[d][1], 4), "certainty": classifier.certainty(known[d][1]),
             "show": known[d][1] >= 0.7 and types[known[d][0]] in SHOWN_TYPES} for i, d in rows], "pending": len(missing) - len(now)}
    finally:
        conn.close()


class KindBody(BaseModel):
    paragraphs: List[str] = Field(max_length=5000)
    index: int = Field(ge=0)


def read_kind(texts):
    """What the classifier says of these passages together: types add up to 1, each genre stands alone."""
    labels = classifier._load()[0]
    types = classifier.classify(texts, "type").mean(0)
    genres = classifier.classify(texts, "genre").mean(0)
    return {"types": [{"name": labels["type"][i], "score": round(float(types[i]), 3), "certainty": classifier.certainty(types[i])}
                      for i in types.argsort()[::-1][:3] if types[i] >= 0.05],
            "genres": [{"name": GENRE_NAMES.get(labels["genre"][i], labels["genre"][i]), "score": round(float(genres[i]), 3), "certainty": classifier.certainty(genres[i])}
                       for i in genres.argsort()[::-1][:4] if genres[i] >= labels["genre_threshold"]]}


@router.post("/writing/kind")
def passage_kind(body: KindBody):
    """Type and genres of the passage a paragraph belongs to, or how many letters are still missing."""
    if not classifier.is_ready():
        fail(409, "classifier_missing", "The classifier is not installed yet")
    if body.index >= len(body.paragraphs):
        fail(422, "invalid", "No such paragraph")
    text = next((text for numbers, text in groups(body.paragraphs) if body.index in numbers), None)
    if text is None:
        return {"types": None, "genres": None, "missing": max(1, MIN_LETTERS - letters(body.paragraphs[body.index]))}
    return {**read_kind([text]), "missing": 0}


# ---------- project analysis ----------

COMMON = {fold(w) for w in """في من على الى إلى عن أن إن ان لا ما لم لن قد هو هي هم هن هما أنا أنت نحن كان كانت كانوا يكون تكون هذا هذه هؤلاء ذلك تلك التي الذي الذين اللواتي ثم أو أم
بل كل بعض بعد قبل مع بين كما حتى إذا إذ لو لولا غير أي أية كيف متى أين لماذا ماذا هل نعم كلا عند عندما عنده حين حينما حيث منذ خلال حول فوق تحت أمام خلف وراء داخل خارج دون سوى فقط أيضا ليس ليست لست
له لها لهم لي لك لنا به بها بهم بي بك بنا فيه فيها فيهم منه منها منهم مني عليه عليها عليهم علي عنه عنها إليه إليها إليهم إلي معه معها معهم كأن كأنه كأنها لأن لأنه لأنها لكن لكنه لكنها إنه إنها إني إنني أنه أنها أني أنني
قال قالت يقول تقول قلت سأل أجاب جاء ذهب عاد أخذ جعل صار أصبح بدأ ظل راح مثل أكثر أقل جدا كثيرا قليلا مرة شيء شيئا أحد واحد واحدة اثنان نفس نفسه نفسها يا أيها أيتها مما عما فيما بينما كلما عندئذ بهدوء دخل دخلت خرج خرجت نظر نظرت وقف وقفت جلس جلست رأى رأت عرف تعرف يعرف هنا هناك الآن اليوم يوم تماما ربما فإن فإذا فلم فلا ولم ولا وما وقد ولكن وكان وكانت وهو وهي وفي ومن وعلى وإن وأن""".split()}
SENTENCE_END = re.compile(r"[.!؟?…\n]+")


def style(text):
    words = WORD.findall(normalize(text))
    sentences = [s for s in SENTENCE_END.split(text) if len(WORD.findall(s)) > 0]
    # Variety over windows of one length, or a long novel would always look poorer than a page.
    size = 500
    windows = [words[i:i + size] for i in range(0, len(words) - size + 1, size)] or [words]
    variety = sum(len({fold(w) for w in part}) / max(1, len(part)) for part in windows) / len(windows)
    lines = [line.strip() for line in text.split("\n") if line.strip()]
    spoken = sum(letters(line) if line[0] in "-–—" else sum(letters(q) for q in re.findall(r"[«\"“]([^»\"”]+)[»\"”]", line)) for line in lines)
    return {
        "words": len(words), "words_per_sentence": round(len(words) / max(1, len(sentences)), 1), "variety": round(variety, 2),
        "dialogue": round(spoken / max(1, letters(text)), 3),
        "questions": round(len(re.findall(r"[؟?!]+", text)) / max(1, len(sentences)), 3)}


def topics(text, limit=8):
    """Words this project returns to, by stem, shown in the form it uses most."""
    forms = {}
    for word in WORD.findall(normalize(text)):
        if len(word) > 2 and fold(word) not in COMMON and not word.isascii():
            bare = word[1:] if word[0] == "و" and len(word) > 4 else word   # ونظر is نظر
            if fold(bare) not in COMMON:
                forms.setdefault(stem(word), Counter())[bare] += 1
    counted = sorted(((sum(c.values()), c.most_common(1)[0][0]) for s, c in forms.items() if len(s) > 2), key=lambda x: -x[0])
    return [word for n, word in counted[:limit] if n >= 3]


def close_books(conn, user_id, texts):
    """Books that hold the nearest passage to several of the project's paragraphs."""
    known = mywriting.known_vectors(conn, [mywriting.digest(t) for t in texts])
    if not known or not vectors.count():
        return {"books": [], "compared": 0}
    votes = Counter()
    for v in known.values():
        best = vectors.search(user_id, v.reshape(1, -1), 1)
        if best:
            votes[best[0][0]] += 1
    books = Counter()
    for chunk_id, n in votes.items():
        row = conn.execute("SELECT b.title FROM library_chunk c JOIN library_book b USING (lib_book_id) WHERE c.lib_chunk_id = ? AND b.user_id = ?", (chunk_id, user_id)).fetchone()
        if row:
            books[row["title"]] += n
    return {"books": [{"title": t, "paragraphs": n} for t, n in books.most_common(3)], "compared": len(known)}


def spread(items, limit):
    return items if len(items) <= limit else [items[int(i * len(items) / limit)] for i in range(limit)]


@router.get("/projects/{project_id}/analysis")
def project_analysis(project_id: int):
    conn = get_db_connection()
    try:
        project = conn.execute("SELECT user_id FROM project WHERE project_id = ?", (project_id,)).fetchone()
        if not project:
            fail(404, "not_found", "Project not found")
        files = [r["content"] for r in conn.execute("SELECT content FROM node WHERE project_id = ? AND content IS NOT NULL ORDER BY node_id", (project_id,)) if r["content"].strip()]
        text = "\n".join(files)
        passages = [t for content in files for _, t in groups(content.split("\n"))]
        out = {"files": len(files), "passages": len(passages), "read": 0, "types": None, "genres": None, "classifier": classifier.is_ready(),
               "enough": len(passages) >= MIN_PASSAGES, "style": style(text), "topics": topics(text), "close_books": {"books": [], "compared": 0}}
        if embedding.is_ready():
            written = spread([t for t in re.split(r"\n+", text) if mywriting.long_enough(t)], SAMPLE)
            out["close_books"] = close_books(conn, project["user_id"], written)
        if out["classifier"] and out["enough"]:
            sample = spread(passages, SAMPLE)
            out["read"] = len(sample)
            out.update(read_kind(sample))
        return out
    finally:
        conn.close()
