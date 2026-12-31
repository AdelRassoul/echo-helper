import requests
import os
import uuid
import time
from pathlib import Path

BASE_URL = "http://127.0.0.1:8731"
UPLOAD_DIR = Path.home() / "Echo" / "uploads"

def print_step(step_name):
    print(f"\n{'='*60}\n🚀 {step_name}\n{'='*60}")

def main():
    session = requests.Session()
    unique_suffix = str(uuid.uuid4())[:8]
    
    print_step("0. Health & System")
    res = session.get(f"{BASE_URL}/health")
    assert res.status_code == 200
    data = res.json()
    assert data["status"] == "ok" and data["schema_version"] == 10
    print(f"✅ Health OK. Schema version: {data['schema_version']}, Dir: {data['data_dir']}")

    print_step("1. Users (Idempotency & Updates)")
    cloud_id = 999999
    user_data = {"cloud_user_id": cloud_id, "username": f"test_user_{unique_suffix}", "display_name": "Test User"}
    
    res = session.post(f"{BASE_URL}/users", json=user_data)
    assert res.status_code == 200, f"Failed to create user: {res.json()}"
    user_id = res.json()["user_id"]
    session.headers["X-Echo-User"] = str(user_id)
    assert res.json()["cloud_user_id"] == cloud_id
    print(f"✅ Created user ID: {user_id} with cloud_user_id: {cloud_id}")
    
    res = session.post(f"{BASE_URL}/users", json=user_data)
    assert res.status_code == 200 and res.json()["user_id"] == user_id
    print("✅ Idempotent user creation works.")
    
    res = session.get(f"{BASE_URL}/users", params={"cloud_user_id": cloud_id})
    assert res.status_code == 200 and res.json()["user_id"] == user_id
    print("✅ GET /users?cloud_user_id= works.")
    
    res = session.post(f"{BASE_URL}/users", json={"cloud_user_id": -1, "username": "invalid", "display_name": "Invalid"})
    assert res.status_code == 422 and res.json()["code"] == "invalid_cloud_user_id"
    print("✅ Invalid cloud_user_id (negative) returns 422.")
    
    res = session.post(f"{BASE_URL}/users", json={"cloud_user_id": 0, "username": "invalid2", "display_name": "Invalid2"})
    assert res.status_code == 422 and res.json()["code"] == "invalid_cloud_user_id"
    print("✅ Invalid cloud_user_id (zero) returns 422.")
    
    res = session.put(f"{BASE_URL}/users/{user_id}", json={"classifier_mode": "cloud", "lease_expires_at": "2026-12-31T23:59:59Z"})
    assert res.status_code == 200 and res.json()["classifier_mode"] == "cloud"
    print("✅ PUT /users/{id} works.")

    print_step("2. Projects (Validation & Ordering)")
    # Test title validation
    res = session.post(f"{BASE_URL}/projects", json={"user_id": user_id, "title": "   ", "quote": "test"})
    assert res.status_code == 422 and res.json()["code"] == "invalid_body"
    print("✅ Empty title (whitespace) returns 422.")
    
    res = session.post(f"{BASE_URL}/projects", json={"user_id": user_id, "title": "x" * 121, "quote": "test"})
    assert res.status_code == 422 and res.json()["code"] == "invalid_body"
    print("✅ Title > 120 chars returns 422.")
    
    # Test quote validation
    res = session.post(f"{BASE_URL}/projects", json={"user_id": user_id, "title": "Test", "quote": "   "})
    assert res.status_code == 200 and res.json()["quote"] is None
    print("✅ Whitespace-only quote stored as null.")
    
    res = session.post(f"{BASE_URL}/projects", json={"user_id": user_id, "title": "Test", "quote": "x" * 121})
    assert res.status_code == 422 and res.json()["code"] == "invalid_body"
    print("✅ Quote > 120 chars returns 422.")
    
    # Test valid project
    res = session.post(f"{BASE_URL}/projects", json={"user_id": user_id, "title": f"Test Project {unique_suffix}", "quote": "Initial quote"})
    assert res.status_code == 200
    project_id = res.json()["project_id"]
    initial_updated_at = res.json()["updated_at"]
    print(f"✅ Created project ID: {project_id}")
    
    res = session.put(f"{BASE_URL}/projects/{project_id}", json={"quote": "New quote"})
    assert res.status_code == 200 and res.json()["updated_at"] == initial_updated_at
    print("✅ Changing only 'quote' does not update 'updated_at'.")
    
    time.sleep(1.1)
    
    res = session.put(f"{BASE_URL}/projects/{project_id}", json={"title": f"Updated Test Project {unique_suffix}"})
    assert res.status_code == 200 and res.json()["updated_at"] != initial_updated_at
    print("✅ Changing 'title' updates 'updated_at'.")

    print_step("3. File Tree Rules")
    res = session.post(f"{BASE_URL}/nodes", json={"project_id": project_id, "parent_id": None, "kind": "folder", "name": f"Docs_{unique_suffix}", "position": 0})
    assert res.status_code == 200
    folder_id = res.json()["node_id"]
    
    res = session.post(f"{BASE_URL}/nodes", json={"project_id": project_id, "parent_id": folder_id, "kind": "txt", "name": "test.txt", "content": "hi", "position": 0})
    assert res.status_code == 200
    txt_id = res.json()["node_id"]
    
    res = session.post(f"{BASE_URL}/nodes", json={"project_id": project_id, "parent_id": folder_id, "kind": "txt", "name": "bad/name.txt", "content": "hi"})
    assert res.status_code == 422
    print("✅ Name validation (no '/') works.")
    
    res = session.post(f"{BASE_URL}/nodes", json={"project_id": project_id, "parent_id": folder_id, "kind": "txt", "name": "TEST.TXT", "content": "hi"})
    assert res.status_code == 409 and res.json()["code"] == "duplicate_name"
    print("✅ Duplicate name detection (case-insensitive) works.")
    
    # Test GET /nodes metadata only
    res = session.get(f"{BASE_URL}/nodes", params={"project_id": project_id})
    assert res.status_code == 200
    nodes = res.json()["nodes"]
    assert all("content" not in node and "url" not in node for node in nodes)
    assert all("has_file" in node for node in nodes)
    print("✅ GET /nodes returns metadata only (no content/url), includes has_file.")
    
    # Test GET /nodes/{id}
    res = session.get(f"{BASE_URL}/nodes/{txt_id}")
    assert res.status_code == 200
    assert "content" not in res.json() and "url" not in res.json()
    assert "has_file" in res.json()
    print("✅ GET /nodes/{id} returns metadata only.")
    
    # Test PUT /nodes/{id} duplicate name check
    res = session.post(f"{BASE_URL}/nodes", json={"project_id": project_id, "parent_id": folder_id, "kind": "txt", "name": "another.txt", "content": "test", "position": 1})
    another_id = res.json()["node_id"]
    res = session.put(f"{BASE_URL}/nodes/{another_id}", json={"name": "TEST.TXT"})
    assert res.status_code == 409 and res.json()["code"] == "duplicate_name"
    print("✅ PUT /nodes/{id} duplicate name check works.")

    print_step("4. File Uploads & Retrieval")
    res = session.post(f"{BASE_URL}/nodes", json={"project_id": project_id, "parent_id": folder_id, "kind": "png", "name": f"image_{unique_suffix}.png", "position": 0})
    assert res.status_code == 200
    png_node_id = res.json()["node_id"]
    
    fake_png = b"\x89PNG\r\n\x1a\n" + b"fake image data"
    files = {"file": ("test.png", fake_png, "image/png")}
    res = session.post(f"{BASE_URL}/nodes/{png_node_id}/upload", files=files)
    assert res.status_code == 200, f"Upload failed: {res.json()}"
    file_path = res.json()["file_path"]
    assert str(uuid.UUID(os.path.basename(file_path).split(".")[0]))
    print(f"✅ Upload accepted, saved as UUID: {os.path.basename(file_path)}")
    
    files = {"file": ("fake.png", b"not a png", "image/png")}
    res = session.post(f"{BASE_URL}/nodes/{png_node_id}/upload", files=files)
    assert res.status_code == 400 and res.json()["code"] == "unsupported_file_type"
    print("✅ Magic byte validation returns unsupported_file_type.")
    
    res = session.get(f"{BASE_URL}/nodes/{png_node_id}/file")
    assert res.status_code == 200 and res.headers["content-type"] == "image/png"
    print("✅ GET /nodes/{id}/file returns correct Content-Type.")

    print_step("5. Snapshots Lifecycle")
    res = session.post(f"{BASE_URL}/nodes/{txt_id}/snapshots", json={"content": "Hello world", "origin": "manual"})
    assert res.status_code == 200
    snap1_id = res.json()["snapshot_id"]
    
    res = session.post(f"{BASE_URL}/nodes/{txt_id}/snapshots", json={"content": "Hello world", "origin": "manual"})
    assert res.status_code == 200 and res.json()["skipped"] is True and res.json()["snapshot_id"] == snap1_id
    print("✅ Skipping unchanged content returns existing snapshot_id and skipped=true.")
    
    res = session.post(f"{BASE_URL}/nodes/{txt_id}/snapshots", json={"content": "Hello universe", "origin": "manual"})
    assert res.status_code == 200
    snap2_id = res.json()["snapshot_id"]
    
    res = session.get(f"{BASE_URL}/nodes/{txt_id}/snapshots/compare", params={"snapshot_a": snap1_id, "snapshot_b": snap2_id})
    assert res.status_code == 200
    assert "unified_diff" in res.json() and "word_level_diff" in res.json()
    assert any(p["type"] == "delete" and "world" in p["text"] for p in res.json()["word_level_diff"]["parts"])
    print("✅ Word-level diff generated correctly.")
    
    res = session.post(f"{BASE_URL}/nodes/{txt_id}/snapshots/{snap1_id}/restore")
    assert res.status_code == 200 and res.json()["content"] == "Hello world"
    
    res = session.get(f"{BASE_URL}/nodes/{txt_id}/snapshots")
    snaps = res.json()["snapshots"]
    assert any(s["origin"] == "auto_before_restore" for s in snaps)
    print("✅ Restore creates 'auto_before_restore' snapshot and updates content.")

    print_step("6. Stale Write Protection")
    res = session.get(f"{BASE_URL}/nodes/{txt_id}/content")
    old_updated_at = res.json()["updated_at"]
    
    time.sleep(1.1)
    
    res = session.put(f"{BASE_URL}/nodes/{txt_id}/content", json={"content": "New content", "base_updated_at": old_updated_at})
    assert res.status_code == 200
    new_updated_at = res.json()["updated_at"]
    
    time.sleep(1.1)
    
    res = session.put(f"{BASE_URL}/nodes/{txt_id}/content", json={"content": "Overwrite attempt", "base_updated_at": old_updated_at})
    assert res.status_code == 409 and res.json()["code"] == "stale_write"
    assert "current_updated_at" in res.json()
    print("✅ Stale write protection returns current_updated_at.")

    print_step("7. Payload Limits")
    large_text = "x" * (6 * 1024 * 1024)
    res = session.put(f"{BASE_URL}/nodes/{txt_id}/content", json={"content": large_text})
    assert res.status_code == 413 and res.json()["code"] == "payload_too_large"
    print("✅ Text > 5MB correctly returns 413 payload_too_large.")

    print_step("8. Cascade Deletion (Files & Nodes)")
    res = session.delete(f"{BASE_URL}/projects/{project_id}")
    assert res.status_code == 200
    
    assert not os.path.exists(file_path), "File should have been deleted from disk"
    print("✅ Project deletion cascades to delete physical files from disk.")
    
    res = session.get(f"{BASE_URL}/nodes", params={"project_id": project_id})
    assert len(res.json()["nodes"]) == 0
    print("✅ All nodes deleted.")

    print_step("9. Regression checks")
    res = session.post(f"{BASE_URL}/projects", json={"user_id": user_id, "title": f"Regression {unique_suffix}", "quote": "q"})
    pid = res.json()["project_id"]

    def node(kind, name, parent=None, **extra):
        r = session.post(f"{BASE_URL}/nodes", json={"project_id": pid, "parent_id": parent, "kind": kind, "name": name, **extra})
        assert r.status_code == 200, r.text
        return r.json()["node_id"]

    def put(node_id, **body):
        return session.put(f"{BASE_URL}/nodes/{node_id}", json=body)

    def order(parent):
        nodes = session.get(f"{BASE_URL}/nodes", params={"project_id": pid}).json()["nodes"]
        kids = [n for n in nodes if n["parent_id"] == parent]
        assert [n["position"] for n in kids] == list(range(len(kids)))
        return [n["name"] for n in kids]

    for empty in (None, "", "   "):
        session.put(f"{BASE_URL}/projects/{pid}", json={"quote": "q"})
        res = session.put(f"{BASE_URL}/projects/{pid}", json={"quote": empty})
        assert res.status_code == 200 and res.json()["quote"] is None
    res = session.put(f"{BASE_URL}/projects/{pid}", json={"quote": "keep"})
    res = session.put(f"{BASE_URL}/projects/{pid}", json={"title": f"Regression2 {unique_suffix}"})
    assert res.json()["quote"] == "keep"
    print("✅ A quote can be cleared, and isn't touched when it isn't sent.")

    outer = node("folder", "outer")
    inner = node("folder", "inner", outer)
    deep = node("txt", "deep", inner, content="x")
    assert put(deep, parent_id=outer).json()["parent_id"] == outer
    assert put(deep, parent_id=None).json()["parent_id"] is None
    assert put(deep, name="deep2").json()["parent_id"] is None
    for target in (outer, inner):
        res = put(outer, parent_id=target)
        assert res.status_code == 400 and res.json()["code"] == "invalid_move"
    print("✅ Moves up and to the root work; moves into itself or a child are rejected.")

    node("txt", "same", outer, content="")
    clash = node("txt", "SAME", content="")
    res = put(clash, parent_id=outer)
    assert res.status_code == 409 and res.json()["code"] == "duplicate_name"
    other = session.post(f"{BASE_URL}/projects", json={"user_id": user_id, "title": "Other"}).json()["project_id"]
    foreign = session.post(f"{BASE_URL}/nodes", json={"project_id": other, "kind": "folder", "name": "f"}).json()["node_id"]
    assert put(clash, parent_id=foreign).json()["code"] == "parent_not_folder"
    session.delete(f"{BASE_URL}/projects/{other}")
    print("✅ Moving checks duplicate names and the project.")

    box = node("folder", "box")
    ids = {name: node("txt", name, box, content="") for name in "abc"}
    assert order(box) == ["a", "b", "c"]
    put(ids["c"], position=0)
    assert order(box) == ["c", "a", "b"]
    put(ids["c"], position=99)
    assert order(box) == ["a", "b", "c"]
    print("✅ Positions shift the siblings.")

    text = ids["a"]
    rev = session.get(f"{BASE_URL}/nodes/{text}/content").json()["revision"]
    save = lambda body: session.put(f"{BASE_URL}/nodes/{text}/content", json=body)
    first = save({"content": "tab 1", "base_revision": rev})
    assert first.status_code == 200 and first.json()["revision"] == rev + 1
    second = save({"content": "tab 2", "base_revision": rev})
    assert second.status_code == 409 and second.json()["current_revision"] == rev + 1
    assert session.get(f"{BASE_URL}/nodes/{text}/content").json()["content"] == "tab 1"
    print("✅ Two saves in the same second can't overwrite each other.")

    count = lambda: len(list(UPLOAD_DIR.glob("*"))) if UPLOAD_DIR.exists() else 0
    img = node("png", "img", box)
    png = b"\x89PNG\r\n\x1a\n"
    before = count()
    for target, name, data in ((text, "a.png", png), (img, "a.pdf", b"%PDF-1"), (img, "a.png", b"text")):
        res = session.post(f"{BASE_URL}/nodes/{target}/upload", files={"file": (name, data)})
        assert res.status_code == 400 and res.json()["code"] == "unsupported_file_type"
    assert count() == before
    for _ in range(2):
        res = session.post(f"{BASE_URL}/nodes/{img}/upload", files={"file": ("../../x.png", png)})
        assert res.status_code == 200 and Path(res.json()["file_path"]).parent == UPLOAD_DIR
    assert count() == before + 1
    print("✅ Uploads must match the node's kind and leave no orphan files.")

    save({"content": "سطر أول\n\nسطر ثان"})
    snap = session.post(f"{BASE_URL}/nodes/{text}/snapshots", json={"origin": "manual"}).json()["snapshot_id"]
    save({"content": "سطر أول\n\nسطر ثالث جديد"})
    url = f"{BASE_URL}/nodes/{text}/snapshots/compare"
    parts = session.get(url, params={"snapshot_a": snap, "snapshot_b": "current"}).json()["word_level_diff"]["parts"]
    assert "".join(p["text"] for p in parts if p["type"] != "delete") == "سطر أول\n\nسطر ثالث جديد"
    assert session.get(url, params={"snapshot_a": snap, "snapshot_b": "x"}).json()["code"] == "invalid_body"
    assert "revision" in session.post(f"{BASE_URL}/nodes/{text}/snapshots/{snap}/restore").json()
    assert session.get(f"{BASE_URL}/nope").json()["code"] == "not_found"
    session.delete(f"{BASE_URL}/projects/{pid}")
    assert count() == before
    print("✅ The diff keeps spaces and line breaks.")

    print_step("🎉 ALL CONTRACT TESTS PASSED SUCCESSFULLY! 🎉")

if __name__ == "__main__":
    main()
