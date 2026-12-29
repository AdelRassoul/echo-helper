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
