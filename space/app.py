"""Echo's two models for phones: the search model and the writer's classifier (AraBERT, limit7/echo-arabert).

A phone sends a few passages, gets numbers back, and nothing is written down here: no text in the
logs, no files, no accounts. The code that uses the models is the same as in the installed helper.
"""
import base64
import logging
import os
import threading

os.environ.setdefault("ECHO_DATA_DIR", "/tmp/Echo")


def processors():
    """What this container may really use. The machine under it has many more, and asking for them all is slower."""
    try:
        quota, period = open("/sys/fs/cgroup/cpu.max").read().split()
        if quota != "max":
            return max(1, round(int(quota) / int(period)))
    except (OSError, ValueError):
        pass
    return min(4, len(os.sched_getaffinity(0)))


os.environ.setdefault("ECHO_THREADS", str(processors()))
print("Processors used:", os.environ["ECHO_THREADS"], "of", os.cpu_count())

import gradio as gr
import numpy as np

try:
    import spaces
except ImportError:              # on an ordinary computer
    spaces = None

import classifier
import embedding

logging.getLogger("httpx").setLevel(logging.WARNING)
MOST_TEXTS, MOST_LETTERS = 16, 5000
_one = threading.Lock()          # two processors: one question at a time is faster than two at once
_big = None


def download():
    """The same files, each checked by its fingerprint."""
    if not embedding.is_ready():
        embedding._download(lambda: None)
    if not classifier.is_ready():
        classifier._run_download()
    if not (embedding.is_ready() and classifier.is_ready()):
        raise RuntimeError("The models did not arrive. Restart the Space.")
    embedding.embed(["جاهز"])
    classifier.classify(["جاهز"], "type")


def checked(texts):
    if not isinstance(texts, list) or not 0 < len(texts) <= MOST_TEXTS or not all(isinstance(t, str) and len(t) <= MOST_LETTERS for t in texts):
        raise gr.Error("Send 1 to 16 passages of up to 5000 letters.")
    return texts


def pack(rows):
    return f"{len(rows)}:{base64.b64encode(np.asarray(rows).astype('<f2').tobytes()).decode()}"


def on_gpu(texts):
    """A whole book is many passages; the free graphics card reads them in a moment."""
    import torch
    from arabic import normalize
    with torch.inference_mode():
        return _big.encode([normalize(t) for t in texts], batch_size=16, normalize_embeddings=True).astype("float32")


if spaces:
    on_gpu = spaces.GPU(duration=10)(on_gpu)


def embed(texts: list[str], many: bool = False) -> str:
    texts = checked(texts)
    if many and _big is not None:
        try:
            return pack(on_gpu(texts))
        except Exception:        # the day's free minutes are used up: the processors do it, more slowly
            pass
    with _one:
        return pack(embedding.embed(texts))


def classify(texts: list[str]) -> str:
    texts = checked(texts)
    with _one:
        return pack(np.hstack([classifier.classify(texts, "type"), classifier.classify(texts, "genre")]))


def try_it(text):
    if len(text.strip()) < 70:
        return {"اكتب فقرة من ٧٠ حرفًا على الأقل": 1.0}
    with _one:
        row = classifier.classify([text[:MOST_LETTERS]], "type")[0]
    return {name: float(s) for name, s in zip(classifier._load()[0]["type"], row)}


with gr.Blocks(title="صدى: النماذج") as demo:
    gr.Markdown("# صدى\nالنموذجان اللذان يستعملهما [صدى](https://echo-mu-beryl.vercel.app) على الهاتف: نموذج البحث بالمعنى، ومصنّف النصوص العربية. لا يُحفظ شيء مما يُرسل.")
    box = gr.Textbox(label="فقرة عربية", lines=5, rtl=True)
    gr.Button("ما نوعها؟").click(try_it, box, gr.Label(label="النوع", num_top_classes=4), api_name=False)
    gr.api(embed, api_name="embed")
    gr.api(classify, api_name="classify")

if __name__ == "__main__":
    download()
    if spaces and os.environ.get("SPACES_ZERO_GPU"):
        try:
            from sentence_transformers import SentenceTransformer
            _big = SentenceTransformer("BAAI/bge-m3", device="cuda", model_kwargs={"torch_dtype": "float16"})
            _big.max_seq_length = 512
        except Exception as e:
            print("The graphics card is not used:", e)
    demo.queue(default_concurrency_limit=2, max_size=60).launch(show_error=False)
