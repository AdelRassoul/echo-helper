"""The installer run quietly over a helper that is working: the new one takes its place."""
import sys
import time
from pathlib import Path

import requests

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import update

API = "http://127.0.0.1:8731"
assert requests.get(f"{API}/health", timeout=5).json()["can_update"] is True
# The published version is not newer than this one, or is the one before it: nothing may be installed.
requests.post(f"{API}/update", timeout=5).raise_for_status()
for _ in range(60):
    state = requests.get(f"{API}/update", timeout=5).json()["state"]
    if state != "downloading":
        break
    time.sleep(1)
assert state == "current", state
before = requests.get(f"{API}/users", params={"cloud_user_id": 424242}, timeout=5).json()
update.install(Path("dist/EchoSetup.exe").resolve())
gone = False
for _ in range(180):
    try:
        requests.get(f"{API}/health", timeout=2).raise_for_status()
        if gone:
            break
    except requests.RequestException:
        gone = True
    time.sleep(.25)
else:
    raise SystemExit("The helper did not come back after the update")
assert requests.get(f"{API}/users", params={"cloud_user_id": 424242}, timeout=5).json() == before
print("updated over a running helper, and the work is still there")
