"""The search model: downloaded once on request, then runs offline on this computer."""
import hashlib
import json
import logging
import os
import re
import shutil
import threading
import urllib.error
import urllib.request

from arabic import normalize
from database import ECHO_DIR

logger = logging.getLogger("echo_helper")

# AraBERT classifies well but its vectors compare badly, so search has its own model.
# Each one lists its files, and how it was trained to be used: the text added in
# front of queries and passages, and how one vector is made for a whole passage.
MODELS = {
    "multilingual-e5-small": {
        "url": "https://huggingface.co/intfloat/multilingual-e5-small/resolve",
        "files": {"model.onnx": "onnx/model.onnx", "tokenizer.json": "onnx/tokenizer.json"},
        "bytes": 487_000_000, "dim": 384, "query": "query: ", "passage": "passage: ", "pooling": "mean",  # MIT
    },
    "gte-multilingual-base-int8": {
        "url": "https://huggingface.co/Teradata/gte-multilingual-base/resolve",
        "files": {"model.onnx": "onnx/model_int8.onnx", "tokenizer.json": "tokenizer.json"},
        "bytes": 357_000_000, "dim": 768, "query": "", "passage": "", "pooling": "cls",  # Apache 2.0
    },
    "bge-m3-int8": {
        "url": "https://huggingface.co/Xenova/bge-m3/resolve",
        "files": {"model.onnx": "onnx/sentence_transformers_int8.onnx", "tokenizer.json": "tokenizer.json"},
        "bytes": 586_000_000, "dim": 1024, "query": "", "passage": "", "pooling": "cls",  # MIT
    },
}
BATCH = 8

_state_lock = threading.Lock()
_state = {}
_load_lock = threading.Lock()
_loaded = None


def use(name):
    """Chooses the model for everything that follows."""
    global MODEL_ID, MODEL_URL, MODEL_FILES, DIM, MODEL_DIR, MARKER, _loaded
    spec = MODELS[name]
    MODEL_ID, MODEL_URL, MODEL_FILES, DIM = name, spec["url"], spec["files"], spec["dim"]
    MODEL_DIR = ECHO_DIR / "models" / name
    MARKER = MODEL_DIR / "installed.json"   # written last: its presence means the model is complete
    _loaded = None
    _state.update(downloading=False, done=0, total=spec["bytes"], error=None)


# The best of the three on Arabic (compare_models.py, results in README.md).
use("bge-m3-int8")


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


def fetch(url, target, size, digest, progress):
    """Downloads one file, continuing where an earlier try stopped, and checks every byte of it."""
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
                    progress(have)
    sha = hashlib.sha256()
    with open(part, "rb") as f:
        while block := f.read(1024 * 1024):
            sha.update(block)
    if sha.hexdigest() != digest:
        if part.stat().st_size >= size:
            part.unlink()  # complete but wrong: start again next time
        raise RuntimeError("The download is incomplete or damaged")
    os.replace(part, target)


def _progress(done):
    with _state_lock:
        _state["done"] = done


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
                fetch(f"{MODEL_URL}/{commit}/{path}", MODEL_DIR / name, size, digest, lambda have, base=base: _progress(base + have))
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
            options.intra_op_num_threads = int(os.environ.get("ECHO_THREADS") or max(1, (os.cpu_count() or 2) // 2))  # leave the computer usable
            session = onnxruntime.InferenceSession(str(MODEL_DIR / "model.onnx"), options, providers=["CPUExecutionProvider"])
            _loaded = (tokenizer, session, {i.name for i in session.get_inputs()})
        return _loaded


def embed(texts, query=False):
    """Unit vectors, one row per text."""
    import numpy as np
    tokenizer, session, inputs = _load()
    prefix = MODELS[MODEL_ID]["query" if query else "passage"]
    encoded = tokenizer.encode_batch([prefix + normalize(t) for t in texts])
    ids = np.array([e.ids for e in encoded], dtype=np.int64)
    mask = np.array([e.attention_mask for e in encoded], dtype=np.int64)
    feed = {"input_ids": ids, "attention_mask": mask, "token_type_ids": np.zeros_like(ids)}
    feed = {k: v for k, v in feed.items() if k in inputs}
    if "sentence_embedding" in {o.name for o in session.get_outputs()}:
        vectors = session.run(["sentence_embedding"], feed)[0]  # the model file already does this step
    else:
        hidden = session.run(None, feed)[0]
        if MODELS[MODEL_ID]["pooling"] == "cls":
            vectors = hidden[:, 0]
        else:
            weights = mask[..., None].astype(np.float32)
            vectors = (hidden * weights).sum(1) / weights.sum(1)
    return (vectors / np.linalg.norm(vectors, axis=1, keepdims=True)).astype(np.float32)
