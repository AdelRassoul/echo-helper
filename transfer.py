"""Partial export and import: a .echo file is a zip with a manifest and the original files."""
import hashlib
import json
import os
import re
import sqlite3
import tempfile
import time
import uuid
import zipfile
from pathlib import Path
from typing import List, Optional

from fastapi import APIRouter, File, UploadFile
from fastapi.responses import FileResponse
from pydantic import BaseModel
from starlette.background import BackgroundTask

import embedding
import extract
import library
import vectors
from database import ECHO_DIR, get_db_connection
from library import fail

router = APIRouter()

IMPORTS_DIR = ECHO_DIR / "imports"
FORMAT, FORMAT_VERSION = "echo-export", 1
MAX_IMPORT_BYTES = 1024 * 1024 * 1024
MAX_MANIFEST_BYTES = 200 * 1024 * 1024
MAX_TEXT_BYTES = 5 * 1024 * 1024
MAX_FILE_BYTES = 50 * 1024 * 1024
ORIGINS = {"manual", "auto_before_ai", "auto_before_restore"}
SIGNATURES = {"pdf": b"%PDF", "png": b"\x89PNG\r\n\x1a\n"}


def with_family(items, chosen):
    """The chosen keys, everything inside chosen folders, and the folders around them."""
    if chosen is None:
        return set(items)
    unknown = [k for k in chosen if k not in items]
    if unknown:
        fail(400, "validation_error", f"Unknown items: {unknown[:5]}")
    children = {}
    for key, parent in items.items():
        children.setdefault(parent, []).append(key)
    keep, stack = set(), list(chosen)
    while stack:
        key = stack.pop()
        if key not in keep:
            keep.add(key)
            stack.extend(children.get(key, []))
    for key in list(keep):
        while (key := items.get(key)) is not None and key not in keep:
            keep.add(key)
    return keep


def _write(z, build):
    manifest = {"format": FORMAT, "version": FORMAT_VERSION, "exported_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()), **build(z)}
    z.writestr("manifest.json", json.dumps(manifest, ensure_ascii=False))


def _send(build, name):
    """Builds the zip in a temporary file and deletes it once it has been sent."""
    IMPORTS_DIR.mkdir(parents=True, exist_ok=True)
    handle, path = tempfile.mkstemp(suffix=".tmp", dir=IMPORTS_DIR)
    os.close(handle)
    try:
        with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as z:
            _write(z, build)
    except BaseException:
        os.unlink(path)
        raise
    name = re.sub(r'[\\/:*?"<>|\x00-\x1f]', " ", name).strip()[:80] or "echo"
    return FileResponse(path, media_type="application/zip", filename=f"{name}.echo", background=BackgroundTask(os.unlink, path))


# ---------- export ----------

class LibraryExport(BaseModel):
    user_id: int
    book_ids: Optional[List[int]] = None


def _library_parts(conn, user_id, book_ids, with_vectors=True):
    """(the titles, what writes them into a zip)"""
    rows = {r["lib_book_id"]: r for r in conn.execute("SELECT * FROM library_book WHERE user_id = ? ORDER BY lib_book_id", (user_id,)).fetchall()}
    chosen = list(rows) if book_ids is None else list(dict.fromkeys(book_ids))
    if not chosen:
        fail(400, "nothing_selected", "Choose at least one book")
    if any(i not in rows for i in chosen):
        fail(404, "not_found", "Book not found")

    def build(z):
        books = []
        for n, book_id in enumerate(chosen, 1):
            b = rows[book_id]
            passages = conn.execute("SELECT * FROM library_chunk WHERE lib_book_id = ? ORDER BY position", (book_id,)).fetchall()
            item = {"key": n, "title": b["title"], "author": b["author"], "kind": b["kind"], "sha256": b["sha256"], "size_bytes": b["size_bytes"],
                    "n_words": b["n_words"], "file": f"books/{n}.{b['kind']}", "passage_count": len(passages), "vectors": None}
            z.write(b["file_path"], item["file"])
            if passages:
                item["passages"] = f"books/{n}.passages.json"
                z.writestr(item["passages"], json.dumps([[p["chapter"], p["text"]] for p in passages], ensure_ascii=False))
                # Travelling with the vectors means the other computer has nothing to compute.
                if with_vectors and all(p["vector_ref"] == embedding.MODEL_ID for p in passages):
                    found = vectors.get([p["lib_chunk_id"] for p in passages])
                    if len(found) == len(passages):
                        import numpy as np
                        data = np.array([found[p["lib_chunk_id"]] for p in passages], dtype="<f4").tobytes()
                        item["vectors"] = {"file": f"books/{n}.f32", "model": embedding.MODEL_ID, "dim": embedding.DIM}
                        z.writestr(item["vectors"]["file"], data)
            books.append(item)
        return {"kind": "library", "books": books}

    return [rows[i]["title"] for i in chosen], build


@router.post("/export/library")
def export_library(body: LibraryExport):
    conn = get_db_connection()
    try:
        titles, build = _library_parts(conn, body.user_id, body.book_ids)
        return _send(build, titles[0] if len(titles) == 1 else f"مكتبة صدى {len(titles)}")
    finally:
        conn.close()


class ProjectExport(BaseModel):
    node_ids: Optional[List[int]] = None
    include_snapshots: bool = True


def _project_parts(conn, project_id, node_ids=None, include_snapshots=True):
    project = conn.execute("SELECT * FROM project WHERE project_id = ?", (project_id,)).fetchone()
    if not project:
        fail(404, "not_found", "Project not found")
    nodes = conn.execute("SELECT * FROM node WHERE project_id = ? ORDER BY position, node_id", (project_id,)).fetchall()
    if node_ids == []:
        fail(400, "nothing_selected", "Choose at least one file")
    keep = with_family({n["node_id"]: n["parent_id"] for n in nodes}, node_ids)

    def build(z):
        out = []
        for n in nodes:
            if n["node_id"] not in keep:
                continue
            item = {"key": n["node_id"], "parent": n["parent_id"], "kind": n["kind"], "name": n["name"], "content": n["content"], "url": n["url"],
                    "created_at": n["created_at"], "file": None, "snapshots": []}
            if n["file_path"] and os.path.exists(n["file_path"]):
                item["file"] = f"files/{n['node_id']}.{n['kind']}"
                z.write(n["file_path"], item["file"])
            if include_snapshots:
                item["snapshots"] = [dict(s) for s in conn.execute(
                    "SELECT label, content, origin, created_at FROM snapshot WHERE node_id = ? ORDER BY created_at, snapshot_id", (n["node_id"],))]
            out.append(item)
        return {"kind": "project", "project": {"title": project["title"], "quote": project["quote"]}, "nodes": out}

    return project["title"], build


@router.post("/export/project/{project_id}")
def export_project(project_id: int, body: ProjectExport):
    conn = get_db_connection()
    try:
        title, build = _project_parts(conn, project_id, body.node_ids, body.include_snapshots)
        return _send(build, title)
    finally:
        conn.close()


# ---------- backup: several exports in one file ----------
# The browser encrypts this file before it leaves the computer. Nothing here is encrypted yet.

class BackupExport(BaseModel):
    user_id: int
    project_ids: List[int]
    book_ids: List[int]


@router.post("/export/backup")
def export_backup(body: BackupExport):
    conn = get_db_connection()
    try:
        # One moment in time: what is saved while this runs belongs to the next backup.
        conn.execute("BEGIN")
        mine = {r["project_id"] for r in conn.execute("SELECT project_id FROM project WHERE user_id = ?", (body.user_id,))}
        if any(i not in mine for i in body.project_ids):
            fail(404, "not_found", "Project not found")
        if not body.project_ids and not body.book_ids:
            fail(400, "nothing_selected", "Choose something to back up")
        parts = [("project", *_project_parts(conn, i)) for i in dict.fromkeys(body.project_ids)]
        if body.book_ids:
            # Without the vectors, which are larger than the books and can be computed again.
            titles, build = _library_parts(conn, body.user_id, body.book_ids, with_vectors=False)
            parts.append(("library", "المكتبة", build))

        def build_all(z):
            items = []
            for n, (kind, title, build) in enumerate(parts, 1):
                name = f"items/{n}.echo"
                with z.open(zipfile.ZipInfo(name), "w", force_zip64=True) as f, zipfile.ZipFile(f, "w", zipfile.ZIP_DEFLATED) as inner:
                    _write(inner, build)
                items.append({"key": n, "kind": kind, "title": title, "file": name})
            return {"kind": "backup", "items": items}

        return _send(build_all, "نسخة احتياطية")
    finally:
        conn.rollback()
        conn.close()


# ---------- import: look inside first, then bring in only what was chosen ----------

def bad(detail="This is not a valid Echo export"):
    fail(400, "invalid_export", detail)


def _open(path):
    try:
        return zipfile.ZipFile(path)
    except (zipfile.BadZipFile, OSError):
        bad()


def _read(z, name, limit):
    """Reads one member with a hard limit, whatever size the zip claims."""
    try:
        with z.open(name) as f:
            data = f.read(limit + 1)
    except (KeyError, zipfile.BadZipFile, RuntimeError, ValueError, TypeError, AttributeError, NotImplementedError, OSError):
        bad("The export is damaged")
    if len(data) > limit:
        bad("The export contains a file that is too large")
    return data


def _text(value, limit, default=None):
    if value is None:
        return default
    if not isinstance(value, str):
        bad()
    return value.strip()[:limit] or default


def _manifest(z):
    try:
        m = json.loads(_read(z, "manifest.json", MAX_MANIFEST_BYTES))
    except ValueError:
        bad()
    if not isinstance(m, dict) or m.get("format") != FORMAT:
        bad()
    if not isinstance(m.get("version"), int) or m["version"] > FORMAT_VERSION:
        fail(400, "export_too_new", "This file was made by a newer version of Echo")
    if m.get("kind") == "backup":
        fail(400, "is_backup", "This is a whole backup, restore it from the settings")
    items = m.get("books") if m.get("kind") == "library" else m.get("nodes") if m.get("kind") == "project" else None
    if not isinstance(items, list) or not all(isinstance(i, dict) and type(i.get("key")) is int for i in items) or len({i["key"] for i in items}) != len(items):
        bad()
    if m["kind"] == "library":
        if any(b.get("kind") not in extract.READERS for b in items):
            bad()
    else:
        parents = {i["key"]: i.get("parent") for i in items}
        kinds = {i["key"]: i.get("kind") for i in items}
        for i in items:
            name = i.get("name")
            if i.get("kind") not in ("folder", "txt", "md", "link", "pdf", "png") or not isinstance(name, str) or not name.strip() or "/" in name:
                bad()
            seen, key = set(), i["key"]
            while (key := parents.get(key)) is not None:
                if key in seen or kinds.get(key) != "folder":
                    bad()
                seen.add(key)
        if not isinstance(m.get("project"), dict):
            bad()
    return m


def _import_path(import_id):
    if not re.fullmatch(r"[0-9a-f]{32}", import_id):
        fail(404, "not_found", "Import not found")
    path = IMPORTS_DIR / f"{import_id}.echo"
    if not path.exists():
        fail(404, "not_found", "Import not found, choose the file again")
    return path


def clean_old_imports():
    if IMPORTS_DIR.exists():
        for f in IMPORTS_DIR.iterdir():
            if f.is_file() and f.stat().st_mtime < time.time() - 86400:
                f.unlink(missing_ok=True)


def _look_inside(import_id, user_id):
    path = IMPORTS_DIR / f"{import_id}.echo"
    with _open(path) as z:
        m = _manifest(z)
        sizes = {i.filename: i.file_size for i in z.infolist()}
    out = {"import_id": import_id, "kind": m["kind"], "exported_at": m.get("exported_at")}
    if m["kind"] == "library":
        conn = get_db_connection()
        try:
            have = {r["sha256"] for r in conn.execute("SELECT sha256 FROM library_book WHERE user_id = ?", (user_id,))}
        finally:
            conn.close()
        out["books"] = [{
            "key": b["key"], "title": _text(b.get("title"), 200, "كتاب"), "author": _text(b.get("author"), 200), "kind": b["kind"],
            "size_bytes": sizes.get(b.get("file"), 0), "passage_count": b.get("passage_count") or 0, "ready_for_search": bool(b.get("vectors")),
            "already_in_library": b.get("sha256") in have
        } for b in m["books"]]
    else:
        out["project"] = {"title": _text(m["project"].get("title"), 120, "مشروع"), "quote": _text(m["project"].get("quote"), 120)}
        out["nodes"] = [{"key": n["key"], "parent": n.get("parent"), "kind": n["kind"], "name": n["name"].strip()[:120],
                         "snapshot_count": len(n.get("snapshots") or [])} for n in m["nodes"]]
    return out


@router.post("/import")
def inspect_import(user_id: int, file: UploadFile = File(...)):
    clean_old_imports()
    import_id = uuid.uuid4().hex
    path = IMPORTS_DIR / f"{import_id}.echo"
    library.save_upload(file, path, MAX_IMPORT_BYTES)
    try:
        return _look_inside(import_id, user_id)
    except BaseException:
        path.unlink(missing_ok=True)
        raise


@router.post("/import/backup")
def inspect_backup(user_id: int, file: UploadFile = File(...)):
    """Opens a backup into separate imports, so each part can be brought in, or partly, or not at all."""
    clean_old_imports()
    path = IMPORTS_DIR / f"{uuid.uuid4().hex}.backup"
    library.save_upload(file, path, MAX_IMPORT_BYTES)
    made = []
    try:
        with _open(path) as z:
            try:
                m = json.loads(_read(z, "manifest.json", MAX_MANIFEST_BYTES))
            except ValueError:
                bad()
            items = m.get("items") if isinstance(m, dict) and m.get("format") == FORMAT and m.get("kind") == "backup" else None
            if not isinstance(items, list) or not items or len(items) > 1000 or not all(isinstance(i, dict) for i in items):
                bad()
            if not isinstance(m.get("version"), int) or m["version"] > FORMAT_VERSION:
                fail(400, "export_too_new", "This file was made by a newer version of Echo")
            out = []
            for item in items:
                import_id = uuid.uuid4().hex
                part = IMPORTS_DIR / f"{import_id}.echo"
                made.append(part)
                part.write_bytes(_read(z, item.get("file"), MAX_IMPORT_BYTES))
                out.append(_look_inside(import_id, user_id))
            return {"exported_at": m.get("exported_at"), "items": out}
    except BaseException:
        for part in made:
            part.unlink(missing_ok=True)
        raise
    finally:
        path.unlink(missing_ok=True)


class ImportApply(BaseModel):
    user_id: int
    keys: Optional[List[int]] = None              # books or nodes; null brings in everything
    target_project_id: Optional[int] = None       # project files only: null makes a new project
    include_snapshots: bool = True


@router.post("/import/{import_id}/apply")
def apply_import(import_id: str, body: ImportApply):
    path = _import_path(import_id)
    if body.keys == []:
        fail(400, "nothing_selected", "Choose at least one item")
    conn = get_db_connection()
    written = []
    try:
        if not conn.execute("SELECT 1 FROM app_user WHERE user_id = ?", (body.user_id,)).fetchone():
            fail(404, "not_found", "User not found")
        with _open(path) as z:
            m = _manifest(z)
            result = (_apply_library if m["kind"] == "library" else _apply_project)(conn, z, m, body, written)
    except BaseException as e:
        conn.rollback()
        for f in written:
            Path(f).unlink(missing_ok=True)
        if isinstance(e, sqlite3.IntegrityError):
            bad("The export contains data that does not fit")
        raise
    finally:
        conn.close()
    path.unlink(missing_ok=True)
    return result


@router.delete("/import/{import_id}")
def cancel_import(import_id: str):
    _import_path(import_id).unlink(missing_ok=True)
    return {"message": "Import cancelled"}


def _apply_library(conn, z, m, body, written):
    books = {b["key"]: b for b in m["books"]}
    keys = list(books) if body.keys is None else list(dict.fromkeys(body.keys))
    if any(k not in books for k in keys):
        fail(400, "validation_error", "Unknown items")
    added, skipped = [], 0
    for key in keys:
        b = books[key]
        path = library.BOOKS_DIR / f"{uuid.uuid4()}.{b['kind']}"
        path.parent.mkdir(parents=True, exist_ok=True)
        data = _read(z, b.get("file"), library.MAX_BOOK_BYTES)
        sha = hashlib.sha256(data).hexdigest()
        if conn.execute("SELECT 1 FROM library_book WHERE user_id = ? AND sha256 = ?", (body.user_id, sha)).fetchone():
            skipped += 1
            continue
        path.write_bytes(data)
        written.append(path)
        if not extract.looks_like(path, b["kind"]):
            bad()

        passages, matrix = [], None
        if b.get("passages"):
            try:
                passages = [(_text(c, 200), t) for c, t in json.loads(_read(z, b["passages"], MAX_MANIFEST_BYTES))]
            except (ValueError, TypeError):
                bad()
            if any(not isinstance(t, str) or not t.strip() for _, t in passages):
                bad()
        v = b.get("vectors")
        if passages and isinstance(v, dict) and v.get("model") == embedding.MODEL_ID and v.get("dim") == embedding.DIM:
            import numpy as np
            expected = len(passages) * embedding.DIM * 4
            raw = _read(z, v.get("file"), expected)
            if len(raw) == expected:
                matrix = np.frombuffer(raw, dtype="<f4").reshape(len(passages), embedding.DIM)
                if not np.isfinite(matrix).all() or not np.allclose(np.linalg.norm(matrix, axis=1), 1, atol=0.01):
                    matrix = None  # unusable: this computer will compute its own

        book_id = conn.execute(
            "INSERT INTO library_book (user_id, title, author, file_path, kind, size_bytes, sha256, n_words) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (body.user_id, _text(b.get("title"), 200, "كتاب"), _text(b.get("author"), 200), str(path), b["kind"], len(data), sha, sum(len(t.split()) for _, t in passages))
        ).lastrowid
        ids = library.add_passages(conn, book_id, passages)
        conn.commit()  # each book stands on its own: a later bad one doesn't undo it
        written.clear()
        if matrix is not None:
            with vectors.lock:
                for i in range(0, len(ids), 1000):
                    vectors.add(body.user_id, book_id, ids[i:i + 1000], matrix[i:i + 1000])
                conn.execute("UPDATE library_chunk SET vector_ref = ? WHERE lib_book_id = ?", (embedding.MODEL_ID, book_id))
                conn.execute("UPDATE library_book SET status = 'ready' WHERE lib_book_id = ?", (book_id,))
                conn.commit()
        else:
            library.enqueue(book_id)
        added.append(book_id)
    library.enqueue_kinds()
    return {"kind": "library", "book_ids": added, "added": len(added), "skipped": skipped}


def _free_name(taken, name):
    name = name.strip()[:120]
    if name.lower() not in taken:
        return name
    n = 2
    while (candidate := f"{name[:112]} ({n})").lower() in taken:
        n += 1
    return candidate


def _apply_project(conn, z, m, body, written):
    nodes = {n["key"]: n for n in m["nodes"]}
    keep = with_family({k: n.get("parent") for k, n in nodes.items()}, body.keys)
    conn.execute("BEGIN IMMEDIATE")
    project_id = body.target_project_id
    if project_id is None:
        project_id = conn.execute("INSERT INTO project (user_id, title, quote) VALUES (?, ?, ?)", (
            body.user_id, _text(m["project"].get("title"), 120, "مشروع"), _text(m["project"].get("quote"), 120))).lastrowid
    elif not conn.execute("SELECT 1 FROM project WHERE project_id = ? AND user_id = ?", (project_id, body.user_id)).fetchone():
        fail(404, "not_found", "Project not found")

    taken = {r["name"].strip().lower() for r in conn.execute("SELECT name FROM node WHERE project_id = ? AND parent_id IS NULL", (project_id,))}
    names, positions, new_ids = {None: taken}, {None: len(taken)}, {}

    def add(key):
        n, parent = nodes[key], nodes[key].get("parent")
        if parent is not None and parent not in new_ids:
            add(parent)
        if key in new_ids:
            return
        parent_id, kind = new_ids.get(parent), n["kind"]
        siblings = names.setdefault(parent_id, set())
        name = _free_name(siblings, n["name"])
        siblings.add(name.lower())
        content = url = file_path = None
        if kind in ("txt", "md"):
            content = n.get("content") or ""
            if not isinstance(content, str) or len(content.encode("utf-8", "replace")) > MAX_TEXT_BYTES:
                bad()
        elif kind == "link":
            url = _text(n.get("url"), 2000, "")
            if url and not re.match(r"https?://", url, re.I):
                url = ""  # never import javascript: and the like
        elif kind in SIGNATURES and n.get("file"):
            data = _read(z, n["file"], MAX_FILE_BYTES)
            if not data.startswith(SIGNATURES[kind]):
                bad()
            file_path = ECHO_DIR / "uploads" / f"{uuid.uuid4()}.{kind}"
            file_path.parent.mkdir(parents=True, exist_ok=True)
            file_path.write_bytes(data)
            written.append(file_path)
        position = positions.get(parent_id, 0)
        positions[parent_id] = position + 1
        node_id = new_ids[key] = conn.execute(
            "INSERT INTO node (project_id, parent_id, kind, name, position, content, url, file_path) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (project_id, parent_id, kind, name, position, content, url, str(file_path) if file_path else None)
        ).lastrowid
        if body.include_snapshots and kind in ("txt", "md"):
            for s in (n.get("snapshots") or [])[-100:]:
                if not isinstance(s, dict) or not isinstance(s.get("content"), str) or s.get("origin") not in ORIGINS:
                    bad()
                created = s.get("created_at")
                if not isinstance(created, str) or not re.fullmatch(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ", created):
                    bad()
                conn.execute("INSERT INTO snapshot (node_id, label, content, origin, created_at) VALUES (?, ?, ?, ?, ?)",
                             (node_id, _text(s.get("label"), 200), s["content"], s["origin"], created))

    for key in nodes:
        if key in keep:
            add(key)
    conn.commit()
    return {"kind": "project", "project_id": project_id, "added": len(new_ids)}
