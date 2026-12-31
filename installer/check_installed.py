"""Run after EchoSetup.exe: the helper is up by itself, answers, and allows only one copy."""
import subprocess
import time
import winreg

import requests

for _ in range(60):
    try:
        health = requests.get("http://127.0.0.1:8731/health", timeout=2).json()
        break
    except requests.RequestException:
        time.sleep(1)
else:
    from pathlib import Path
    log = Path.home() / "Echo" / "helper.log"
    raise SystemExit("The helper did not start.\n" + (log.read_text(encoding="utf-8")[-3000:] if log.exists() else "no log"))
print("running by itself:", health)

command = winreg.QueryValue(winreg.HKEY_CURRENT_USER, r"Software\Classes\echo-helper\shell\open\command")
startup = winreg.QueryValueEx(winreg.OpenKey(winreg.HKEY_CURRENT_USER, r"Software\Microsoft\Windows\CurrentVersion\Run"), "EchoHelper")[0]
assert startup.endswith("--background") and command.endswith("--background")
exe = startup.split('"')[1]

second = subprocess.run([exe, "--background"], timeout=60)      # finds the first one and leaves
assert second.returncode == 0 and requests.get("http://127.0.0.1:8731/health", timeout=5).ok
count = subprocess.run(["tasklist", "/FI", "IMAGENAME eq EchoHelper.exe"], capture_output=True, text=True).stdout.count("EchoHelper.exe")
assert count == 1, count
subprocess.run(["python", "test_local.py"], check=True)
print("installed, starts with Windows, one copy only, and answers correctly")

# The classifier, downloaded from its public page by the installed program and used on a real poem.
api = "http://127.0.0.1:8731"
session = requests.Session()
user = session.post(f"{api}/users", json={"cloud_user_id": 424242, "username": "classifier_check", "display_name": "Check"}).json()["user_id"]
session.headers["X-Echo-User"] = str(user)
project = session.post(f"{api}/projects", json={"user_id": user, "title": "ديوان", "quote": "شعر"}).json()["project_id"]
node = session.post(f"{api}/nodes", json={"project_id": project, "parent_id": None, "kind": "txt", "name": "قصيدة.txt", "content": "", "position": 0}).json()["node_id"]
started = time.time()
session.post(f"{api}/models/classifier/download").raise_for_status()
while (state := session.get(f"{api}/models/classifier").json())["state"] == "downloading":
    assert time.time() - started < 900, state
    time.sleep(2)
assert state["state"] == "ready", state
print(f"classifier downloaded and checked in {time.time() - started:.0f} s")
poem = ["على قدر أهل العزم تأتي العزائم", "وتأتي على قدر الكرام المكارم", "وتعظم في عين الصغير صغارها", "وتصغر في عين العظيم العظائم"]
answer = session.post(f"{api}/writing/labels", json={"user_id": user, "node_id": node, "paragraphs": poem})
assert answer.ok, answer.text
print("labels:", answer.json())
assert {row["type"] for row in answer.json()["labels"]} == {"شعر"}, answer.json()

# A PDF without spaces, read by the installed program, then classified by itself.
from pathlib import Path
sample = Path("samples/no_spaces.pdf").read_bytes()
book = session.post(f"{api}/library", data={"user_id": user}, files={"file": ("كتاب.pdf", sample)}).json()["book_id"]
for _ in range(60):
    page = session.get(f"{api}/library/{book}/passages").json()
    if page.get("passages"):
        break
    time.sleep(1)
assert page["passages"][0]["text"].startswith("كان الحارس العجوز يفتح باب الدكان"), page
print("a PDF without spaces is read as words")
