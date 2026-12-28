"""The search model: downloaded once on request, then runs offline on this computer."""
import hashlib
import json
import logging
import os
import re
import shutil
import threading
import unicodedata
import urllib.error
import urllib.request

from database import ECHO_DIR

logger = logging.getLogger("echo_helper")

# AraBERT classifies well but its vectors compare badly, so search has its own model (MIT license).
MODEL_ID = "multilingual-e5-small"
MODEL_URL = "https://huggingface.co/intfloat/multilingual-e5-small/resolve"
MODEL_FILES = {"model.onnx": "onnx/model.onnx", "tokenizer.json": "onnx/tokenizer.json"}
APPROX_BYTES = 487_000_000
DIM = 384
BATCH = 16
MODEL_DIR = ECHO_DIR / "models" / MODEL_ID
MARKER = MODEL_DIR / "installed.json"   # written last: its presence means the model is complete

_state_lock = threading.Lock()
_state = {"downloading": False, "done": 0, "total": APPROX_BYTES, "error": None}
_load_lock = threading.Lock()
_loaded = None


class ModelMissing(Exception):
    pass


def is_ready():
    return MARKER.exists()


def status():
    with _state_lock:
        s = dict(_state)
    state = "ready" if is_ready() else "downloading" if s["downloading"] else "failed" if s["error"] else "missing"
    return {
        "id": MODEL_ID, "state": state, "dim": DIM,
        "downloaded_bytes": s["total"] if state == "ready" else s["done"],
        "total_bytes": s["total"], "error": s["error"] if state == "failed" else None
    }


# ---------- download ----------

class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


def _file_info(url):
    """Size, sha256 and commit, which Hugging Face puts on its own (unredirected) answer."""
    request = urllib.request.Request(url, method="HEAD", headers={"Accept-Encoding": "identity"})
    try:
        headers = urllib.request.build_opener(_NoRedirect).open(request, timeout=30).headers
    except urllib.error.HTTPError as e:
        if e.code not in (301, 302, 303, 307, 308):
            raise
        headers = e.headers
    digest = (headers.get("X-Linked-Etag") or headers.get("ETag") or "").replace("W/", "").strip('"')
    size = headers.get("X-Linked-Size") or headers.get("Content-Length")
    if not re.fullmatch(r"[0-9a-f]{64}", digest) or not size:
        raise RuntimeError("The model server did not give a checksum")
    return int(size), digest, headers.get("X-Repo-Commit") or "main"


def _fetch(url, target, size, digest, base):
    part = target.with_name(target.name + ".part")
    have = part.stat().st_size if part.exists() else 0
    if have > size:
        part.unlink()
        have = 0
    if have < size:
        request = urllib.request.Request(url, headers={"Range": f"bytes={have}-"} if have else {})
        with urllib.request.urlopen(request, timeout=60) as response:
            resumed = have and response.status == 206
            have = have if resumed else 0
            with open(part, "ab" if resumed else "wb") as f:
                while block := response.read(1024 * 1024):
                    f.write(block)
                    have += len(block)
                    with _state_lock:
                        _state["done"] = base + have
    sha = hashlib.sha256()
    with open(part, "rb") as f:
        while block := f.read(1024 * 1024):
            sha.update(block)
    if sha.hexdigest() != digest:
        if part.stat().st_size >= size:
            part.unlink()  # complete but wrong: start again next time
        raise RuntimeError("The download is incomplete or damaged")
    os.replace(part, target)


def _download(on_ready):
    try:
        MODEL_DIR.mkdir(parents=True, exist_ok=True)
        commit, infos = "main", {}
        for name, path in MODEL_FILES.items():
            size, digest, found = _file_info(f"{MODEL_URL}/{commit}/{path}")
            commit = found  # every file from the same version
            infos[name] = (size, digest)
        total = sum(size for size, _ in infos.values())
        with _state_lock:
            _state["total"] = total
        if shutil.disk_usage(MODEL_DIR).free < total + 200_000_000:
            raise RuntimeError("Not enough free disk space")
        base = 0
        for name, path in MODEL_FILES.items():
            size, digest = infos[name]
            if not (MODEL_DIR / name).exists():
                _fetch(f"{MODEL_URL}/{commit}/{path}", MODEL_DIR / name, size, digest, base)
            base += size
            with _state_lock:
                _state["done"] = base
        MARKER.write_text(json.dumps({"model": MODEL_ID, "commit": commit, "sha256": {n: d for n, (_, d) in infos.items()}}), encoding="utf-8")
        with _state_lock:
            _state["downloading"] = False
        on_ready()
    except Exception as e:
        logger.warning("Model download failed: %s", e)
        with _state_lock:
            _state.update(downloading=False, error=str(e) if isinstance(e, RuntimeError) else "Could not download the model")


def start_download(on_ready):
    with _state_lock:
        if is_ready() or _state["downloading"]:
            return
        _state.update(downloading=True, error=None, done=0)
    threading.Thread(target=_download, args=(on_ready,), daemon=True, name="model-download").start()


# ---------- use ----------

def normalize(text):
    """Drops vowel marks and stretching, so كَتَبَ and كتب search alike."""
    text = unicodedata.normalize("NFKC", text)
    text = re.sub(r"[\u064b-\u065f\u0670\u0640]", "", text)
    return re.sub(r"\s+", " ", text).strip()


def _load():
    global _loaded
    with _load_lock:
        if _loaded is None:
            if not is_ready():
                raise ModelMissing()
            import onnxruntime
            from tokenizers import Tokenizer
            tokenizer = Tokenizer.from_file(str(MODEL_DIR / "tokenizer.json"))
            tokenizer.enable_truncation(512)
            tokenizer.enable_padding(pad_id=tokenizer.token_to_id("<pad>") or 0, pad_token="<pad>")
            options = onnxruntime.SessionOptions()
            options.intra_op_num_threads = max(1, (os.cpu_count() or 2) // 2)  # leave the computer usable
            session = onnxruntime.InferenceSession(str(MODEL_DIR / "model.onnx"), options, providers=["CPUExecutionProvider"])
            _loaded = (tokenizer, session, {i.name for i in session.get_inputs()})
        return _loaded


def embed(texts, query=False):
    """Unit vectors, one row per text. The prefixes are part of how e5 was trained."""
    import numpy as np
    tokenizer, session, inputs = _load()
    prefix = "query: " if query else "passage: "
    encoded = tokenizer.encode_batch([prefix + normalize(t) for t in texts])
    ids = np.array([e.ids for e in encoded], dtype=np.int64)
    mask = np.array([e.attention_mask for e in encoded], dtype=np.int64)
    feed = {"input_ids": ids, "attention_mask": mask, "token_type_ids": np.zeros_like(ids)}
    hidden = session.run(None, {k: v for k, v in feed.items() if k in inputs})[0]
    weights = mask[..., None].astype(np.float32)
    vectors = (hidden * weights).sum(1) / weights.sum(1)
    return (vectors / np.linalg.norm(vectors, axis=1, keepdims=True)).astype(np.float32)
