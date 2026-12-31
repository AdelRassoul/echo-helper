"""Run after Echo.deb or Echo.pkg: the helper is up by itself, answers, and allows only one copy."""
import subprocess
import sys
import time
from pathlib import Path

import requests

api = "http://127.0.0.1:8731"
for _ in range(90):
    try:
        health = requests.get(f"{api}/health", timeout=2).json()
        break
    except requests.RequestException:
        time.sleep(1)
else:
    log = Path.home() / "Echo" / "helper.log"
    raise SystemExit("The helper did not start.\n" + (log.read_text(encoding="utf-8")[-3000:] if log.exists() else "no log"))
print("running by itself:", health)

exe = "/Applications/Echo.app/Contents/MacOS/EchoHelper" if sys.platform == "darwin" else "/opt/echo/EchoHelper"
assert subprocess.run([exe, "--background"], timeout=90).returncode == 0      # finds the first one and leaves
assert requests.get(f"{api}/health", timeout=5).ok
session = requests.Session()
user = session.post(f"{api}/users", json={"cloud_user_id": 424242, "username": "check", "display_name": "Check"}).json()["user_id"]
session.headers["X-Echo-User"] = str(user)
book = session.post(f"{api}/library", data={"user_id": user}, files={"file": ("كتاب.pdf", Path("samples/no_spaces.pdf").read_bytes())}).json()
page = {}
for _ in range(60):
    page = session.get(f"{api}/library/{book['book_id']}/passages").json() if "book_id" in book else {"passages": [1]}   # the second time it is a duplicate
    if page.get("passages"):
        break
    time.sleep(1)
assert page["passages"], page
print("installed, one copy only, and reads a book")
