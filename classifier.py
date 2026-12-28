"""The writer's own classifier: AraBERT fine-tuned for text type and genre (Adel Rassoul, 2026)."""
import html
import json
import os
import re
import threading

from database import ECHO_DIR

MODEL_ID = "echo-arabert"
MODEL_DIR = ECHO_DIR / "models" / MODEL_ID
FILES = ("type.onnx", "genre.onnx", "tokenizer.json", "labels.json")
BATCH = 8

_load_lock = threading.Lock()
_loaded = None


class ModelMissing(Exception):
    pass


def is_ready():
    return all((MODEL_DIR / f).exists() for f in FILES)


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
