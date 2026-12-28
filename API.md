# Echo Local Helper - API Contract

Base URL: http://127.0.0.1:8731
CORS Allowed Origins: https://echo-mu-beryl.vercel.app, http://localhost:5173
Database: SQLite (WAL mode, Foreign Keys ON) located at ~/Echo/echo_local.db
Timestamps: All timestamps are ISO 8601 in UTC with Z (e.g., 2026-12-20T17:00:00Z).

## Standard Error Response Format
All error responses return a JSON object with "detail" and "code":
{
  "detail": "Human-readable error message",
  "code": "machine_readable_error_code"
}

Standard Codes:
- 400 Bad Request: validation_error, invalid_move, parent_not_folder, unsupported_file_type.
- 404 Not Found: not_found.
- 409 Conflict: duplicate_name, stale_write, snapshot_limit.
- 413 Payload Too Large: payload_too_large.
- 422 Unprocessable Entity: invalid_body, invalid_cloud_user_id.
- 500 Internal Server Error: internal_error.

---

## 1. Health & System
GET /health
- Response (200): {"status": "ok", "version": "0.1.0", "schema_version": 3, "data_dir": "/home/user/Echo"}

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
