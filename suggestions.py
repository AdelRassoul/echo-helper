"""AI results kept with the file they were made for, so an earlier one can be opened and used again."""
import re
import uuid
from typing import List, Literal, Optional

from fastapi import APIRouter
from pydantic import BaseModel, Field

from database import get_db_connection
from library import fail

router = APIRouter()

KEPT_PER_FILE = 1000   # requests, not single results: each one cost the writer some of their quota
GENERATED = {"alternative_phrasing", "continue", "inspire"}
Kind = Literal["alternative_phrasing", "continue", "inspire", "web_snippet", "recommendation"]


class Item(BaseModel):
    body: str = Field(min_length=1, max_length=8000)
    source_title: Optional[str] = Field(None, max_length=300)
    source_author: Optional[str] = Field(None, max_length=200)
    source_url: Optional[str] = Field(None, max_length=1000)


class Batch(BaseModel):
    kind: Kind
    about: str = Field("", max_length=300)
    items: List[Item] = Field(min_length=1, max_length=10)


class Outcome(BaseModel):
    outcome: Literal["accepted", "dismissed", "pending"]


def _node(conn, node_id):
    if not conn.execute("SELECT 1 FROM node WHERE node_id = ? AND kind IN ('txt', 'md')", (node_id,)).fetchone():
        fail(404, "not_found", "Node not found")


@router.post("/nodes/{node_id}/suggestions")
def keep(node_id: int, body: Batch):
    generated = body.kind in GENERATED
    for item in body.items:
        if not generated and not item.source_title:
            fail(400, "validation_error", "A result that was not written by a model needs its source")
        if item.source_url and not re.match(r"https?://", item.source_url):
            fail(400, "validation_error", "Invalid address")
    conn = get_db_connection()
    try:
        _node(conn, node_id)
        batch = uuid.uuid4().hex
        ids = [conn.execute(
            "INSERT INTO suggestion (node_id, kind, body, is_generated, source_title, source_author, source_url, batch, about) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (node_id, body.kind, i.body, int(generated), i.source_title, i.source_author, i.source_url, batch, body.about)).lastrowid for i in body.items]
        conn.execute("""DELETE FROM suggestion WHERE node_id = ? AND batch NOT IN
                        (SELECT batch FROM suggestion WHERE node_id = ? AND batch IS NOT NULL GROUP BY batch ORDER BY MAX(suggestion_id) DESC LIMIT ?)""", (node_id, node_id, KEPT_PER_FILE))
        conn.commit()
        return {"batch": batch, "suggestion_ids": ids}
    finally:
        conn.close()


@router.get("/nodes/{node_id}/suggestions")
def list_kept(node_id: int):
    conn = get_db_connection()
    try:
        _node(conn, node_id)
        batches = {}
        for r in conn.execute("SELECT * FROM suggestion WHERE node_id = ? AND batch IS NOT NULL ORDER BY suggestion_id", (node_id,)):
            b = batches.setdefault(r["batch"], {"batch": r["batch"], "kind": r["kind"], "about": r["about"], "created_at": r["created_at"], "items": []})
            b["items"].append({k: r[k] for k in ("suggestion_id", "body", "source_title", "source_author", "source_url", "outcome")})
        return {"batches": list(batches.values())[::-1]}
    finally:
        conn.close()


@router.put("/nodes/{node_id}/suggestions/{suggestion_id}")
def mark(node_id: int, suggestion_id: int, body: Outcome):
    conn = get_db_connection()
    try:
        if not conn.execute("UPDATE suggestion SET outcome = ? WHERE suggestion_id = ? AND node_id = ?", (body.outcome, suggestion_id, node_id)).rowcount:
            fail(404, "not_found", "Suggestion not found")
        conn.commit()
        return {"message": "Saved"}
    finally:
        conn.close()


@router.delete("/nodes/{node_id}/suggestions/{batch}")
def forget(node_id: int, batch: str):
    conn = get_db_connection()
    try:
        if not conn.execute("DELETE FROM suggestion WHERE node_id = ? AND batch = ?", (node_id, batch)).rowcount:
            fail(404, "not_found", "Suggestion not found")
        conn.commit()
        return {"message": "Deleted"}
    finally:
        conn.close()
