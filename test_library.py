"""Library, search, export and import. Uses a throwaway folder and a stand-in for the
search model, so it touches none of your data and needs no download.

    python test_library.py
"""
import os
import sys
import tempfile

sys.dont_write_bytecode = True
os.environ["ECHO_DATA_DIR"] = tempfile.mkdtemp(prefix="echo-test-")

import hashlib
import io
import json
import re
import time
import zipfile
import zlib
from pathlib import Path

import numpy as np
from docx import Document
from fastapi.testclient import TestClient

import arabic
import embedding
import extract
import library
import main
import transfer
import vectors
import writing

DATA = Path(os.environ["ECHO_DATA_DIR"])
model_installed = False


def fake_embed(texts, query=False):
    """Texts sharing words get close vectors: enough to test everything around the model."""
    if not model_installed:
        raise embedding.ModelMissing()
    out = np.zeros((len(texts), embedding.DIM), dtype=np.float32)
    for row, text in zip(out, texts):
        for word in re.findall(r"\w+", arabic.normalize(text)):
            row[zlib.crc32(word.encode()) % embedding.DIM] += 1
        row[0] += 0.01
    return out / np.linalg.norm(out, axis=1, keepdims=True)


embedding.is_ready = lambda: model_installed
embedding.embed = fake_embed


def ok(message):
    print(f"✅ {message}")


SEA = "كان البحّار ينظر إلى الموج العالي والسفينة تبتعد عن المرفأ في الليل البارد. "
CITY = "كانت المدينة تستيقظ ببطء والضوء يتسلل من بين الأبنية القديمة كأنه يستأذن الجدران. "


def docx_book():
    doc = Document()
    doc.add_heading("الفصل الأول", 1)
    doc.add_paragraph(CITY * 6)
    doc.add_heading("الفصل الثاني", 1)
    doc.add_paragraph(SEA * 6)
    f = io.BytesIO()
    doc.save(f)
    return f.getvalue()


def epub_book():
    f = io.BytesIO()
    with zipfile.ZipFile(f, "w") as z:
        z.writestr("META-INF/container.xml", '<container xmlns="urn:oasis:names:tc:opendocument:xmlns:container"><rootfiles><rootfile full-path="OPS/c.opf"/></rootfiles></container>')
        z.writestr("OPS/c.opf", '<package xmlns="http://www.idpf.org/2007/opf"><metadata xmlns:dc="http://purl.org/dc/elements/1.1/"><dc:title>كتاب البحر</dc:title><dc:creator>كاتب</dc:creator></metadata>'
                   '<manifest><item id="b" href="b.xhtml"/><item id="a" href="a.xhtml"/></manifest><spine><itemref idref="a"/><itemref idref="b"/></spine></package>')
        z.writestr("OPS/a.xhtml", f"<html><head><title>x</title><style>p{{}}</style></head><body><h1>البداية</h1><p>{CITY}</p></body></html>")
        z.writestr("OPS/b.xhtml", f"<html><body><h2>النهاية</h2><p>{SEA}</p></body></html>")
    return f.getvalue()


with TestClient(main.app, raise_server_exceptions=False) as http:
    user = http.post("/users", json={"cloud_user_id": 1, "username": "a", "display_name": "a"}).json()["user_id"]
    other = http.post("/users", json={"cloud_user_id": 2, "username": "b", "display_name": "b"}).json()["user_id"]

    http.headers["X-Echo-User"] = str(user)

    def upload(name, data, who=user, **form):
        return http.post("/library", data={"user_id": who, **form}, files={"file": (name, data)})

    def settled(book_id):
        for _ in range(200):
            book = http.get(f"/library/{book_id}").json()
            if book["status"] in ("ready", "failed", "waiting_model"):
                return book
            time.sleep(0.05)
        raise AssertionError(f"book {book_id} never finished: {book}")

    def books(who=user):
        return http.get("/library", params={"user_id": who}).json()["books"]

    # ---- adding ----
    txt = upload("مدينة.txt", (CITY * 30).encode()).json()
    book = settled(txt["book_id"])
    assert book["status"] == "waiting_model" and book["title"] == "مدينة" and book["passage_count"] >= 3
    page = http.get(f"/library/{txt['book_id']}/passages", params={"limit": 2}).json()
    assert len(page["passages"]) == 2 and page["total"] == book["passage_count"]
    assert all(len(p["text"]) <= extract.MAX_CHARS for p in page["passages"])
    early = http.post("/library/search", json={"user_id": user, "text": "مدينتها والجُدران"}).json()
    assert early["by_meaning"] is False and "المدينة" in early["results"][0]["text"] and early["results"][0]["similarity"] is None
    assert http.post("/library/search", json={"user_id": user, "text": 'سفينة" OR *'}).json()["results"] == []
    ok("A book can be read, and searched by word, before the search model is installed.")

    model_installed = True
    library.model_ready()
    library._queue.join()
    assert settled(txt["book_id"])["status"] == "ready"
    ok("Waiting books continue by themselves once the model arrives.")

    word = settled(upload("بحر.docx", docx_book(), author="كاتب ما").json()["book_id"])
    assert word["status"] == "ready" and word["author"] == "كاتب ما" and word["passages_done"] == word["passage_count"]
    chapters = {p["chapter"] for p in http.get(f"/library/{word['book_id']}/passages").json()["passages"]}
    assert chapters == {"الفصل الأول", "الفصل الثاني"}
    epub = settled(upload("x.epub", epub_book()).json()["book_id"])
    assert (epub["title"], epub["author"], epub["status"]) == ("كتاب البحر", "كاتب", "ready")
    assert [p["chapter"] for p in http.get(f"/library/{epub['book_id']}/passages").json()["passages"]] == ["البداية", "النهاية"]
    pdf = lambda name: settled(upload(f"{name}.pdf", (Path(__file__).parent / "samples" / f"{name}.pdf").read_bytes()).json()["book_id"])
    read = lambda b: " ".join(p["text"] for p in http.get(f"/library/{b['book_id']}/passages").json()["passages"])
    text = read(pdf("no_spaces"))
    assert text.startswith("كان الحارس العجوز يفتح باب الدكان كل ليلة، ثم يجلس على العتبة ويعدّ المصابيح في الشارع الطويل. قالت له الطفلة: لماذا تعدّها") and not extract.mashed(text)
    text = extract.read_pdf(Path(__file__).parent / "samples" / "no_spaces_mixed.pdf")[0][1]   # numbers, English and brackets
    assert "في عام 1995 اشترى" in text and " 12 كتابًا من مكتبة " in text and "ودفع 3.5 دولارات. قال: «لا بأس» ثم مضى إلى الأبد (ربما)." in text, text
    ok("A PDF that stores its letters without spaces is still read as words.")
    old = settled(upload("قديم.txt", (SEA * 3).encode("cp1256", "ignore")).json()["book_id"])
    assert "الموج" in http.get(f"/library/{old['book_id']}/passages").json()["passages"][0]["text"]
    ok("Word, EPUB and old Windows text files are read with their chapters.")

    res = upload("copy.txt", (CITY * 30).encode())
    assert res.status_code == 409 and res.json()["code"] == "duplicate_book" and res.json()["book_id"] == txt["book_id"]
    for name, data in (("a.exe", b"MZ"), ("a.pdf", b"text"), ("a.docx", b"text"), ("a.txt", b"%PDF-1.7")):
        assert upload(name, data).json()["code"] == "unsupported_file_type"
    assert upload("x.txt", b"hi", who=999).status_code == 400
    empty = settled(upload("empty.txt", "قصير".encode()).json()["book_id"])
    assert empty["status"] == "failed" and empty["error_code"] == "no_text"
    assert settled(upload("broken.pdf", b"%PDF-1.4 garbage").json()["book_id"])["status"] == "failed"
    assert len(list((DATA / "library").iterdir())) == len(books())
    ok("Duplicates, wrong types and empty books are refused clearly, with no leftover files.")

    # ---- search ----
    def search(text, who=user, **extra):
        return http.post("/library/search", json={"user_id": who, "text": text, **extra}).json()["results"]

    hit = search("المَوْج العالي", limit=3)[0]
    assert "الموج" in hit["text"] and hit["title"] and 0 <= hit["similarity"] <= 1
    assert {h["book_id"] for h in search("المدينة", book_ids=[epub["book_id"]])} == {epub["book_id"]}
    assert search("المدينة", who=other) == [] and search("المدينة", book_ids=[]) == []
    assert len({arabic.stem(w) for w in ("السفينة", "والسفينة", "سفينتها", "سفينة", "بالسفينة")}) == 1
    ok("Search finds the right passage, ignores vowel marks, and never crosses users.")

    # ---- partial export and import of the library ----
    res = http.post("/export/library", json={"user_id": user, "book_ids": [word["book_id"], epub["book_id"]]})
    assert res.status_code == 200 and "content-disposition" in res.headers
    archive = res.content
    assert http.post("/export/library", json={"user_id": other, "book_ids": [word["book_id"]]}).status_code == 404
    assert http.post("/export/library", json={"user_id": user, "book_ids": []}).json()["code"] == "nothing_selected"

    def inspect(data, who=user):
        return http.post("/import", params={"user_id": who}, files={"file": ("x.echo", data)})

    seen = inspect(archive, other).json()
    assert [b["title"] for b in seen["books"]] == ["بحر", "كتاب البحر"] and all(b["ready_for_search"] for b in seen["books"])
    embedding.embed = lambda *a, **k: (_ for _ in ()).throw(AssertionError("vectors were recomputed"))
    done = http.post(f"/import/{seen['import_id']}/apply", json={"user_id": other, "keys": [seen["books"][1]["key"]]}).json()
    embedding.embed = fake_embed
    assert done["added"] == 1 and [b["title"] for b in books(other)] == ["كتاب البحر"] and books(other)[0]["status"] == "ready"
    assert "الموج" in search("الموج", who=other)[0]["text"]
    ok("Two of the books were exported, one was imported, and it was searchable without recomputing.")

    again = inspect(archive, other).json()
    assert [b["already_in_library"] for b in again["books"]] == [False, True]
    done = http.post(f"/import/{again['import_id']}/apply", json={"user_id": other}).json()
    assert (done["added"], done["skipped"]) == (1, 1)
    assert http.post(f"/import/{again['import_id']}/apply", json={"user_id": other}).status_code == 404
    ok("Importing again skips what is already there.")

    # ---- partial export and import of a project ----
    project = http.post("/projects", json={"user_id": user, "title": "رواية", "quote": "اقتباس"}).json()["project_id"]

    def node(kind, name, parent=None, **extra):
        return http.post("/nodes", json={"project_id": project, "parent_id": parent, "kind": kind, "name": name, **extra}).json()["node_id"]

    part = node("folder", "الجزء الأول")
    one = node("md", "الفصل ١", part, content="نص أول")
    two = node("md", "الفصل ٢", part, content="نص ثان")
    refs = node("folder", "مراجع")
    image = node("png", "صورة", refs)
    png = b"\x89PNG\r\n\x1a\nabc"
    http.post(f"/nodes/{image}/upload", files={"file": ("a.png", png)})
    http.post(f"/nodes/{two}/snapshots", json={"label": "قديمة"})
    http.put(f"/nodes/{two}/content", json={"content": "نص ثان معدل"})

    def tree(pid):
        nodes = http.get("/nodes", params={"project_id": pid}).json()["nodes"]
        names = {n["node_id"]: n["name"] for n in nodes}
        return {(names.get(n["parent_id"]), n["name"]) for n in nodes}, nodes

    res = http.post(f"/export/project/{project}", json={"node_ids": [two, refs]})
    seen = inspect(res.content).json()
    assert {n["name"] for n in seen["nodes"]} == {"الجزء الأول", "الفصل ٢", "مراجع", "صورة"}
    key = {n["name"]: n["key"] for n in seen["nodes"]}
    done = http.post(f"/import/{seen['import_id']}/apply", json={"user_id": user, "keys": [key["الفصل ٢"]]}).json()
    names, nodes = tree(done["project_id"])
    assert names == {("الجزء الأول", "الفصل ٢"), (None, "الجزء الأول")}
    copy = next(n["node_id"] for n in nodes if n["name"] == "الفصل ٢")
    assert http.get(f"/nodes/{copy}/content").json()["content"] == "نص ثان معدل"
    assert [s["label"] for s in http.get(f"/nodes/{copy}/snapshots").json()["snapshots"]] == ["قديمة"]
    ok("One chapter can be exported and imported alone, with its folder and snapshots.")

    seen = inspect(http.post(f"/export/project/{project}", json={}).content).json()
    done = http.post(f"/import/{seen['import_id']}/apply", json={"user_id": user, "target_project_id": project}).json()
    names, nodes = tree(project)
    assert done["added"] == 5 and (None, "الجزء الأول (2)") in names and (None, "الجزء الأول") in names
    copies = [n for n in nodes if n["name"] == "صورة"]
    assert len(copies) == 2 and all(http.get(f"/nodes/{n['node_id']}/file").content == png for n in copies)
    ok("Importing into an existing project keeps both versions.")

    # ---- a whole backup ----
    mine = [p["project_id"] for p in http.get(f"/projects?user_id={user}").json()["projects"]]
    books = [b["book_id"] for b in http.get(f"/library?user_id={user}").json()["books"]]
    whole = http.post("/export/backup", json={"user_id": user, "project_ids": mine, "book_ids": books})
    assert whole.status_code == 200 and http.post("/import", params={"user_id": user}, files={"file": ("a.echo", whole.content)}).json()["code"] == "is_backup"
    opened = http.post("/import/backup", params={"user_id": other}, files={"file": ("a", whole.content)}, headers={"X-Echo-User": str(other)}).json()["items"]
    assert [i["kind"] for i in opened] == ["project"] * len(mine) + ["library"] and len(opened[-1]["books"]) == len(books)
    for item in opened:
        done = http.post(f"/import/{item['import_id']}/apply", json={"user_id": other}, headers={"X-Echo-User": str(other)})
        assert done.status_code == 200, done.text
    theirs = http.get(f"/projects?user_id={other}", headers={"X-Echo-User": str(other)}).json()["projects"]
    def contents(who):
        db = library.get_db_connection()
        try:
            return sorted((r["title"], r["name"], r["kind"], r["content"] or "", r["n"]) for r in db.execute(
                """SELECT p.title, n.name, n.kind, n.content, (SELECT COUNT(*) FROM snapshot s WHERE s.node_id = n.node_id) AS n
                   FROM node n JOIN project p USING (project_id) WHERE p.user_id = ?""", (who,)))
        finally:
            db.close()
    assert len(theirs) == len(mine) and contents(user) == contents(other) and len(contents(user)) > 3
    assert http.post("/export/backup", json={"user_id": other, "project_ids": mine, "book_ids": []}).status_code == 404
    assert http.post("/export/backup", json={"user_id": user, "project_ids": [], "book_ids": []}).json()["code"] == "nothing_selected"
    assert http.post("/import/backup", params={"user_id": user}, files={"file": ("a", b"nonsense")}).json()["code"] == "invalid_export"
    assert not list(transfer.IMPORTS_DIR.iterdir())
    for p in theirs:
        http.delete(f"/projects/{p['project_id']}", headers={"X-Echo-User": str(other)})
    for b in http.get(f"/library?user_id={other}", headers={"X-Echo-User": str(other)}).json()["books"]:
        library._queue.join()
        http.delete(f"/library/{b['book_id']}", headers={"X-Echo-User": str(other)})
    ok("A whole backup restores every project, file, snapshot and book into an empty account.")

    # ---- hostile or damaged files ----
    def forged(manifest, **files):
        f = io.BytesIO()
        with zipfile.ZipFile(f, "w", zipfile.ZIP_DEFLATED) as z:
            z.writestr("manifest.json", manifest if isinstance(manifest, str) else json.dumps(manifest))
            for name, data in files.items():
                z.writestr(name.replace("__", "/"), data)
        return f.getvalue()

    base = {"format": "echo-export", "version": 1, "kind": "project", "project": {"title": "x"}}
    n = lambda k, parent=None, kind="folder", **e: {"key": k, "parent": parent, "kind": kind, "name": f"n{k}", **e}
    for bad in (b"not a zip", forged("{"), forged("[]"), forged({**base, "format": "x"}), forged({**base, "nodes": "x"}),
                forged({**base, "nodes": [n(1, 2), n(2, 1)]}), forged({**base, "nodes": [n(1), n(1)]}), forged({**base, "nodes": [n(1, 9)]}),
                forged({**base, "nodes": [n(1, kind="exe")]}), forged({**base, "nodes": [{**n(1), "name": "../x"}]}), forged({**base, "nodes": [n("1")]})):
        res = inspect(bad)
        assert res.status_code == 400 and res.json()["code"] == "invalid_export", (res.status_code, res.text)
    assert inspect(forged({**base, "version": 2, "nodes": []})).json()["code"] == "export_too_new"
    before = len(http.get("/projects", params={"user_id": user}).json()["projects"]), len(list((DATA / "uploads").iterdir()))
    for nodes_ in ([n(1, kind="png", file="a"), n(2, kind="png", file="missing")], [n(1, kind="png", file="a"), n(2, kind="png", file="b")], [n(1, kind="txt", content=5)],
                   [n(1, kind="txt", snapshots=[{"content": "x", "origin": "zzz"}])]):
        seen = inspect(forged({**base, "nodes": nodes_}, a=png, b=b"<script>")).json()
        res = http.post(f"/import/{seen['import_id']}/apply", json={"user_id": user})
        assert res.status_code == 400 and res.json()["code"] == "invalid_export", res.text
    assert before == (len(http.get("/projects", params={"user_id": user}).json()["projects"]), len(list((DATA / "uploads").iterdir())))
    seen = inspect(forged({**base, "nodes": [n(1, kind="link", url="javascript:alert(1)")]})).json()
    done = http.post(f"/import/{seen['import_id']}/apply", json={"user_id": user}).json()
    link = tree(done["project_id"])[1][0]["node_id"]
    assert http.get(f"/nodes/{link}/content").json()["url"] == ""
    assert http.post("/import/../../x/apply", json={"user_id": user}).status_code == 404
    ok("Damaged or hostile files are refused and leave nothing half-imported.")

    # ---- help while writing ----
    book = http.post("/projects", json={"user_id": user, "title": "كتابة"}).json()["project_id"]
    file = lambda name, text: http.post("/nodes", json={"project_id": book, "kind": "md", "name": name, "content": text}).json()["node_id"]
    first = file("أول", "وصل شهريار إلى القصر. قال شهريار إن الليل طويل. الليل طويل دائما. الليل طويل. ثم كتب شه")

    def suggest(prefix="", previous="", who=user):
        return http.post("/writing/suggest", json={"user_id": who, "project_id": book, "prefix": prefix, "previous": previous})

    import language
    language.is_ready = lambda: False        # first the writer's own words alone
    suggest("شه")
    for _ in range(100):
        if not writing._building:
            break
        time.sleep(0.05)
    suggest("شه")                            # sees the books, and renews its words aside
    time.sleep(0.3)
    assert suggest("شه").json()["words"] == ["شهريار"]
    assert "المدينة" in suggest("المد").json()["words"] and "الأبنية" in suggest("الابن").json()["words"]
    assert suggest("", "الليل").json()["words"] == ["طويل"]
    assert suggest("ش").json()["words"] == [] and suggest("شهريار").json()["words"] == [] and suggest("شه", who=other).status_code == 404
    ok("The writer's own words: the project first, then the library, and never a half-typed word.")

    language.is_ready = language.FILE.exists
    def offered(prefix="", before=""):
        r = http.post("/writing/suggest", json={"user_id": user, "project_id": book, "prefix": prefix, "before": before})
        assert r.status_code == 200, r.text
        return [(i["text"], i["source"]) for i in r.json()["items"]]
    everyday = offered("المد")
    assert len(everyday) == 7 and everyday[0] == ("المدينة", "language") and len({w for w, _ in everyday}) == 7
    assert offered("شه")[-1] == ("شهريار", "project") and offered("شه")[0][1] == "language"
    assert offered("ال", "في آخر")[0] == ("الليل", "language") and offered("", "على الرغم")[0][0].startswith("من")
    assert offered("ان")[0][0][0] in "أإ" and all(w not in ("انا", "انت", "انها") for w, _ in offered("ان"))
    assert offered("ظظظظ") == [] and offered("", "ظظظظ") == [] and offered("%_'") == []
    assert suggest("المد").json()["words"] == [w for w, _ in everyday[:3]]
    ok("The language comes first, fitted to the words before, and the writer's own words follow.")

    # ---- finishing a sentence, and learning ----
    old = http.post("/projects", json={"user_id": user, "title": "رسائل"}).json()["project_id"]
    http.post("/nodes", json={"project_id": old, "kind": "txt", "name": "رسالة", "content": "وعد الحارس يونس أباه أن يعدّ المصابيح ما دام حيًّا، ولم يخبر أحدًا. نام.\nنظر الحارس يونس إلى البحر."})
    here = http.post("/nodes", json={"project_id": book, "kind": "txt", "name": "الآن", "content": "سار ليلا. وعد الحارس يو"}).json()["node_id"]
    def endings(prefix="", before="", who=user, project=book, **more):
        r = http.post("/writing/suggest", json={"user_id": who, "project_id": project, "prefix": prefix, "before": before, **more})
        return [(i["text"], i["source"], i["from"]) for i in r.json()["items"] if i["source"] in ("history", "echo")]
    whole = "يونس أباه أن يعدّ المصابيح ما دام حيًّا، ولم يخبر أحدًا"
    assert endings("يو", "وعد الحارس")[0] == (whole, "history", "رسائل · رسالة")
    assert endings("", "وعد الحارس")[0][0] == whole and endings("الحار", "وَعَدَ")[0][0].startswith("الحارس يونس أباه")
    assert endings("يو", "وعد الحارس", after=" أباه أن يعد") != [] and endings("", "وعد الحارس", after="يونس أباه أن") == []
    assert [w for w, _ in offered("يو", "وعد الحارس")][0] == "يونس"
    assert endings("", "نام") == [] and endings("زز", "وعد الحارس") == [] and endings("يو") == []
    long = "كلمة أولى " + " ".join(f"كلمة{chr(0x628 + i)}" for i in range(20)) + "."
    http.put(f"/nodes/{here}/content", json={"content": long})
    assert len(endings("", "كلمة أولى")[0][0].split()) == 14
    conn = main.get_db_connection()
    shelf = conn.execute("SELECT c.text, b.title FROM library_chunk c JOIN library_book b USING (lib_book_id) WHERE b.user_id = ? AND length(c.text) > 200 LIMIT 1", (user,)).fetchone()
    conn.close()
    start = re.findall(r"[\u0621-\u0652]+", shelf["text"])[:3]
    lines = [e for e in endings("", " ".join(start)) if e[1] == "echo"]
    assert all(len(e[0].split()) <= 6 and e[0].split()[0] in shelf["text"] for e in lines)
    ok(f"A sentence is finished from the writer's own work in every project, and books lend a few words ({len(lines)} here).")

    pick = lambda text, before="", who=user: http.post("/writing/chosen", json={"user_id": who, "before": before, "text": text}).json()
    assert offered("المد", "في")[0][1] == "language"
    pick("المدار", "في")
    assert offered("المد", "في")[0] == ("المدار", "picked") and offered("المد", "على")[0][1] == "language"
    assert offered("", "في")[0] == ("المدار", "picked")
    pick("المدار", "على")
    assert offered("المد", "من")[0] == ("المدار", "picked")
    assert pick("جملة طويلة من خمس كلمات") == {"kept": False}
    assert http.get("/writing/learned", params={"user_id": user}).json() == {"picked": 1}
    http.delete("/writing/learned", params={"user_id": user})
    assert offered("المد", "في")[0][1] == "language"
    ok("What the writer picks comes first next time, and can be forgotten.")

    # ---- spelling ----
    check = lambda *w, who=user: http.post("/writing/spelling", json={"user_id": who, "project_id": book, "words": list(w)}).json()["wrong"]
    assert check(*"كانت المدينة تستيقظ يعدّ أبى أبدأ وسيكتبونها فاستقبلوه إنترنت مسؤولية".split()) == []
    slips = "المدينه الى لاكن انت لأنة ذالك إنتهى شئ جدااااا".split()
    assert check(*slips, "Echo", "") == slips
    fix = lambda w, before="": http.post("/writing/corrections", json={"word": w, "before": before}).json()["items"]
    for w, right in zip(slips, "المدينة إلى لكن أنت لأنه ذلك انتهى شيء جدا".split()):
        assert fix(w)[0] == right, (w, fix(w))
    assert fix("ماهذا")[0] == "ما هذا" and fix("فيالبيت")[0] == "في البيت" and fix("abc") == []
    assert offered("مدرصة")[0] == ("مدرسة", "spelling")
    assert check("زرقشان") == ["زرقشان"]
    assert http.post("/writing/dictionary", json={"user_id": user, "word": "زرقشانُ"}).json() == {"word": "زرقشان"}
    assert check("زرقشان", "وزرقشان") == [] and http.get("/writing/dictionary", params={"user_id": user}).json() == {"words": ["زرقشان"]}
    http.delete("/writing/dictionary", params={"user_id": user, "word": "زرقشان"})
    assert check("زرقشان") == ["زرقشان"] and http.post("/writing/dictionary", json={"user_id": user, "word": "كلمتان هنا"}).status_code == 422
    ok("Misspelled words are found and corrected, right ones are left alone, and the writer's own words are kept.")

    # ---- updating ----
    import json as js
    import update
    release = {"tag_name": "v9.0.0", "assets": [{"name": "EchoSetup.exe", "size": 3, "digest": "sha256:" + hashlib.sha256(b"new").hexdigest(), "browser_download_url": update.OURS + "v9.0.0/EchoSetup.exe"}]}
    opened, ran, body = [], [], [b"new"]
    update.TRIES, update.PAUSE = 1, 0
    def web(request, timeout=0):
        opened.append(request.full_url)
        r = io.BytesIO(js.dumps(release).encode() if request.full_url == update.LATEST else body[0])
        r.status = 200
        return r
    real, update.urllib.request.urlopen, install, update.install = update.urllib.request.urlopen, web, update.install, lambda p: ran.append(p.read_bytes())
    try:
        assert http.post("/update").json()["code"] == "cannot_update"
        update._run()
        assert ran == [b"new"] and update._state["state"] == "installing"
        body[0] = b"bad"
        os.remove(next(iter(Path(tempfile.gettempdir()).glob("EchoSetup-v9.0.0.exe"))))
        update._run()
        assert len(ran) == 1 and update._state["state"] == "failed"
        release["assets"][0]["browser_download_url"] = "https://evil.example/EchoSetup.exe"
        update._run()
        release["tag_name"] = "v" + update.VERSION
        release["assets"][0]["browser_download_url"] = update.OURS + "x"
        update._run()
        assert len(ran) == 1 and update._state["state"] == "current" and not any("evil" in u for u in opened)
    finally:
        update.urllib.request.urlopen, update.install = real, install
    ok("An update runs only when it is newer, ours, and exactly what was published.")

    second = file("ثان", "سطر قصير\n" + CITY)
    unlike = "وصفة العدس بالكمون والبصل المقلي على نار هادئة لمدة ساعة كاملة"
    echo = lambda paragraphs, node=first: http.post("/writing/echoes", json={"user_id": user, "node_id": node, "paragraphs": paragraphs}).json()
    found = echo([unlike, "", CITY.replace("ببطء", "بهدوء")])
    assert [(e["paragraph"], e["node_id"], e["index"]) for e in found["echoes"]] == [(2, second, 1)] and found["pending"] == 0
    assert echo(["سطر", CITY], second)["echoes"] == []
    assert [e["index"] for e in echo([CITY, unlike, CITY], second)["echoes"]] == [2, 0]
    model_installed = False
    assert echo([CITY])["code"] == "model_missing"
    model_installed = True
    ok("Self-echo finds a similar paragraph elsewhere, and never a paragraph's own older version.")

    # ---- deleting and recovering ----
    total = vectors.count()
    path = http.get(f"/library/{word['book_id']}/file")
    assert path.status_code == 200
    assert http.delete(f"/library/{word['book_id']}").status_code == 200
    assert vectors.count() == total - word["passage_count"] and http.get(f"/library/{word['book_id']}").status_code == 404
    db = library.get_db_connection()
    assert db.execute("SELECT COUNT(*) FROM library_words").fetchone()[0] == db.execute("SELECT COUNT(*) FROM library_chunk").fetchone()[0]
    db.close()
    assert word["book_id"] not in {h["book_id"] for h in search("المدينة السفينة", limit=50)}
    vectors.collection().delete(where={"book_id": epub["book_id"]})
    library.start()
    library._queue.join()
    assert vectors.count() == total - word["passage_count"] and settled(epub["book_id"])["status"] == "ready"
    assert not [f for f in (DATA / "imports").iterdir() if f.suffix == ".tmp"]
    ok("Deleting removes everything, and lost vectors are rebuilt from the text.")

    # The writer's own projects are part of the library, and accounts stay apart.
    def everywhere(text, who=user, **extra):
        return http.post("/library/search", json={"user_id": who, "text": text, "sources": ["books", "writing"], "limit": 50, **extra}).json()

    LAMP = "أطفأت العجوز فانوسها النحاسي وتركت الزقاق كله غارقًا في عتمة لا يعرفها سواها."
    novel = http.post("/projects", json={"user_id": user, "title": "رواية الفانوس"}).json()["project_id"]
    page = http.post("/nodes", json={"project_id": novel, "kind": "md", "name": "المشهد", "content": f"قصير\n{LAMP}"}).json()["node_id"]
    first = everywhere("فانوس العجوز")
    assert first["writing_pending"] >= 1 and page in {r.get("node_id") for r in first["results"][:2]}   # by its words, at once
    library._queue.join()
    then = everywhere(LAMP)
    assert then["writing_pending"] == 0 and then["results"][0]["source"] == "writing" and then["results"][0]["similarity"] > 0.99
    assert then["results"][0]["project_title"] == "رواية الفانوس" and then["results"][0]["index"] == 1
    assert {r["source"] for r in everywhere("المدينة والعجوز")["results"]} == {"book", "writing"}
    assert page not in {r.get("node_id") for r in everywhere(LAMP, exclude_node_id=page)["results"]}
    assert all(r["source"] == "book" for r in search(LAMP, limit=50))
    http.put(f"/nodes/{page}/content", json={"content": SEA, "base_revision": http.get(f"/nodes/{page}/content").json()["revision"]})
    assert LAMP not in {r["text"] for r in everywhere(LAMP)["results"]}
    ok("The writer's own projects are searched with the books, always as they are now.")

    assert all(r["text"] != LAMP and r.get("project_id") != novel for r in everywhere("فانوس المدينة الموج", who=other)["results"])
    stranger = {"X-Echo-User": str(other)}
    book_id = epub["book_id"]
    for method, path, body in [
        ("GET", f"/library/{book_id}", None), ("GET", f"/library/{book_id}/passages", None), ("GET", f"/library/{book_id}/file", None),
        ("PUT", f"/library/{book_id}", {"title": "x"}), ("DELETE", f"/library/{book_id}", None), ("POST", f"/library/{book_id}/retry", None),
        ("GET", f"/projects/{novel}", None), ("DELETE", f"/projects/{novel}", None), ("GET", f"/nodes?project_id={novel}", None),
        ("GET", f"/nodes/{page}/content", None), ("DELETE", f"/nodes/{page}", None), ("GET", f"/nodes/{page}/snapshots", None),
        ("POST", "/nodes", {"project_id": novel, "kind": "md", "name": "y", "content": ""}),
        ("POST", f"/export/project/{novel}", {}), ("GET", f"/users/{user}", None),
    ]:
        for headers in (stranger, {"X-Echo-User": ""}):
            assert http.request(method, path, json=body, headers=headers).status_code == 404, (method, path)
    assert http.get(f"/library/{book_id}").status_code == 200 and http.get(f"/nodes/{page}/content").status_code == 200
    ok("One account cannot open, change or delete another account's books or projects.")

    embedding.use("multilingual-e5-small")
    vectors._collection = None
    library.start()
    library._queue.join()
    assert vectors.count() == total - word["passage_count"] and settled(epub["book_id"])["status"] == "ready"
    assert "المدينة" in search("المدينة", limit=1)[0]["text"]
    ok("Changing the search model prepares every book again by itself.")

print("\n🎉 ALL LIBRARY TESTS PASSED")
