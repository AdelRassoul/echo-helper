"""One press updates the installed program: the published installer is downloaded, checked
against the fingerprint GitHub gives for it, and run quietly over the old version. The
writer's Echo folder is not touched, and the helper comes back by itself."""
import json
import logging
import os
import subprocess
import sys
import tempfile
import threading
import time
import urllib.request
from pathlib import Path

from fastapi import APIRouter

import embedding
from library import fail

router = APIRouter()
logger = logging.getLogger("echo_helper")

VERSION = "1.5.0"
TRIES, PAUSE = 30, 5
LATEST = "https://api.github.com/repos/AdelRassoul/echo-helper/releases/latest"
OURS = "https://github.com/AdelRassoul/echo-helper/releases/download/"

_lock = threading.Lock()
_state = {"state": "idle", "done": 0, "total": 0}


def can_update():
    """Only the installed Windows program, never `python main.py`."""
    return sys.platform == "win32" and bool(getattr(sys, "frozen", False))


def number(version):
    return tuple(int(p) for p in version.lstrip("v").split("."))


def newest():
    """(version, address, size, sha256) of the published installer, or None when this one is current."""
    with urllib.request.urlopen(urllib.request.Request(LATEST, headers={"Accept": "application/vnd.github+json", "User-Agent": "EchoHelper"}), timeout=20) as r:
        release = json.load(r)
    asset = next(a for a in release["assets"] if a["name"] == "EchoSetup.exe")
    kind, _, digest = (asset.get("digest") or "").partition(":")
    if kind != "sha256" or len(digest) != 64 or not asset["browser_download_url"].startswith(OURS):
        raise RuntimeError("The release has no fingerprint to check")
    return (release["tag_name"], asset["browser_download_url"], asset["size"], digest) if number(release["tag_name"]) > number(VERSION) else None


def install(path):
    # The installer starts the new helper; without this it would inherit the old one's packing details.
    env = {k: v for k, v in os.environ.items() if not k.startswith("_PYI")} | {"PYINSTALLER_RESET_ENVIRONMENT": "1"}
    subprocess.Popen([str(path), "/VERYSILENT", "/SUPPRESSMSGBOXES", "/NORESTART"], env=env, close_fds=True)


def _run():
    try:
        found = newest()
        if not found:
            _state.update(state="current")
            return
        version, url, size, digest = found
        _state.update(total=size)
        path = Path(tempfile.gettempdir()) / f"EchoSetup-{version}.exe"
        for left in range(TRIES, -1, -1):
            try:
                embedding.fetch(url, path, size, digest, lambda have: _state.update(done=have))
                break
            except Exception as e:      # a slow connection drops; the next try goes on from the byte it reached
                logger.warning("Update download stopped: %s", e)
                if not left:
                    raise
                time.sleep(PAUSE)
        _state.update(state="installing", done=size)
        install(path)
    except Exception as e:
        logger.warning("Update failed: %s", e)
        _state.update(state="failed")


@router.get("/update")
def status():
    return {**_state, "version": VERSION}


@router.post("/update")
def start():
    if not can_update():
        fail(409, "cannot_update", "Only the installed program updates itself")
    with _lock:
        if _state["state"] not in ("downloading", "installing"):
            _state.update(state="downloading", done=0, total=0)
            threading.Thread(target=_run, daemon=True, name="update").start()
    return status()
