"""Text preparation, paragraph labels, project analysis and saved AI results. Uses a throwaway folder and
stand-in models, so it touches none of your data.

    python test_classifier.py
"""
import os
import sys
import tempfile

sys.dont_write_bytecode = True
os.environ["ECHO_DATA_DIR"] = tempfile.mkdtemp(prefix="echo-test-")

import numpy as np
from fastapi.testclient import TestClient

import analysis
import classifier
import main

# Input and the answer of the original ArabertPreprocessor("aubmindlab/bert-base-arabertv02").
PREPARED = [
    ("قالَ: «مرحبًا!!!!» ثمّ... سكـــت، عام ١٩٩٥م؛ 50% (تقريبًا)",
     "قال : « مرحبا ! ! » ثم . . سكت ، عام 1995 م ؛ 50 % ( تقريبا )"),
    ("راسلني a@b.com أو زر http://x.com/a?b=1 يا @user",
     "راسلني [رابط] أو زر [رابط] يا [مستخدم]"),
    ("<b>نص</b><br />سطر\nجديد/قديم &amp; آخر",
     "نص سطر جديد - قديم آخر"),
    ("ههههههه 12كتاب كتاب12 ﴿آية﴾ ﷺ 😀",
     "هه 12 كتاب كتاب 12 آية"),
    ("يا ليلُ الصبُّ متى غدُهُ\n   أقيامُ الساعةِ موعدُهُ",
     "يا ليل الصب متى غده أقيام الساعة موعده"),
]
for text, expected in PREPARED:
    assert classifier.prepare(text) == expected, text
print("✅ Text is prepared exactly as it was for training.")

TYPES = ["رواية", "سيناريو ومسرح", "شعر", "مقال", "خبر صحفي", "مدونة", "سيرة ومذكرات", "نص ديني"]
GENRES = ["poetry", "أدبي", "جريمة"]
calls = []


def fake(texts, what):
    calls.append((what, len(texts)))
    if what == "genre":
        return np.array([[0.1, 0.2, 0.9 if "المحقق" in t else 0.3] for t in texts])
    out = np.full((len(texts), 8), 0.01)
    for row, t in zip(out, texts):
        if "ليل" in t:
            row[2] = 0.93
        elif "المحقق" in t:
            row[0] = 0.93
        elif "رأيي" in t:
            row[3] = 0.93
        else:
            row[0], row[3] = 0.45, 0.49
    return out


ready = False
classifier.is_ready = lambda: ready
classifier.classify = fake
classifier._load = lambda: ({"type": TYPES, "genre": GENRES, "genre_threshold": 0.4}, None, None)

NOVEL = "دخل المحقق الغرفة بهدوء ونظر إلى النافذة المكسورة ثم انحنى يلتقط زرًا صغيرًا من السجادة القديمة. " * 2
OPINION = "في رأيي أن المدينة تحتاج إلى حدائق أكثر من حاجتها إلى الأبراج، وهذا ما يغفله المخططون دائمًا. " * 2
UNSURE = "كانت الأوراق على الطاولة والساعة تشير إلى العاشرة، ولم يكن في البيت أحد غير القطة النائمة. " * 2
VERSES = ["يا ليل الصب متى غده", "أقيام الساعة موعده", "رقد السمار فأرقه", "أسف للبين يردده"]

with TestClient(main.app, raise_server_exceptions=False) as http:
    user, other = (http.post("/users", json={"cloud_user_id": i, "username": str(i), "display_name": "x"}).json()["user_id"] for i in (1, 2))
    http.headers["X-Echo-User"] = str(user)
    project = http.post("/projects", json={"user_id": user, "title": "رواية"}).json()["project_id"]
    paragraphs = [*VERSES, "", NOVEL, OPINION, UNSURE, "قصير"]
    node = http.post("/nodes", json={"project_id": project, "kind": "md", "name": "a", "content": "\n".join(paragraphs)}).json()["node_id"]

    def labels(texts, who=user):
        return http.post("/writing/labels", json={"user_id": who, "node_id": node, "paragraphs": texts})

    assert labels(paragraphs).json()["code"] == "classifier_missing"
    early = http.get(f"/projects/{project}/analysis").json()
    assert early["types"] is None and early["style"]["words"] > 50 and early["classifier"] is False
    ready = True
    got = labels(paragraphs).json()
    by = {x["paragraph"]: x for x in got["labels"]}
    assert got["pending"] == 0 and [by[i]["type"] for i in range(4)] == ["شعر"] * 4 and all(by[i]["show"] for i in range(4))
    assert by[5]["show"] and by[5]["type"] == "رواية" and 8 not in by
    assert by[6]["type"] == "مقال" and not by[6]["show"]      # sure, but not a type it is reliable at
    assert by[7]["certainty"] == "uncertain" and not by[7]["show"]
    print("✅ Verses are judged together, and only sure, reliable labels are shown.")

    calls.clear()
    labels(paragraphs)
    assert calls == []
    labels([*paragraphs, NOVEL + "أضاف سطرًا"])
    assert calls == [("type", 1), ("genre", 1)]
    many = labels([f"{UNSURE} {i}" for i in range(20)]).json()
    assert many["pending"] == 12 and len(many["labels"]) == 8
    assert labels(paragraphs, other).status_code == 404
    assert http.get(f"/projects/{project}/analysis", headers={"X-Echo-User": str(other)}).status_code == 404
    print("✅ Only changed paragraphs are read again, a few at a time, and only for their owner.")

    kind = lambda index: http.post("/writing/kind", json={"paragraphs": paragraphs, "index": index})
    assert kind(2).json()["types"][0]["name"] == "شعر" and kind(5).json()["types"][0]["name"] == "رواية"
    assert [g["name"] for g in kind(5).json()["genres"]] == ["جريمة"] and kind(5).json()["missing"] == 0
    assert kind(8).json()["types"] is None and 0 < kind(8).json()["missing"] <= 70 and kind(99).status_code == 422
    print("✅ One passage is read for type and genres, or says how much is missing.")

    text = "\n".join([NOVEL] * 5 + ["- من أنت؟", "- لا أحد!"])
    big = http.post("/projects", json={"user_id": user, "title": "ثانٍ"}).json()["project_id"]
    http.post("/nodes", json={"project_id": big, "kind": "md", "name": "a", "content": text})
    seen = http.get(f"/projects/{big}/analysis").json()
    assert seen["types"][0]["name"] == "رواية" and seen["types"][0]["certainty"] == "confident" and [g["name"] for g in seen["genres"]] == ["جريمة"]
    assert seen["read"] == 5 and "المحقق" in seen["topics"] and 0 < seen["style"]["dialogue"] < 0.1 and seen["style"]["questions"] > 0
    empty = http.post("/projects", json={"user_id": user, "title": "فارغ"}).json()["project_id"]
    nothing = http.get(f"/projects/{empty}/analysis").json()
    assert nothing["enough"] is False and nothing["types"] is None and nothing["topics"] == []
    print("✅ The project analysis counts honestly and says when there is too little text.")

    # Every passage of the library and every long paragraph is read in the background, and has its share in the search.
    import embedding
    import kinds
    import library
    import time
    embedding.is_ready = lambda: True
    embedding.embed = lambda texts, query=False: np.tile(np.eye(1, embedding.DIM, dtype="f4"), (len(texts), 1))   # all mean the same
    for name, body in (("رأي", OPINION * 8), ("بوليسية", NOVEL * 8)):
        http.post("/library", data={"user_id": user}, files={"file": (f"{name}.txt", body.encode())})
    for _ in range(100):
        library._queue.join()
        books = {b["title"]: b for b in http.get("/library", params={"user_id": user}).json()["books"]}
        if all(b["passages_classified"] == b["passage_count"] > 0 for b in books.values()):
            break
        time.sleep(0.05)
    assert books["بوليسية"]["kinds"]["types"][0]["name"] == "رواية" and books["بوليسية"]["kinds"]["genres"][0]["name"] == "جريمة" and books["رأي"]["kinds"]["types"][0]["name"] == "مقال"
    find = lambda text: http.post("/library/search", json={"user_id": user, "text": text, "limit": 50}).json()["results"]
    for text, first, last in ((NOVEL, "بوليسية", "رأي"), (OPINION, "رأي", "بوليسية")):
        got = find(text)
        assert got[0]["title"] == first and got[-1]["title"] == last and got[0]["kind_match"] > got[-1]["kind_match"] and got[0]["kind"]["types"]
    assert all(r["kind_match"] is None for r in find("المحقق"))      # too short to tell its kind
    conn = main.get_db_connection()
    assert conn.execute("SELECT COUNT(*) FROM paragraph_scores").fetchone()[0] >= 4
    conn.close()
    order, near = kinds.rerank({"a": 2.0, "b": 1.0}, np.array([1] + [0] * 7 + [0, 0, 1.0]), {"a": np.array([0, 1] + [0] * 6 + [1.0, 0, 0]), "b": np.array([1] + [0] * 7 + [0, 0, 1.0])})
    assert order == ["a", "b"] and near == {"a": 0.0, "b": 1.0}     # the meaning still decides most
    print("✅ Books and projects are classified by themselves, and their kind has a fifth of the say in a search.")

    def keep(kind="alternative_phrasing", status=200, **item):
        r = http.post(f"/nodes/{node}/suggestions", json={"kind": kind, "about": "المحدد", "items": [{"body": "صيغة", **item}, {"body": "أخرى", **item}]})
        assert r.status_code == status, r.text
        return r.json()

    first = keep()
    keep("web_snippet", source_title="كتاب", source_url="https://ar.wikisource.org/wiki/1")
    keep("web_snippet", 400)
    keep("web_snippet", 400, source_title="x", source_url="javascript:1")
    kept = http.get(f"/nodes/{node}/suggestions").json()["batches"]
    assert [b["kind"] for b in kept] == ["web_snippet", "alternative_phrasing"] and [i["body"] for i in kept[1]["items"]] == ["صيغة", "أخرى"] and kept[1]["about"] == "المحدد"
    assert http.put(f"/nodes/{node}/suggestions/{first['suggestion_ids'][0]}", json={"outcome": "accepted"}).status_code == 200
    assert http.get(f"/nodes/{node}/suggestions").json()["batches"][1]["items"][0]["outcome"] == "accepted"
    for method, path, body in [("GET", "", None), ("POST", "", {"kind": "inspire", "items": [{"body": "x"}]}), ("DELETE", "/" + first["batch"], None), ("PUT", f"/{first['suggestion_ids'][0]}", {"outcome": "pending"})]:
        assert http.request(method, f"/nodes/{node}/suggestions{path}", json=body, headers={"X-Echo-User": str(other)}).status_code == 404
    assert http.delete(f"/nodes/{node}/suggestions/{first['batch']}").status_code == 200
    __import__("suggestions").KEPT_PER_FILE = 60
    for _ in range(63):
        keep("inspire")
    assert len(http.get(f"/nodes/{node}/suggestions").json()["batches"]) == 60
    print("✅ AI results are kept with their file, can be removed, and stay with their owner.")

print("\n🎉 ALL CLASSIFIER TESTS PASSED")
