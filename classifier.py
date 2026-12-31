"""The writer's own classifier: AraBERT fine-tuned for text type and genre (Adel Rassoul, 2026)."""
import html
import json
import logging
import os
import re
import shutil
import threading

import embedding
from database import ECHO_DIR

logger = logging.getLogger("echo_helper")

MODEL_ID = "echo-arabert"
MODEL_DIR = ECHO_DIR / "models" / MODEL_ID
# Published at https://huggingface.co/limit7/echo-arabert. Fixed to one commit, so a later upload cannot change what users get.
URL = "https://huggingface.co/limit7/echo-arabert/resolve/b3640db4fe175419db08d03af61cd5cce8ede401"
FILES = {   # name: (size, sha256)
    "type.onnx": (137428331, "a09e4a4935a6f40f55769ac31cb4dbff1a5257bee0b81cb08c068dc878ba6bc8"),
    "genre.onnx": (137438419, "24cd32575fb898f5b7887f1ef55fb1d3e9c6e8dcff52ada6778d44ac41dba885"),
    "tokenizer.json": (1776960, "b822d30d37de1d87400e891701268c0f8acf979c5ecc0eb424e831407cbe3498"),
    "labels.json": (633, "1bb07668db3f32931aaa120a9759f5b8e553d5abf4eacc78fd0e65b82e5c1ec4"),
}
BATCH = 8

_load_lock = threading.Lock()
_loaded = None


class ModelMissing(Exception):
    pass


def is_ready():
    return all((MODEL_DIR / f).exists() for f in FILES)


_download_lock = threading.Lock()
_download = {"running": False, "done": 0, "error": None}


def status():
    with _download_lock:
        d = dict(_download)
    total = sum(size for size, _ in FILES.values())
    ready = is_ready()
    return {"id": MODEL_ID, "state": "ready" if ready else "downloading" if d["running"] else "failed" if d["error"] else "missing",
            "downloaded_bytes": total if ready else d["done"], "total_bytes": total, "error": None if ready else d["error"]}


def _run_download():
    error = None
    try:
        MODEL_DIR.mkdir(parents=True, exist_ok=True)
        if shutil.disk_usage(MODEL_DIR).free < sum(size for size, _ in FILES.values()) + 200_000_000:
            raise RuntimeError("Not enough free disk space")
        base = 0
        for name, (size, digest) in FILES.items():
            if not (MODEL_DIR / name).exists():
                embedding.fetch(f"{URL}/{name}", MODEL_DIR / name, size, digest, lambda have, base=base: _download.update(done=base + have))
            base += size
    except Exception as e:
        logger.warning("Classifier download failed: %s", e)
        error = str(e) if isinstance(e, RuntimeError) else "Could not download the classifier"
    with _download_lock:
        _download.update(running=False, error=error)


def start_download():
    with _download_lock:
        if is_ready() or _download["running"]:
            return
        _download.update(running=True, done=0, error=None)
    threading.Thread(target=_run_download, daemon=True, name="classifier-download").start()


# ---------- text preparation ----------
# The same steps, in the same order, as ArabertPreprocessor for bert-base-arabertv02
# (arabert 1.0.1), which prepared the training texts. Any difference would quietly
# lower the accuracy; test_classifier.py compares the two.

_LINKS = [re.compile(p) for p in (
    r"(http(s)?:\/\/.)?(www\.)?[-a-zA-Z0-9@:%._\+~#=]{2,256}\.[a-z]{2,6}\b([-a-zA-Z0-9@:%_\+.~#?&//=]*)",
    r"http[s]?://[a-zA-Z0-9_\-./~\?=%&]+", r"www[a-zA-Z0-9_\-?=%&/.~]+", r"[a-zA-Z]+\.com", r"(?=http)[^\s]+", r"(?=www)[^\s]+", r"://")]
_MAILS = [re.compile(p) for p in (r"[\w-]+@([\w-]+\.)+[\w-]+", r"\S+@\S+")]
_REJECTED = re.compile(r"[^0-9\u0621-\u063A\u0640-\u066C\u0671-\u0674a-zA-Z\[\]!\"#\$%\'\(\)\*\+,\.:;\-<=·>?@\[\\\]\^_ـ`{\|}~—٪’،؟`୍“؛”ۚ»؛\s+«–…‘]")
_DIGITS = str.maketrans("٠١٢٣٤٥٦٧٨٩", "0123456789")


def prepare(text):
    text = html.unescape(text)
    text = re.sub(r"[\u064b-\u0652\u0640]", "", text)
    for pattern in _LINKS:
        text = pattern.sub(" [رابط] ", text)
    for pattern in _MAILS:
        text = pattern.sub(" [بريد] ", text)
    text = re.sub(r"@[\w\d]+", " [مستخدم] ", text)
    text = re.sub(r"</?[^>]+>", " ", text)
    text = text.translate(_DIGITS)
    text = re.sub(r"(\D)\1{2,}", r"\1\1", text)
    text = re.sub(r"([^0-9\u0621-\u063A\u0641-\u064A\u0660-\u0669a-zA-Z\[\]])", r" \1 ", text)
    text = re.sub(r"(\d+)([\u0621-\u063A\u0641-\u064A\u0660-\u066C]+)", r" \1 \2 ", text)
    text = re.sub(r"([\u0621-\u063A\u0641-\u064A\u0660-\u066C]+)(\d+)", r" \1 \2 ", text)
    text = _REJECTED.sub(" ", text.replace("/", "-"))
    return " ".join(text.replace("\ufe0f", "").split())


# ---------- use ----------

def _load():
    global _loaded
    with _load_lock:
        if _loaded is None:
            if not is_ready():
                raise ModelMissing()
            import onnxruntime
            from tokenizers import Tokenizer
            labels = json.loads((MODEL_DIR / "labels.json").read_text(encoding="utf-8"))
            tokenizer = Tokenizer.from_file(str(MODEL_DIR / "tokenizer.json"))
            tokenizer.enable_truncation(labels["max_len"])
            tokenizer.enable_padding(pad_id=tokenizer.token_to_id("[PAD]"), pad_token="[PAD]")
            options = onnxruntime.SessionOptions()
            options.intra_op_num_threads = int(os.environ.get("ECHO_THREADS") or max(1, (os.cpu_count() or 2) // 2))
            sessions = {name: onnxruntime.InferenceSession(str(MODEL_DIR / f"{name}.onnx"), options, providers=["CPUExecutionProvider"]) for name in ("type", "genre")}
            _loaded = (labels, tokenizer, sessions)
        return _loaded


def classify(texts, what):
    """One row of scores per text: "type" adds up to 1, each "genre" stands alone from 0 to 1."""
    import numpy as np
    labels, tokenizer, sessions = _load()
    rows = []
    for i in range(0, len(texts), BATCH):
        encoded = tokenizer.encode_batch([prepare(t[:labels["max_chars"]]) for t in texts[i:i + BATCH]])
        rows.append(sessions[what].run(None, {
            "input_ids": np.array([e.ids for e in encoded], dtype=np.int64),
            "attention_mask": np.array([e.attention_mask for e in encoded], dtype=np.int64)})[0])
    logits = np.vstack(rows)
    if what == "genre":
        return 1 / (1 + np.exp(-logits))
    powers = np.exp(logits - logits.max(1, keepdims=True))
    return powers / powers.sum(1, keepdims=True)


def certainty(score):
    return "confident" if score >= 0.7 else "likely" if score >= 0.5 else "uncertain"
