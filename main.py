from fastapi import FastAPI, HTTPException, UploadFile, File, Query, Header, Request
from fastapi.responses import JSONResponse
from fastapi.middleware.cors import CORSMiddleware
from fastapi.exceptions import RequestValidationError
from starlette.exceptions import HTTPException as StarletteHTTPException
from starlette.concurrency import run_in_threadpool
from pydantic import BaseModel, Field, field_validator
from typing import Optional, List, Literal
import sqlite3
import os
import uuid
import difflib
import logging
import re
from contextlib import asynccontextmanager
from pathlib import Path
from datetime import datetime, timezone

import analysis
import library
import suggestions
import transfer
import update
import writing
from database import get_db_connection, ECHO_DIR

@asynccontextmanager
async def lifespan(app):
    transfer.clean_old_imports()
    library.start()
    yield

app = FastAPI(title="Echo Local Helper", lifespan=lifespan)
logger = logging.getLogger("echo_helper")

MAX_TEXT_BYTES = 5 * 1024 * 1024
MAX_FILE_BYTES = 50 * 1024 * 1024
FILE_SIGNATURES = {"pdf": b"%PDF", "png": b"\x89PNG\r\n\x1a\n"}


# Accounts on one computer share this helper, so everything opened by its number
# must belong to the account the page names in X-Echo-User. This keeps accounts apart
# inside Echo; it is not a password, and the files are open to whoever uses this Windows user.
OWNER_SQL = {
    "projects": "SELECT user_id FROM project WHERE project_id = ?",
    "nodes": "SELECT p.user_id FROM node n JOIN project p USING (project_id) WHERE n.node_id = ?",
    "library": "SELECT user_id FROM library_book WHERE lib_book_id = ?",
    "users": "SELECT user_id FROM app_user WHERE user_id = ?",
}


def belongs_to_someone_else(kind, number, user):
    conn = get_db_connection()
    try:
        row = conn.execute(OWNER_SQL[kind], (int(number),)).fetchone()
    finally:
        conn.close()
    return row is not None and str(row["user_id"]) != user


@app.middleware("http")
async def keep_accounts_apart(request: Request, call_next):
    user = request.headers.get("X-Echo-User")
    asked = re.match(r"/(?:export/)?(project|projects|nodes|library|users)/(\d{1,18})(?:/|$)", request.url.path)
    checks = [("projects" if asked[1] == "project" else asked[1], asked[2])] if asked else []
    in_project = request.query_params.get("project_id", "")
    if in_project.isdecimal() and len(in_project) < 19:
        checks.append(("projects", in_project))
    for kind, number in checks:
        if await run_in_threadpool(belongs_to_someone_else, kind, number, user):
            return JSONResponse(status_code=404, content={"detail": "Not found for this user (X-Echo-User)", "code": "not_found"})
    return await call_next(request)


# Added before CORS on purpose: CORS wraps it, so a 500 still reaches the page
# as readable JSON instead of looking like the helper is offline.
@app.middleware("http")
async def unexpected_errors_as_json(request: Request, call_next):
    try:
        return await call_next(request)
    except Exception:
        logger.exception("Unexpected error on %s %s", request.method, request.url.path)
        return JSONResponse(status_code=500, content={"detail": "Internal error", "code": "internal_error"})


@app.exception_handler(StarletteHTTPException)
async def custom_http_exception_handler(request: Request, exc: StarletteHTTPException):
    if isinstance(exc.detail, dict) and "code" in exc.detail:
        # Build response with detail, code, and any extra fields
        response_content = {
            "detail": exc.detail.get("detail", "Error"),
            "code": exc.detail["code"]
        }
        # Add any extra fields (like current_updated_at)
        for key, value in exc.detail.items():
            if key not in ["detail", "code"]:
                response_content[key] = value
        
        return JSONResponse(
            status_code=exc.status_code,
            content=response_content
        )
    return JSONResponse(
        status_code=exc.status_code,
        content={"detail": str(exc.detail), "code": "not_found" if exc.status_code == 404 else "validation_error"}
    )

@app.exception_handler(RequestValidationError)
async def custom_validation_exception_handler(request: Request, exc: RequestValidationError):
    for error in exc.errors():
        if "cloud_user_id" in error.get("loc", []):
            return JSONResponse(
                status_code=422,
                content={"detail": "cloud_user_id must be a positive integer", "code": "invalid_cloud_user_id"}
            )
    
    first_error = exc.errors()[0] if exc.errors() else {}
    return JSONResponse(
        status_code=422,
        content={"detail": first_error.get("msg", "Validation error"), "code": "invalid_body"}
    )

app.add_middleware(
    CORSMiddleware,
    allow_origins=["https://echo-mu-beryl.vercel.app", "http://localhost:5173"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
    expose_headers=["Content-Disposition"],
)

app.include_router(library.router)
app.include_router(transfer.router)
app.include_router(writing.router)
app.include_router(analysis.router)
app.include_router(suggestions.router)
app.include_router(update.router)

class UserCreate(BaseModel):
    cloud_user_id: Optional[int] = None
    username: str
    display_name: str

    @field_validator("cloud_user_id")
    @classmethod
    def validate_cloud_user_id(cls, v):
        if v is not None and v <= 0:
            raise ValueError("cloud_user_id must be a positive integer")
        return v

class UserUpdate(BaseModel):
    classifier_mode: Optional[Literal["local", "cloud"]] = None
    lease_expires_at: Optional[str] = None

class ProjectCreate(BaseModel):
    user_id: int
    title: str
    quote: Optional[str] = None

    @field_validator("title")
    @classmethod
    def validate_title(cls, v):
        v = v.strip()
        if not (1 <= len(v) <= 120):
            raise ValueError("Title must be 1-120 characters after trimming")
        return v

    @field_validator("quote")
    @classmethod
    def validate_quote(cls, v):
        if v is not None:
            v = v.strip()
            if len(v) > 120:
                raise ValueError("Quote must be maximum 120 characters after trimming")
            if not v:
                return None
        return v

class ProjectUpdate(BaseModel):
    title: Optional[str] = None
    quote: Optional[str] = None
    last_opened_at: Optional[str] = None

    @field_validator("title")
    @classmethod
    def validate_title(cls, v):
        if v is not None:
            v = v.strip()
            if not (1 <= len(v) <= 120):
                raise ValueError("Title must be 1-120 characters after trimming")
        return v

    @field_validator("quote")
    @classmethod
    def validate_quote(cls, v):
        if v is not None:
            v = v.strip()
            if len(v) > 120:
                raise ValueError("Quote must be maximum 120 characters after trimming")
            if not v:
                return None
        return v

class NodeCreate(BaseModel):
    project_id: int
    parent_id: Optional[int] = None
    kind: Literal["folder", "txt", "md", "link", "pdf", "png"]
    name: str
    content: Optional[str] = None
    url: Optional[str] = None
    position: Optional[int] = None

    @field_validator("name")
    @classmethod
    def validate_name(cls, v):
        v = v.strip()
        if not (1 <= len(v) <= 120):
            raise ValueError("Name must be 1-120 characters after trimming")
        if "/" in v:
            raise ValueError("Name cannot contain '/'")
        return v

class NodeUpdate(BaseModel):
    name: Optional[str] = None
    parent_id: Optional[int] = None
    position: Optional[int] = None

    @field_validator("name")
    @classmethod
    def validate_name(cls, v):
        if v is not None:
            v = v.strip()
            if not (1 <= len(v) <= 120):
                raise ValueError("Name must be 1-120 characters after trimming")
            if "/" in v:
                raise ValueError("Name cannot contain '/'")
        return v

class NodeContentUpdate(BaseModel):
    content: Optional[str] = None
    url: Optional[str] = None
    base_revision: Optional[int] = None
    base_updated_at: Optional[str] = None

class SnapshotCreate(BaseModel):
    content: Optional[str] = None
    label: Optional[str] = None
    origin: Literal["manual", "auto_before_ai", "auto_before_restore"] = "manual"

class SnapshotUpdate(BaseModel):
    label: str

def get_iso_now():
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")

def check_duplicate_name(cursor, project_id, parent_id, name, exclude_node_id=None):
    name_lower = name.strip().lower()
    
    if parent_id is None:
        if exclude_node_id:
            cursor.execute(
                "SELECT node_id FROM node WHERE project_id = ? AND parent_id IS NULL AND LOWER(TRIM(name)) = ? AND node_id != ?",
                (project_id, name_lower, exclude_node_id)
            )
        else:
            cursor.execute(
                "SELECT node_id FROM node WHERE project_id = ? AND parent_id IS NULL AND LOWER(TRIM(name)) = ?",
                (project_id, name_lower)
            )
    else:
        if exclude_node_id:
            cursor.execute(
                "SELECT node_id FROM node WHERE project_id = ? AND parent_id = ? AND LOWER(TRIM(name)) = ? AND node_id != ?",
                (project_id, parent_id, name_lower, exclude_node_id)
            )
        else:
            cursor.execute(
                "SELECT node_id FROM node WHERE project_id = ? AND parent_id = ? AND LOWER(TRIM(name)) = ?",
                (project_id, parent_id, name_lower)
            )
    
    return cursor.fetchone() is not None

def enforce_snapshot_limit(cursor, node_id):
    cursor.execute("SELECT COUNT(*) as cnt FROM snapshot WHERE node_id = ?", (node_id,))
    count = cursor.fetchone()["cnt"]
    if count >= 100:
        # Check if there are any automatic snapshots
        cursor.execute(
            "SELECT COUNT(*) as cnt FROM snapshot WHERE node_id = ? AND origin LIKE 'auto_%'",
            (node_id,)
        )
        auto_count = cursor.fetchone()["cnt"]
        
        if auto_count == 0:
            # No automatic snapshots to delete, raise error
            raise HTTPException(
                status_code=409,
                detail={"detail": "Snapshot limit reached (100 manual snapshots)", "code": "snapshot_limit"}
            )
        
        # Delete oldest automatic snapshots
        cursor.execute(
            "DELETE FROM snapshot WHERE snapshot_id IN ("
            "SELECT snapshot_id FROM snapshot WHERE node_id = ? AND origin LIKE 'auto_%' ORDER BY created_at ASC, snapshot_id ASC LIMIT ?"
            ")",
            (node_id, count - 99)
        )

def collect_node_files(cursor, node_id):
    """Paths of every stored file in a node's subtree."""
    cursor.execute("""
        WITH RECURSIVE node_tree AS (
            SELECT node_id, file_path FROM node WHERE node_id = ?
            UNION
            SELECT n.node_id, n.file_path FROM node n
            INNER JOIN node_tree nt ON n.parent_id = nt.node_id
        )
        SELECT file_path FROM node_tree WHERE file_path IS NOT NULL
    """, (node_id,))
    return [row["file_path"] for row in cursor.fetchall()]

def remove_files(paths):
    """Called after the commit, so a failed delete never loses a file still in use."""
    for path in paths:
        try:
            os.remove(path)
        except FileNotFoundError:
            pass
        except OSError:
            logger.warning("Could not remove file %s", path)

def is_self_or_descendant(cursor, candidate_id, node_id):
    """True if candidate_id is node_id itself or sits somewhere below it."""
    seen = set()
    current = candidate_id
    while current is not None and current not in seen:
        if current == node_id:
            return True
        seen.add(current)
        cursor.execute("SELECT parent_id FROM node WHERE node_id = ?", (current,))
        row = cursor.fetchone()
        current = row["parent_id"] if row else None
    return False

def check_parent(cursor, project_id, parent_id):
    if parent_id is None:
        return
    cursor.execute("SELECT kind, project_id FROM node WHERE node_id = ?", (parent_id,))
    parent = cursor.fetchone()
    if not parent or parent["kind"] != "folder" or parent["project_id"] != project_id:
        raise HTTPException(status_code=400, detail={"detail": "Parent must be a folder in the same project", "code": "parent_not_folder"})

def place_node(cursor, project_id, parent_id, node_id, index=None):
    """Put node_id at index among its siblings (None = last) and renumber them."""
    cursor.execute(
        "SELECT node_id, position FROM node WHERE project_id = ? AND parent_id IS ? AND node_id != ? ORDER BY position, node_id",
        (project_id, parent_id, node_id)
    )
    order = [row["node_id"] for row in cursor.fetchall()]
    index = len(order) if index is None else max(0, min(index, len(order)))
    order.insert(index, node_id)
    for position, nid in enumerate(order):
        cursor.execute("UPDATE node SET position = ? WHERE node_id = ? AND position IS NOT ?", (position, nid, position))

def touch_project(cursor, project_id):
    cursor.execute("UPDATE project SET updated_at = strftime('%Y-%m-%dT%H:%M:%SZ', 'now') WHERE project_id = ?", (project_id,))

NODE_META_SQL = """SELECT node_id, project_id, parent_id, kind, name, position,
                  file_path IS NOT NULL as has_file, revision, created_at, updated_at
           FROM node"""

def node_meta(row):
    data = dict(row)
    data["has_file"] = bool(data["has_file"])
    return data

@app.get("/health")
def health_check():
    try:
        conn = get_db_connection()
        cursor = conn.cursor()
        cursor.execute("PRAGMA foreign_keys;")
        fk_status = cursor.fetchone()[0]
        cursor.execute("SELECT version FROM schema_version ORDER BY version DESC LIMIT 1")
        row = cursor.fetchone()
        schema_version = row["version"] if row else 0
        conn.close()
        return {
            "status": "ok",
            "version": update.VERSION,
            "can_update": update.can_update(),
            "schema_version": schema_version,
            "data_dir": str(ECHO_DIR)
        } if fk_status == 1 else {"status": "error", "detail": "foreign keys disabled", "code": "validation_error"}
    except Exception as e:
        raise HTTPException(status_code=500, detail={"detail": str(e), "code": "validation_error"})

@app.post("/users")
def create_user(user: UserCreate):
    if user.cloud_user_id is not None and user.cloud_user_id <= 0:
        raise HTTPException(
            status_code=422,
            detail={"detail": "cloud_user_id must be a positive integer", "code": "invalid_cloud_user_id"}
        )
    
    conn = get_db_connection()
    cursor = conn.cursor()
    try:
        if user.cloud_user_id:
            cursor.execute("SELECT * FROM app_user WHERE cloud_user_id = ?", (user.cloud_user_id,))
            existing = cursor.fetchone()
            if existing:
                return dict(existing)
        
        cursor.execute(
            "INSERT INTO app_user (cloud_user_id, username, display_name) VALUES (?, ?, ?)",
            (user.cloud_user_id, user.username, user.display_name)
        )
        conn.commit()
        cursor.execute("SELECT * FROM app_user WHERE user_id = ?", (cursor.lastrowid,))
        return dict(cursor.fetchone())
    except sqlite3.IntegrityError:
        raise HTTPException(status_code=409, detail={"detail": "Username already exists", "code": "duplicate_name"})
    finally:
        conn.close()

@app.get("/users/{user_id}")
def get_user(user_id: int):
    conn = get_db_connection()
    cursor = conn.cursor()
    cursor.execute("SELECT * FROM app_user WHERE user_id = ?", (user_id,))
    row = cursor.fetchone()
    conn.close()
    if not row:
        raise HTTPException(status_code=404, detail={"detail": "User not found", "code": "not_found"})
    return dict(row)

@app.get("/users")
def get_user_by_cloud_id(cloud_user_id: int):
    conn = get_db_connection()
    cursor = conn.cursor()
    cursor.execute("SELECT * FROM app_user WHERE cloud_user_id = ?", (cloud_user_id,))
    row = cursor.fetchone()
    conn.close()
    if not row:
        raise HTTPException(status_code=404, detail={"detail": "User not found", "code": "not_found"})
    return dict(row)

@app.put("/users/{user_id}")
def update_user(user_id: int, user_update: UserUpdate):
    conn = get_db_connection()
    cursor = conn.cursor()
    updates, params = [], []
    if user_update.classifier_mode is not None:
        updates.append("classifier_mode = ?"); params.append(user_update.classifier_mode)
    if user_update.lease_expires_at is not None:
        updates.append("lease_expires_at = ?"); params.append(user_update.lease_expires_at)
    
    if not updates:
        raise HTTPException(status_code=400, detail={"detail": "No fields to update", "code": "validation_error"})
    
    params.append(user_id)
    cursor.execute(f"UPDATE app_user SET {', '.join(updates)} WHERE user_id = ?", tuple(params))
    conn.commit()
    
    cursor.execute("SELECT * FROM app_user WHERE user_id = ?", (user_id,))
    row = cursor.fetchone()
    conn.close()
    if not row:
        raise HTTPException(status_code=404, detail={"detail": "User not found", "code": "not_found"})
    return dict(row)

@app.post("/projects")
def create_project(project: ProjectCreate):
    conn = get_db_connection()
    cursor = conn.cursor()
    try:
        cursor.execute(
            "INSERT INTO project (user_id, title, quote) VALUES (?, ?, ?)",
            (project.user_id, project.title, project.quote)
        )
        conn.commit()
        cursor.execute("SELECT * FROM project WHERE project_id = ?", (cursor.lastrowid,))
        return dict(cursor.fetchone())
    except sqlite3.IntegrityError as e:
        raise HTTPException(status_code=400, detail={"detail": str(e), "code": "validation_error"})
    finally:
        conn.close()

@app.get("/projects")
def get_projects(user_id: int):
    conn = get_db_connection()
    cursor = conn.cursor()
    cursor.execute("""
        SELECT 
            p.project_id, p.title, p.quote, p.created_at, p.updated_at, p.last_opened_at,
            (SELECT COUNT(*) FROM node WHERE project_id = p.project_id AND kind != 'folder') as file_count,
            (SELECT COUNT(*) FROM snapshot s JOIN node n ON s.node_id = n.node_id WHERE n.project_id = p.project_id) as snapshot_count
        FROM project p WHERE p.user_id = ? ORDER BY p.updated_at DESC
    """, (user_id,))
    rows = cursor.fetchall()
    conn.close()
    return {"projects": [dict(row) for row in rows]}

@app.get("/projects/{project_id}")
def get_project(project_id: int):
    conn = get_db_connection()
    cursor = conn.cursor()
    cursor.execute("SELECT * FROM project WHERE project_id = ?", (project_id,))
    row = cursor.fetchone()
    conn.close()
    if not row:
        raise HTTPException(status_code=404, detail={"detail": "Project not found", "code": "not_found"})
    return dict(row)

@app.put("/projects/{project_id}")
def update_project(project_id: int, project_update: ProjectUpdate):
    conn = get_db_connection()
    cursor = conn.cursor()
    updates, params = [], []
    
    sent = project_update.model_fields_set  # tells "sent as null" from "not sent"
    if project_update.title is not None:
        updates.append("title = ?"); params.append(project_update.title)
        updates.append("updated_at = strftime('%Y-%m-%dT%H:%M:%SZ', 'now')")
    if "quote" in sent:
        updates.append("quote = ?"); params.append(project_update.quote)
    if project_update.last_opened_at is not None:
        updates.append("last_opened_at = ?"); params.append(project_update.last_opened_at)
    
    if not updates:
        raise HTTPException(status_code=400, detail={"detail": "No fields to update", "code": "validation_error"})
    
    params.append(project_id)
    try:
        cursor.execute(f"UPDATE project SET {', '.join(updates)} WHERE project_id = ?", tuple(params))
        conn.commit()
        if cursor.rowcount == 0:
            raise HTTPException(status_code=404, detail={"detail": "Project not found", "code": "not_found"})
        cursor.execute("SELECT * FROM project WHERE project_id = ?", (project_id,))
        return dict(cursor.fetchone())
    finally:
        conn.close()

@app.delete("/projects/{project_id}")
def delete_project(project_id: int):
    conn = get_db_connection()
    cursor = conn.cursor()
    try:
        cursor.execute("SELECT file_path FROM node WHERE project_id = ? AND file_path IS NOT NULL", (project_id,))
        paths = [row["file_path"] for row in cursor.fetchall()]

        cursor.execute("DELETE FROM project WHERE project_id = ?", (project_id,))
        conn.commit()
        if cursor.rowcount == 0:
            raise HTTPException(status_code=404, detail={"detail": "Project not found", "code": "not_found"})
        remove_files(paths)
        return {"message": "Project and all associated nodes and files deleted"}
    finally:
        conn.close()

@app.post("/nodes")
def create_node(node: NodeCreate, x_echo_user: Optional[str] = Header(None)):
    if belongs_to_someone_else("projects", node.project_id, x_echo_user):
        raise HTTPException(status_code=404, detail={"detail": "Project not found", "code": "not_found"})
    conn = get_db_connection()
    cursor = conn.cursor()
    try:
        cursor.execute("BEGIN IMMEDIATE")
        check_parent(cursor, node.project_id, node.parent_id)
        if node.content is not None and len(node.content.encode("utf-8")) > MAX_TEXT_BYTES:
            raise HTTPException(status_code=413, detail={"detail": "Content exceeds 5MB limit", "code": "payload_too_large"})

        if check_duplicate_name(cursor, node.project_id, node.parent_id, node.name):
            raise HTTPException(status_code=409, detail={"detail": "Name already exists in this folder", "code": "duplicate_name"})

        cursor.execute(
            """INSERT INTO node (project_id, parent_id, kind, name, content, url)
               VALUES (?, ?, ?, ?, ?, ?)""",
            (node.project_id, node.parent_id, node.kind, node.name, node.content, node.url)
        )
        node_id = cursor.lastrowid
        place_node(cursor, node.project_id, node.parent_id, node_id, node.position)
        conn.commit()
        cursor.execute("SELECT * FROM node WHERE node_id = ?", (node_id,))
        created = dict(cursor.fetchone())
        created["has_file"] = created["file_path"] is not None
        return created
    except sqlite3.IntegrityError as e:
        raise HTTPException(status_code=400, detail={"detail": str(e), "code": "validation_error"})
    finally:
        conn.close()

@app.get("/nodes")
def get_nodes(project_id: int):
    conn = get_db_connection()
    cursor = conn.cursor()
    cursor.execute(NODE_META_SQL + " WHERE project_id = ? ORDER BY parent_id, position, node_id", (project_id,))
    rows = cursor.fetchall()
    conn.close()
    return {"nodes": [node_meta(row) for row in rows]}

@app.get("/nodes/{node_id}")
def get_node(node_id: int):
    conn = get_db_connection()
    cursor = conn.cursor()
    cursor.execute(NODE_META_SQL + " WHERE node_id = ?", (node_id,))
    row = cursor.fetchone()
    conn.close()
    if not row:
        raise HTTPException(status_code=404, detail={"detail": "Node not found", "code": "not_found"})
    return node_meta(row)

@app.put("/nodes/{node_id}")
def update_node(node_id: int, node_update: NodeUpdate):
    conn = get_db_connection()
    cursor = conn.cursor()
    try:
        cursor.execute("BEGIN IMMEDIATE")
        cursor.execute("SELECT project_id, parent_id, name FROM node WHERE node_id = ?", (node_id,))
        current = cursor.fetchone()
        if not current:
            raise HTTPException(status_code=404, detail={"detail": "Node not found", "code": "not_found"})

        project_id = current["project_id"]
        # "parent_id": null means "move to the root"; leaving it out means "don't move".
        moving = "parent_id" in node_update.model_fields_set and node_update.parent_id != current["parent_id"]
        target_parent = node_update.parent_id if moving else current["parent_id"]
        target_name = node_update.name if node_update.name is not None else current["name"]

        if node_update.name is None and node_update.position is None and "parent_id" not in node_update.model_fields_set:
            raise HTTPException(status_code=400, detail={"detail": "No fields to update", "code": "validation_error"})

        if moving:
            check_parent(cursor, project_id, target_parent)
            if is_self_or_descendant(cursor, target_parent, node_id):
                raise HTTPException(status_code=400, detail={"detail": "Cannot move folder into itself or its descendant", "code": "invalid_move"})

        if moving or target_name != current["name"]:
            if check_duplicate_name(cursor, project_id, target_parent, target_name, exclude_node_id=node_id):
                raise HTTPException(status_code=409, detail={"detail": "Name already exists in this folder", "code": "duplicate_name"})
            cursor.execute("UPDATE node SET name = ?, parent_id = ? WHERE node_id = ?", (target_name, target_parent, node_id))

        if moving or node_update.position is not None:
            place_node(cursor, project_id, target_parent, node_id, node_update.position)
            touch_project(cursor, project_id)

        conn.commit()
        cursor.execute(NODE_META_SQL + " WHERE node_id = ?", (node_id,))
        return node_meta(cursor.fetchone())
    except sqlite3.IntegrityError as e:
        raise HTTPException(status_code=400, detail={"detail": str(e), "code": "validation_error"})
    finally:
        conn.close()

@app.delete("/nodes/{node_id}")
def delete_node(node_id: int):
    conn = get_db_connection()
    cursor = conn.cursor()
    try:
        cursor.execute("SELECT project_id FROM node WHERE node_id = ?", (node_id,))
        row = cursor.fetchone()
        if not row:
            raise HTTPException(status_code=404, detail={"detail": "Node not found", "code": "not_found"})
        paths = collect_node_files(cursor, node_id)
        cursor.execute("DELETE FROM node WHERE node_id = ?", (node_id,))
        touch_project(cursor, row["project_id"])
        conn.commit()
        remove_files(paths)
        return {"message": "Node and its children/snapshots/files deleted"}
    finally:
        conn.close()

@app.get("/nodes/{node_id}/content")
def get_node_content(node_id: int):
    conn = get_db_connection()
    cursor = conn.cursor()
    cursor.execute("SELECT node_id, kind, content, url, file_path, revision, updated_at FROM node WHERE node_id = ?", (node_id,))
    row = cursor.fetchone()
    conn.close()
    if not row:
        raise HTTPException(status_code=404, detail={"detail": "Node not found", "code": "not_found"})
    return dict(row)

@app.put("/nodes/{node_id}/content")
def update_node_content(node_id: int, update: NodeContentUpdate):
    if update.content is None and update.url is None:
        raise HTTPException(status_code=400, detail={"detail": "No content or url provided", "code": "validation_error"})
    if update.content is not None and len(update.content.encode("utf-8")) > MAX_TEXT_BYTES:
        raise HTTPException(status_code=413, detail={"detail": "Content exceeds 5MB limit", "code": "payload_too_large"})

    conn = get_db_connection()
    cursor = conn.cursor()
    try:
        updates, params = ["revision = revision + 1"], []
        if update.content is not None:
            updates.append("content = ?"); params.append(update.content)
        if update.url is not None:
            updates.append("url = ?"); params.append(update.url)

        # The check and the write are one statement, so two tabs can't both win.
        where = "node_id = ?"
        params.append(node_id)
        if update.base_revision is not None:
            where += " AND revision = ?"; params.append(update.base_revision)
        if update.base_updated_at:
            where += " AND updated_at = ?"; params.append(update.base_updated_at)

        cursor.execute(f"UPDATE node SET {', '.join(updates)} WHERE {where}", tuple(params))
        written = cursor.rowcount
        cursor.execute("SELECT revision, updated_at FROM node WHERE node_id = ?", (node_id,))
        row = cursor.fetchone()
        if not row:
            raise HTTPException(status_code=404, detail={"detail": "Node not found", "code": "not_found"})
        if written == 0:
            raise HTTPException(
                status_code=409,
                detail={
                    "detail": "Concurrent modification detected",
                    "code": "stale_write",
                    "current_revision": row["revision"],
                    "current_updated_at": row["updated_at"]
                }
            )
        conn.commit()
        return {"message": "Content saved", "revision": row["revision"], "updated_at": row["updated_at"]}
    except sqlite3.IntegrityError:
        raise HTTPException(status_code=400, detail={"detail": "This kind of node cannot hold that content", "code": "validation_error"})
    finally:
        conn.close()

@app.post("/nodes/{node_id}/upload")
def upload_file(node_id: int, file: UploadFile = File(...)):
    conn = get_db_connection()
    cursor = conn.cursor()
    new_path = None
    try:
        cursor.execute("SELECT kind, file_path FROM node WHERE node_id = ?", (node_id,))
        node = cursor.fetchone()
        if not node:
            raise HTTPException(status_code=404, detail={"detail": "Node not found", "code": "not_found"})
        signature = FILE_SIGNATURES.get(node["kind"])
        if signature is None:
            raise HTTPException(status_code=400, detail={"detail": "Only pdf and png nodes hold a file", "code": "unsupported_file_type"})

        contents = file.file.read(MAX_FILE_BYTES + 1)
        if len(contents) > MAX_FILE_BYTES:
            raise HTTPException(status_code=413, detail={"detail": "File exceeds 50MB limit", "code": "payload_too_large"})
        if not contents.startswith(signature):
            raise HTTPException(status_code=400, detail={"detail": f"The file is not a valid {node['kind']}", "code": "unsupported_file_type"})

        upload_dir = ECHO_DIR / "uploads"
        upload_dir.mkdir(parents=True, exist_ok=True)
        # The name is ours, never the client's.
        new_path = upload_dir / f"{uuid.uuid4()}.{node['kind']}"
        new_path.write_bytes(contents)

        cursor.execute("UPDATE node SET file_path = ?, revision = revision + 1 WHERE node_id = ?", (str(new_path), node_id))
        if cursor.rowcount == 0:
            raise HTTPException(status_code=404, detail={"detail": "Node not found", "code": "not_found"})
        cursor.execute("SELECT revision, updated_at FROM node WHERE node_id = ?", (node_id,))
        row = cursor.fetchone()
        conn.commit()
    except BaseException:
        if new_path is not None:
            remove_files([new_path])
        raise
    finally:
        conn.close()

    if node["file_path"]:
        remove_files([node["file_path"]])
    return {"message": "File uploaded", "file_path": str(new_path), "revision": row["revision"], "updated_at": row["updated_at"]}

@app.get("/nodes/{node_id}/file")
def get_node_file(node_id: int):
    from fastapi.responses import FileResponse
    conn = get_db_connection()
    cursor = conn.cursor()
    cursor.execute("SELECT kind, file_path FROM node WHERE node_id = ?", (node_id,))
    row = cursor.fetchone()
    conn.close()
    
    if not row or not row["file_path"] or row["kind"] not in ("pdf", "png"):
        raise HTTPException(status_code=404, detail={"detail": "Node has no associated file", "code": "not_found"})
        
    if not os.path.exists(row["file_path"]):
        raise HTTPException(status_code=404, detail={"detail": "File not found on disk", "code": "not_found"})
        
    media_type = "application/pdf" if row["kind"] == "pdf" else "image/png"
    return FileResponse(row["file_path"], media_type=media_type)

@app.post("/nodes/{node_id}/snapshots")
def create_snapshot(node_id: int, snapshot: SnapshotCreate):
    conn = get_db_connection()
    cursor = conn.cursor()
    try:
        target_content = snapshot.content
        if target_content is None:
            cursor.execute("SELECT content FROM node WHERE node_id = ?", (node_id,))
            node = cursor.fetchone()
            if not node:
                raise HTTPException(status_code=404, detail={"detail": "Node not found", "code": "not_found"})
            target_content = node["content"] or ""
            
        cursor.execute("SELECT snapshot_id, content FROM snapshot WHERE node_id = ? ORDER BY created_at DESC, snapshot_id DESC LIMIT 1", (node_id,))
        last = cursor.fetchone()
        
        if last and last["content"] == target_content:
            return {"message": "Skipped: content unchanged", "snapshot_id": last["snapshot_id"], "skipped": True}
            
        enforce_snapshot_limit(cursor, node_id)
        
        cursor.execute(
            "INSERT INTO snapshot (node_id, label, content, origin) VALUES (?, ?, ?, ?)",
            (node_id, snapshot.label, target_content, snapshot.origin)
        )
        conn.commit()
        return {"message": "Snapshot created", "snapshot_id": cursor.lastrowid, "skipped": False}
    except sqlite3.IntegrityError as e:
        raise HTTPException(status_code=400, detail={"detail": str(e), "code": "validation_error"})
    finally:
        conn.close()

@app.get("/nodes/{node_id}/snapshots")
def get_snapshots(node_id: int):
    conn = get_db_connection()
    cursor = conn.cursor()
    cursor.execute("SELECT snapshot_id, label, origin, created_at FROM snapshot WHERE node_id = ? ORDER BY created_at DESC, snapshot_id DESC", (node_id,))
    return {"snapshots": [dict(row) for row in cursor.fetchall()]}

@app.get("/nodes/{node_id}/snapshots/compare")
def compare_snapshots(node_id: int, snapshot_a: int, snapshot_b: str):
    if snapshot_b != "current" and not snapshot_b.isdecimal():
        raise HTTPException(status_code=422, detail={"detail": "snapshot_b must be a snapshot id or 'current'", "code": "invalid_body"})
    conn = get_db_connection()
    cursor = conn.cursor()
    cursor.execute("SELECT content FROM snapshot WHERE snapshot_id = ? AND node_id = ?", (snapshot_a, node_id))
    row_a = cursor.fetchone()
    
    if snapshot_b == "current":
        cursor.execute("SELECT content FROM node WHERE node_id = ?", (node_id,))
        row_b = cursor.fetchone()
    else:
        cursor.execute("SELECT content FROM snapshot WHERE snapshot_id = ? AND node_id = ?", (int(snapshot_b), node_id))
        row_b = cursor.fetchone()
    conn.close()
    
    if not row_a or not row_b:
        raise HTTPException(status_code=404, detail={"detail": "One or both versions not found", "code": "not_found"})
        
    text_a = row_a["content"] or ""
    text_b = row_b["content"] or ""
    
    unified = "".join(difflib.unified_diff(
        text_a.splitlines(keepends=True), text_b.splitlines(keepends=True),
        fromfile=f"Version A", tofile=f"Version B"
    ))
    
    # Spaces and line breaks are kept as tokens, so joining the parts gives the text back.
    words_a = re.findall(r"\s+|\S+", text_a)
    words_b = re.findall(r"\s+|\S+", text_b)
    
    matcher = difflib.SequenceMatcher(None, words_a, words_b, autojunk=False)
    parts = []
    for tag, i1, i2, j1, j2 in matcher.get_opcodes():
        if tag == "equal":
            parts.append({"type": "equal", "text": "".join(words_a[i1:i2])})
        elif tag == "delete":
            parts.append({"type": "delete", "text": "".join(words_a[i1:i2])})
        elif tag == "insert":
            parts.append({"type": "insert", "text": "".join(words_b[j1:j2])})
        elif tag == "replace":
            parts.append({"type": "delete", "text": "".join(words_a[i1:i2])})
            parts.append({"type": "insert", "text": "".join(words_b[j1:j2])})
            
    return {"unified_diff": unified, "word_level_diff": {"parts": parts}}

@app.get("/nodes/{node_id}/snapshots/{snapshot_id}")
def get_snapshot(node_id: int, snapshot_id: int):
    conn = get_db_connection()
    cursor = conn.cursor()
    cursor.execute("SELECT snapshot_id, label, origin, content, created_at FROM snapshot WHERE snapshot_id = ? AND node_id = ?", (snapshot_id, node_id))
    row = cursor.fetchone()
    conn.close()
    if not row:
        raise HTTPException(status_code=404, detail={"detail": "Snapshot not found", "code": "not_found"})
    return dict(row)

@app.post("/nodes/{node_id}/snapshots/{snapshot_id}/restore")
def restore_snapshot(node_id: int, snapshot_id: int):
    conn = get_db_connection()
    cursor = conn.cursor()
    try:
        cursor.execute("BEGIN IMMEDIATE")
        cursor.execute("SELECT content FROM snapshot WHERE snapshot_id = ? AND node_id = ?", (snapshot_id, node_id))
        row = cursor.fetchone()
        if not row:
            raise HTTPException(status_code=404, detail={"detail": "Snapshot not found", "code": "not_found"})
            
        content = row["content"]
        
        cursor.execute("SELECT content FROM node WHERE node_id = ?", (node_id,))
        current_node = cursor.fetchone()
        current_content = current_node["content"] if current_node else ""
        
        cursor.execute("SELECT content FROM snapshot WHERE node_id = ? ORDER BY created_at DESC, snapshot_id DESC LIMIT 1", (node_id,))
        latest_snapshot = cursor.fetchone()
        
        if not latest_snapshot or latest_snapshot["content"] != current_content:
            enforce_snapshot_limit(cursor, node_id)
            cursor.execute(
                "INSERT INTO snapshot (node_id, label, content, origin) VALUES (?, ?, ?, ?)",
                (node_id, "Before Restore", current_content, "auto_before_restore")
            )
            
        cursor.execute("UPDATE node SET content = ?, revision = revision + 1 WHERE node_id = ?", (content, node_id))
        conn.commit()

        cursor.execute("SELECT revision, updated_at FROM node WHERE node_id = ?", (node_id,))
        row = cursor.fetchone()
        return {"message": "Node restored to snapshot", "content": content, "revision": row["revision"], "updated_at": row["updated_at"]}
    finally:
        conn.close()

@app.put("/nodes/{node_id}/snapshots/{snapshot_id}")
def rename_snapshot(node_id: int, snapshot_id: int, update: SnapshotUpdate):
    conn = get_db_connection()
    cursor = conn.cursor()
    try:
        cursor.execute("UPDATE snapshot SET label = ? WHERE snapshot_id = ? AND node_id = ?", (update.label, snapshot_id, node_id))
        conn.commit()
        if cursor.rowcount == 0:
            raise HTTPException(status_code=404, detail={"detail": "Snapshot not found", "code": "not_found"})
        return {"message": "Snapshot label updated"}
    finally:
        conn.close()

@app.delete("/nodes/{node_id}/snapshots/{snapshot_id}")
def delete_snapshot(node_id: int, snapshot_id: int):
    conn = get_db_connection()
    cursor = conn.cursor()
    try:
        cursor.execute("DELETE FROM snapshot WHERE snapshot_id = ? AND node_id = ?", (snapshot_id, node_id))
        conn.commit()
        if cursor.rowcount == 0:
            raise HTTPException(status_code=404, detail={"detail": "Snapshot not found", "code": "not_found"})
        return {"message": "Snapshot deleted"}
    finally:
        conn.close()

if __name__ == "__main__":
    import echo_app
    echo_app.serve_here()
