# Echo Local Helper - API Contract

Base URL: http://127.0.0.1:8731
CORS Allowed Origins: https://echo-mu-beryl.vercel.app, http://localhost:5173
Database: SQLite (WAL mode, Foreign Keys ON) located at ~/Echo/echo_local.db
Timestamps: All timestamps are ISO 8601 in UTC with Z (e.g., 2026-12-20T17:00:00Z).

## Accounts
Several accounts can use one computer. Every request sends the header X-Echo-User: <user_id>. Opening, changing or deleting a project, node, book or user that belongs to another account answers 404 not_found. Lists and searches only ever return the given user's data.
This separates accounts inside Echo. It is not a password: anyone using the same Windows user can read the Echo folder.

## Standard Error Response Format
All error responses return a JSON object with "detail" and "code":
{
  "detail": "Human-readable error message",
  "code": "machine_readable_error_code"
}

Standard Codes:
- 400 Bad Request: validation_error, invalid_move, parent_not_folder, unsupported_file_type, nothing_selected, invalid_export, export_too_new.
- 404 Not Found: not_found.
- 409 Conflict: duplicate_name, stale_write, snapshot_limit, duplicate_book, model_missing.
- 413 Payload Too Large: payload_too_large.
- 422 Unprocessable Entity: invalid_body, invalid_cloud_user_id.
- 500 Internal Server Error: internal_error.

---

## 1. Health & System
GET /health
- Response (200): {"status": "ok", "version": "1.3.0", "can_update": true, "schema_version": 9, "data_dir": "/home/user/Echo"}

---

## 2. Local Users
(Note: cloud_user_id is INTEGER to match the cloud database's int8/bigint type).

POST /users
- Request: {"cloud_user_id": "integer (optional, must be positive)", "username": "string", "display_name": "string"}
- Response (200): {"user_id": 1, "cloud_user_id": 123, "username": "string", "display_name": "string", "classifier_mode": "local", "lease_expires_at": "string|null", "created_at": "ISO8601Z"}
- Response (422): {"detail": "cloud_user_id must be a positive integer", "code": "invalid_cloud_user_id"}
- Behavior: Idempotent on cloud_user_id. If a user with this cloud_user_id exists, returns the existing user.

GET /users/{user_id}
- Response (200): User object as above.
- Response (404): {"detail": "User not found", "code": "not_found"}

GET /users
- Request: Query ?cloud_user_id=123 (integer)
- Response (200): User object as above.
- Response (404): {"detail": "User not found", "code": "not_found"}

PUT /users/{user_id}
- Request: {"classifier_mode": "local|cloud (optional)", "lease_expires_at": "ISO8601Z (optional)"}
- Response (200): Updated user object.

---

## 3. Projects
POST /projects
- Request: {"user_id": 1, "title": "string (1-120 chars, trimmed)", "quote": "string|null (max 120 chars, trimmed, empty becomes null)"}
- Response (200): {"project_id": 1, "title": "string", "quote": "string|null", "created_at": "ISO8601Z", "updated_at": "ISO8601Z", "last_opened_at": "ISO8601Z|null"}
- Response (422): {"detail": "Title must be 1-120 characters after trimming", "code": "invalid_body"}

GET /projects
- Request: Query ?user_id=1
- Response (200): {"projects": [{"project_id": 1, "title": "string", "quote": "string|null", "created_at": "ISO8601Z", "updated_at": "ISO8601Z", "last_opened_at": "ISO8601Z|null", "file_count": 5, "snapshot_count": 12}]}
- Ordering: Projects are returned ordered by updated_at DESC (most recently updated first).
- Note: file_count is the number of nodes that are NOT folders. snapshot_count is total snapshots across all nodes in the project.

GET /projects/{project_id}
- Response (200): Full project object (same as POST response).

PUT /projects/{project_id}
- Request: {"title": "string (optional, 1-120 chars, trimmed)", "quote": "string|null (optional, max 120 chars, trimmed, empty becomes null)", "last_opened_at": "ISO8601Z (optional)"}
- Response (200): Updated project object.
- Behavior: Sending quote as null or empty clears it; leaving it out keeps it. Changing only quote or last_opened_at does not update updated_at. Only title changes or node mutations update updated_at.

DELETE /projects/{project_id}
- Response (200): {"message": "Project and all associated nodes and files deleted"}
- Behavior: Cascades to delete all nodes, snapshots, and any uploaded files (pdf/png) from disk.

---

## 4. File Tree (Nodes)
Rules: 
- parent_id must reference a node with kind="folder" (or null for root).
- name is trimmed, must be 1-120 characters, and cannot contain /.
- Moving a folder into itself or its own descendant returns 400 invalid_move.
- position is the index among siblings; setting it shifts the other siblings. Reordering does not change the siblings' updated_at.
- parent_id must be in the same project as the node.
- Deleting a folder removes its children and their snapshots recursively.

POST /nodes
- Request: {"project_id": 1, "parent_id": "int|null", "kind": "folder|txt|md|link|pdf|png", "name": "string", "content": "string (for txt/md)", "url": "string (for link)", "position": "int (optional, last if omitted)"}
- Response (200): {"node_id": 1, "project_id": 1, "parent_id": "int|null", "kind": "string", "name": "string", "position": 0, "content": "string|null", "url": "string|null", "file_path": "string|null", "has_file": true|false, "revision": 1, "created_at": "ISO8601Z", "updated_at": "ISO8601Z"}
- Behavior: Explicitly ignores/rejects file_path from the client. For pdf/png, create the node first, then call the upload endpoint. Returns 409 duplicate_name if a node with the same trimmed, case-insensitive name exists in the same parent.

GET /nodes
- Request: Query ?project_id=1
- Response (200): {"nodes": [{"node_id": 1, "project_id": 1, "parent_id": "int|null", "kind": "string", "name": "string", "position": 0, "has_file": true|false, "revision": 1, "created_at": "ISO8601Z", "updated_at": "ISO8601Z"}]}
- Behavior: Returns metadata only (no content, url, or file bytes). Use has_file to indicate if a file is attached. For large projects, this prevents sending large text content in the list response.

GET /nodes/{node_id}
- Response (200): {"node_id": 1, "project_id": 1, "parent_id": "int|null", "kind": "string", "name": "string", "position": 0, "has_file": true|false, "revision": 1, "created_at": "ISO8601Z", "updated_at": "ISO8601Z"}
- Behavior: Returns metadata for a single node (no content, url, or file bytes).

PUT /nodes/{node_id} (Rename or Move)
- Request: {"name": "string (optional)", "parent_id": "int|null (optional)", "position": "int (optional)"}
- Response (200): Updated node metadata (same shape as GET /nodes/{node_id}).
- Behavior: "parent_id": null moves the node to the root; leaving parent_id out does not move it. Checks for duplicate names (case-insensitive, trimmed) in the target parent. Returns 409 duplicate_name if conflict exists.

DELETE /nodes/{node_id}
- Response (200): {"message": "Node and its children/snapshots/files deleted"}
- Behavior: If the node is a pdf or png with a file_path, the physical file is deleted from disk.

---

## 5. File Content & Uploads
GET /nodes/{node_id}/content
- Response (200): {"node_id": 1, "kind": "string", "content": "string|null", "url": "string|null", "file_path": "string|null", "revision": 1, "updated_at": "ISO8601Z"}
- Behavior: Returns the full content, url, and file_path for a node. This is the only endpoint that returns content/url data.

PUT /nodes/{node_id}/content
- Request: {"content": "string (optional, max 5MB)", "url": "string (optional)", "base_revision": "int (optional, recommended)", "base_updated_at": "ISO8601Z (optional, older clients)"}
- Response (200): {"message": "Content saved", "revision": 2, "updated_at": "ISO8601Z"}
- Response (409): {"detail": "Concurrent modification detected", "code": "stale_write", "current_revision": 3, "current_updated_at": "ISO8601Z"}
- Behavior: revision goes up by 1 on every content save, upload and restore. If base_revision is sent and is not the node's current revision, nothing is written and 409 stale_write is returned. Prefer it to base_updated_at, which only has one-second precision. Updates the parent project's updated_at.

POST /nodes/{node_id}/upload (For pdf/png binary)
- Request: multipart/form-data with field file (max 50MB).
- Response (200): {"message": "File uploaded", "file_path": "string", "revision": 2, "updated_at": "ISO8601Z"}
- Response (400): {"detail": "The file is not a valid pdf", "code": "unsupported_file_type"}
- Behavior: Only pdf and png nodes accept a file, and the bytes must match the node's kind. Uploading again replaces the old file. Validates magic bytes (%PDF for PDF, \x89PNG\r\n\x1a\n for PNG). Returns 400 unsupported_file_type if validation fails. Stores under a generated UUID name in ~/Echo/uploads/. Rejects any path traversal attempts. Updates node's file_path and project's updated_at. Returns 413 payload_too_large if > 50MB.

GET /nodes/{node_id}/file
- Response (200): Binary file stream with correct Content-Type (application/pdf or image/png).
- Response (404): {"detail": "Node has no associated file", "code": "not_found"}

---

## 6. Snapshots (Per Node)
Rules: Maximum 100 snapshots per node. If the limit is reached and all snapshots are manual, returns 409 snapshot_limit. Otherwise, deletes the oldest automatic snapshots first.

POST /nodes/{node_id}/snapshots
- Request: {"content": "string (optional)", "label": "string (optional)", "origin": "manual|auto_before_ai|auto_before_restore"}
- Response (200): {"message": "Snapshot created", "snapshot_id": 1, "skipped": false}
- Response (409): {"detail": "Snapshot limit reached (100 manual snapshots)", "code": "snapshot_limit"}
- Behavior: If content is omitted, snapshots the node's current saved content. If the content is identical to the most recent snapshot, returns {"message": "Skipped: content unchanged", "snapshot_id": <existing_id>, "skipped": true}.

GET /nodes/{node_id}/snapshots
- Response (200): {"snapshots": [{"snapshot_id": 1, "label": "string|null", "origin": "string", "created_at": "ISO8601Z"}]}

GET /nodes/{node_id}/snapshots/{snapshot_id}
- Response (200): {"snapshot_id": 1, "label": "string|null", "origin": "string", "content": "string", "created_at": "ISO8601Z"}

GET /nodes/{node_id}/snapshots/compare
- Note: parts keep spaces and line breaks. Joining every part except "insert" gives version A; except "delete" gives version B.
- Request: Query ?snapshot_a=1&snapshot_b=2 (or snapshot_b=current to compare with the node's live saved text).
- Response (200): 
  {
    "unified_diff": "--- Snapshot 1\n+++ Snapshot 2\n@@ -1 +1 @@\n-old\n+new",
    "word_level_diff": {
      "parts": [
        {"type": "delete", "text": "old"},
        {"type": "insert", "text": "new"}
      ]
    }
  }

POST /nodes/{node_id}/snapshots/{snapshot_id}/restore
- Response (200): {"message": "Node restored to snapshot", "content": "string", "revision": 2, "updated_at": "ISO8601Z"}
- Behavior: First, creates an auto_before_restore snapshot of the current text (skipped if identical to latest). Then updates the node's content, which automatically triggers the project's updated_at to change.

PUT /nodes/{node_id}/snapshots/{snapshot_id}
- Request: {"label": "string"}
- Response (200): {"message": "Snapshot label updated"}

DELETE /nodes/{node_id}/snapshots/{snapshot_id}
- Response (200): {"message": "Snapshot deleted"}

---

## 7. Library
Book object: {"book_id": 1, "title": "string", "author": "string|null", "kind": "txt|md|docx|pdf|epub", "size_bytes": 1, "n_words": 1, "status": "string", "error_code": "string|null", "passage_count": 10, "passages_done": 4, "added_at": "ISO8601Z"}

status:
- queued, extracting: the text is being read.
- waiting_model: readable, but not searchable until the search model is installed. Continues by itself after the download.
- embedding: progress is passages_done / passage_count.
- ready: searchable.
- failed: error_code is no_text (scanned PDF or empty file), file_locked (password), unsupported_file_type, payload_too_large or internal_error.

Books are prepared one at a time in the background. Unfinished work continues when the helper starts again.

GET /library?user_id=1
- Response (200): {"books": [Book, ...]}, newest first.

POST /library
- Request: multipart/form-data with user_id, file (max 200MB), title (optional), author (optional). The title defaults to the EPUB title or the file name.
- Response (200): Book. Poll GET /library until its status is ready, waiting_model or failed.
- Response (409): {"code": "duplicate_book", "book_id": 1}

GET /library/{book_id}
PUT /library/{book_id}
- Request: {"title": "string (optional)", "author": "string|null (optional)"}
DELETE /library/{book_id}
- Removes the book, its passages, its vectors and its file.
POST /library/{book_id}/retry
- Tries a failed book again.

GET /library/{book_id}/passages?offset=0&limit=50
- Response (200): {"total": 10, "passages": [{"passage_id": 1, "chapter": "string|null", "position": 0, "text": "string"}]} (limit up to 200)

GET /library/{book_id}/file
- Response (200): the original file.

POST /library/search
- Request: {"user_id": 1, "text": "string (1-5000)", "limit": 8, "book_ids": [1, 2] (optional), "sources": ["books", "writing"] (default: books only), "exclude_node_id": 5 (optional)}
- Response (200): {"results": [{"source": "book", "passage_id": 1, "book_id": 1, "title": "string", "author": "string|null", "chapter": "string|null", "position": 0, "text": "string", "similarity": 0.86}], "by_meaning": true, "writing_pending": 0}
- "writing" adds the user's own projects: {"source": "writing", "node_id": 5, "name": "string", "project_id": 1, "project_title": "string", "index": 3, "text": "string", "similarity": 0.8}. They are read from the files as saved now. writing_pending counts paragraphs still being prepared for search by meaning; they are already found by their words.
- exclude_node_id leaves out the file being written, so it is not offered its own text.
- Combines two searches: by meaning (the search model), and by words, where only passages containing every word of the text count. Until the model is installed only the word search runs and any shared word counts, by_meaning is false and similarity is null.
- Note: the order is what matters. This model gives even unrelated texts a fairly high similarity. Use it for ordering, and don't show it as a percentage.

## 8. Search model
GET /models/embedding
- Response (200): {"id": "bge-m3-int8", "state": "missing|downloading|ready|failed", "downloaded_bytes": 0, "total_bytes": 586000000, "error": "string|null", "dim": 1024}
POST /models/embedding/download
- Starts or continues the download and returns the same object. The file is checked against its published checksum.

## 9. Partial export and import
An export is one .echo file. Importing has two steps: look inside, then apply only what was chosen.

POST /export/library
- Request: {"user_id": 1, "book_ids": [1, 2] (optional, null means all)}
- Response (200): the .echo file. It includes the vectors, so the other computer has nothing to compute.

POST /export/project/{project_id}
- Request: {"node_ids": [1, 2] (optional, null means all), "include_snapshots": true}
- Choosing a folder includes everything inside it. The folders around a chosen file are always included.

POST /import?user_id=1
- Request: multipart/form-data with file (max 1GB). Nothing is imported yet.
- Response (200), library: {"import_id": "string", "kind": "library", "exported_at": "ISO8601Z", "books": [{"key": 1, "title": "string", "author": "string|null", "kind": "pdf", "size_bytes": 1, "passage_count": 10, "ready_for_search": true, "already_in_library": false}]}
- Response (200), project: {"import_id": "string", "kind": "project", "exported_at": "ISO8601Z", "project": {"title": "string", "quote": "string|null"}, "nodes": [{"key": 1, "parent": "int|null", "kind": "md", "name": "string", "snapshot_count": 0}]}

POST /import/{import_id}/apply
- Request: {"user_id": 1, "keys": [1, 2] (optional, null means all), "target_project_id": "int|null", "include_snapshots": true}
- Response (200), library: {"kind": "library", "book_ids": [5], "added": 1, "skipped": 1}. Books already in the library are skipped.
- Response (200), project: {"kind": "project", "project_id": 3, "added": 5}. Without target_project_id a new project is made. In an existing project, a name that is taken becomes "name (2)"; nothing is overwritten.

POST /export/backup
- Request: {"user_id": 1, "project_ids": [1], "book_ids": [1, 2]}
- Response (200): one file holding a separate export for each project and one for the books, without their vectors. It is NOT encrypted: the browser encrypts it before it leaves the computer.

POST /import/backup?user_id=1
- Request: multipart/form-data with file (a decrypted backup)
- Response (200): {"exported_at": "ISO8601Z", "items": [the same answers as POST /import]}. Apply or cancel each import_id on its own.

DELETE /import/{import_id}
- Forgets an import that was not applied. Leftovers are cleared after a day.

## 10. Help while writing
POST /writing/suggest
- Request: {"user_id": 1, "project_id": 1, "prefix": "the letters typed so far", "before": "up to four words before, in the same sentence", "after": "what already follows the caret (optional)"}
- Response (200): {"items": [{"text": "string", "source": "picked|language|project|library|history|echo|spelling", "from": "string (history and echo only)"}], "words": ["string"]}, at most 8 items. The text starts with the word being typed.
- Order: what the writer picks again and again (picked), the language, their other words (project, library), then up to 3 ways to finish the sentence: from their own writing in every project (history, up to 14 words), or a few words from a book (echo, up to 6).
- With an empty prefix they are guesses for what comes next, and only when one is likely. Matching ignores hamza, taa marbuta and vowel marks.
- "words" and the request's "previous" remain for versions of the site before helper 1.1.

POST /writing/chosen
- Request: {"user_id": 1, "before": "the word before", "text": "what was picked"}. Response (200): {"kept": true}. Longer than three words is not kept.
GET /writing/learned?user_id=1, DELETE /writing/learned?user_id=1
- Response (200): {"picked": 12}. DELETE forgets them all.

POST /writing/spelling
- Request: {"user_id": 1, "project_id": 1, "words": ["each different word once"]}. Response (200): {"wrong": ["those that look misspelled"]}. A name used five times or more is taken as right.
POST /writing/corrections
- Request: {"word": "المدينه", "before": "the words before (optional)"}. Response (200): {"items": ["المدينة"]}, up to 4, best first.
POST /writing/dictionary {"user_id": 1, "word": "string"}, GET /writing/dictionary?user_id=1, DELETE /writing/dictionary?user_id=1&word=string
- The writer's own words, never questioned again.

GET /update
- Response (200): {"state": "idle|downloading|installing|current|failed", "done": 0, "total": 0, "version": "1.1.0"}
POST /update
- Installed Windows program only (health says can_update); otherwise 409 cannot_update. Downloads the published installer, checks its sha256, and runs it quietly. The helper stops for a few seconds and comes back by itself.

POST /writing/echoes
- Request: {"user_id": 1, "node_id": 1, "paragraphs": ["string"]} (the open file's current paragraphs)
- Response (200): {"echoes": [{"paragraph": 2, "node_id": 5, "name": "string", "project_title": "string", "index": 0, "text": "string", "similarity": 0.93}], "pending": 0}
- paragraph is the position in the request. Only paragraphs with at least 40 letters are compared. While pending is above 0, call again to finish computing.
- Response (409): code model_missing.

---

## 11. Classifier and project analysis
The classifier is the project's own: AraBERT fine-tuned for text type and genre. Its files go in Echo/models/echo-arabert.

The files come from https://huggingface.co/limit7/echo-arabert, fixed to one commit and checked by size and sha256.

GET /models/classifier
- Response (200): {"id": "echo-arabert", "state": "missing|downloading|ready|failed", "downloaded_bytes": 0, "total_bytes": 276644343, "error": null}

POST /models/classifier/download
- Starts the download, or continues one that stopped. Same answer as above.

POST /writing/labels
- Request: {"user_id": 1, "node_id": 5, "paragraphs": ["string"]}
- Response (200): {"labels": [{"paragraph": 0, "type": "شعر", "confidence": 0.93, "certainty": "confident|likely|uncertain", "show": true}], "pending": 0}
- Response (409): code classifier_missing.
- Works like /writing/echoes: a few new paragraphs per call; repeat while pending is above 0. Short neighbours (verses, dialogue) are judged together. show is true only from 0.7 up, and only for the types it is reliable at.

GET /projects/{project_id}/analysis
- Response (200): {"files": 3, "passages": 50, "read": 40, "enough": true, "classifier": true, "types": [{"name", "score", "certainty"}] or null, "genres": [same] or null, "style": {"words", "words_per_sentence", "variety", "dialogue", "questions"}, "topics": ["string"], "close_books": {"books": [{"title", "paragraphs"}], "compared": 40}}
- types and genres need at least 3 passages. Long projects are read as 40 passages spread evenly (read).

---

## 12. Saved AI results
Each request's results are kept with the file (the last 1000 requests; 60 before helper 1.4), so an earlier one can be used again.

POST /nodes/{node_id}/suggestions
- Request: {"kind": "alternative_phrasing|continue|inspire|web_snippet|recommendation", "about": "string", "items": [{"body": "string", "source_title", "source_author", "source_url"}]}
- web_snippet and recommendation need a source_title.
- Response (200): {"batch": "string", "suggestion_ids": [1, 2]}

GET /nodes/{node_id}/suggestions
- Response (200): {"batches": [{"batch", "kind", "about", "created_at", "items": [{"suggestion_id", "body", "source_title", "source_author", "source_url", "outcome"}]}]}, newest first

PUT /nodes/{node_id}/suggestions/{suggestion_id}: {"outcome": "accepted|dismissed|pending"}
DELETE /nodes/{node_id}/suggestions/{batch}
