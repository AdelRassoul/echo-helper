"""Turns the two trained AraBERT models into the small files the helper uses. No PyTorch needed.

    pip install onnx onnxruntime tokenizers numpy
    python tools/convert_classifier.py <type model> <genre model> <output folder>

Each model is the folder saved by the training notebook, or its zip from Google Drive.
Writes type.onnx and genre.onnx (8-bit), tokenizer.json and labels.json, and also
checks the 8-bit models against the originals.
"""
import json
import struct
import sys
import tempfile
import zipfile
from pathlib import Path

import numpy as np
import onnx
from onnx import TensorProto as T
from onnx import helper as h
from onnx import numpy_helper as nh


class Source:
    """A model folder or its zip."""
    def __init__(self, path):
        self.path = Path(path)
        self.zip = zipfile.ZipFile(path) if self.path.suffix == ".zip" else None

    def open(self, name):
        if not self.zip:
            return open(self.path / name, "rb")
        return self.zip.open(next(n for n in self.zip.namelist() if n.rsplit("/", 1)[-1] == name))

    def json(self, name):
        with self.open(name) as f:
            return json.load(f)

    def weights(self):
        with self.open("model.safetensors") as f:
            size = struct.unpack("<Q", f.read(8))[0]
            header = json.loads(f.read(size))
            header.pop("__metadata__", None)
            for name, t in sorted(header.items(), key=lambda x: x[1]["data_offsets"][0]):
                raw = f.read(t["data_offsets"][1] - t["data_offsets"][0])
                if t["dtype"] == "F32":
                    yield name, np.frombuffer(raw, "<f4").reshape(t["shape"])


LIMIT = 64   # 7 of the 8 bits: older processors overflow with the full range


def shrink(matrix, axis):
    """Whole numbers from -64 to 64, and one scale per row or column."""
    scale = np.maximum(np.abs(matrix).max(axis=axis, keepdims=True), 1e-12) / LIMIT
    return np.round(matrix / scale).astype(np.int8), scale.astype(np.float32)


def build(source, target, small=True):
    """BertForSequenceClassification, written out operation by operation. The weights are
    read one at a time, so this needs little memory. small=False keeps the full weights,
    to compare with."""
    config = source.json("config.json")
    assert config["model_type"] == "bert" and config["hidden_act"] == "gelu"
    heads, hidden = config["num_attention_heads"], config["hidden_size"]
    head = hidden // heads
    nodes, tensors, roles = [], [], {}
    big = open(str(target) + ".data", "wb") if not small else None

    def keep(name, value):
        if big and value.nbytes > 1000:
            t = onnx.TensorProto(name=name, data_type=T.FLOAT, dims=value.shape, data_location=onnx.TensorProto.EXTERNAL)
            for k, v in (("location", Path(big.name).name), ("offset", str(big.tell())), ("length", str(value.nbytes))):
                t.external_data.add(key=k, value=v)
            big.write(value.tobytes())
            tensors.append(t)
        else:
            tensors.append(nh.from_array(value, name))

    def op(kind, inputs, out, **attrs):
        nodes.append(h.make_node(kind, inputs, [out], name=out, **attrs))
        return out

    def weight(name, role="plain"):
        roles[name] = role
        return name

    def const(name, value, kind=np.int64):
        tensors.append(nh.from_array(np.array(value, dtype=kind), name))
        return name

    def dense(x, name, out):
        w = weight(name + ".weight", "matrix")
        if small:
            nodes.append(h.make_node("DynamicQuantizeLinear", [x], [out + "/q", out + "/q_scale", out + "/q_zero"], name=out + "/q"))
            y = op("Cast", [op("MatMulInteger", [out + "/q", w, out + "/q_zero"], out + "/int")], out + "/float", to=T.FLOAT)
            y = op("Mul", [y, op("Mul", [out + "/q_scale", w + "/scale"], out + "/scale")], out + "/mul")
        else:
            y = op("MatMul", [x, w], out + "/mul")
        return op("Add", [y, weight(name + ".bias")], out)

    def lookup(name, out):
        w = weight(name, "table")
        if not small:
            return op("Gather", [w, "input_ids"], out, axis=0)
        y = op("Cast", [op("Gather", [w, "input_ids"], out + "/int", axis=0)], out + "/float", to=T.FLOAT)
        return op("Mul", [y, op("Gather", [w + "/scale", "input_ids"], out + "/scale", axis=0)], out)

    def norm(x, name, out):
        nodes.append(h.make_node("LayerNormalization", [x, weight(name + ".weight"), weight(name + ".bias")], [out], name=out, axis=-1, epsilon=config["layer_norm_eps"]))
        return out

    const("split", [0, 0, heads, head]); const("join", [0, 0, hidden]); const("axes12", [1, 2])
    const("scale", np.sqrt(head), np.float32); const("one", 1, np.float32); const("half", 0.5, np.float32)
    const("root2", np.sqrt(2), np.float32); const("low", -1e9, np.float32); const("zero", 0); const("from0", [0])

    # embeddings (the text is a single segment, so segment 0 everywhere)
    length = op("Shape", ["input_ids"], "length", start=1, end=2)
    x = lookup("embeddings.word_embeddings.weight", "words")
    x = op("Add", [x, op("Slice", [weight("embeddings.position_embeddings.weight"), "from0", length], "places")], "with_places")
    x = op("Add", [x, op("Gather", [weight("embeddings.token_type_embeddings.weight"), "zero"], "segment", axis=0)], "with_segment")
    x = norm(x, "embeddings.LayerNorm", "embedded")
    mask = op("Unsqueeze", [op("Cast", ["attention_mask"], "mask_f", to=T.FLOAT), "axes12"], "mask_4d")
    mask = op("Mul", [op("Sub", ["one", mask], "mask_inverse"), "low"], "mask_add")

    for i in range(config["num_hidden_layers"]):
        w, p = f"encoder.layer.{i}.", f"layer{i}/"

        def split(name, perm):
            y = dense(x, w + "attention.self." + name, p + name)
            return op("Transpose", [op("Reshape", [y, "split"], p + name + "/split")], p + name + "/heads", perm=perm)

        scores = op("MatMul", [split("query", [0, 2, 1, 3]), split("key", [0, 2, 3, 1])], p + "scores")
        scores = op("Add", [op("Div", [scores, "scale"], p + "scaled"), mask], p + "masked")
        y = op("MatMul", [op("Softmax", [scores], p + "attention", axis=-1), split("value", [0, 2, 1, 3])], p + "context")
        y = op("Reshape", [op("Transpose", [y], p + "context/back", perm=[0, 2, 1, 3]), "join"], p + "context/join")
        y = dense(y, w + "attention.output.dense", p + "attention_out")
        x = norm(op("Add", [y, x], p + "attention_sum"), w + "attention.output.LayerNorm", p + "attention_norm")
        y = dense(x, w + "intermediate.dense", p + "wide")
        erf = op("Add", [op("Erf", [op("Div", [y, "root2"], p + "gelu/in")], p + "gelu/erf"), "one"], p + "gelu/one")
        y = op("Mul", [op("Mul", [y, erf], p + "gelu/mul"), "half"], p + "gelu")
        y = dense(y, w + "output.dense", p + "narrow")
        x = norm(op("Add", [y, x], p + "sum"), w + "output.LayerNorm", p + "out")

    pooled = op("Tanh", [dense(op("Gather", [x, "zero"], "cls", axis=1), "pooler.dense", "pooler")], "pooled")
    nodes.append(h.make_node("Identity", [dense(pooled, "classifier", "class")], ["logits"], name="logits"))

    for full_name, w in source.weights():
        name = full_name.removeprefix("bert.")
        if name.endswith("position_ids"):
            continue
        role = roles.pop(name)   # an unknown weight stops here
        if role == "matrix":
            w = np.ascontiguousarray(w.T)
        if small and role != "plain":
            w, scale = shrink(w, 0 if role == "matrix" else 1)
            keep(name + "/scale", scale.ravel() if role == "matrix" else scale)
        keep(name, w)
    assert not roles, f"weights not found: {list(roles)}"
    if big:
        big.close()
    graph = h.make_graph(
        nodes, "classifier",
        [h.make_tensor_value_info(n, T.INT64, ["batch", "length"]) for n in ("input_ids", "attention_mask")],
        [h.make_tensor_value_info("logits", T.FLOAT, ["batch", len(config["id2label"])])],
        tensors)
    model = h.make_model(graph, opset_imports=[h.make_opsetid("", 17)])
    model.ir_version = 8
    onnx.save(model, str(target))
    return [config["id2label"][str(i)] for i in range(len(config["id2label"]))]


SAMPLES = [
    "يا ليل الصب متى غده أقيام الساعة موعده رقد السمار فأرقه أسف للبين يردده",
    "أعلنت وزارة الاقتصاد اليوم ارتفاع أسعار القمح بنسبة خمسة في المئة خلال الشهر الماضي .",
    "دخل المحقق الغرفة بهدوء ، ونظر إلى النافذة المكسورة ، ثم انحنى يلتقط زرا صغيرا من السجادة .",
    "ولدت في قرية صغيرة على سفح الجبل ، وكان أبي معلما في مدرستها الوحيدة .",
    "وقد أجمع الفقهاء على أن الصلاة لا تسقط عن المكلف ما دام عقله ثابتا .",
    "سعاد : لماذا تأخرت ؟ كريم : كان الطريق مزدحما . ( يجلس على الكرسي ) سعاد : أنت لا تتغير أبدا .",
]


def main():
    if len(sys.argv) != 4:
        sys.exit(__doc__)
    import onnxruntime
    from tokenizers import Tokenizer
    out = Path(sys.argv[3])
    out.mkdir(parents=True, exist_ok=True)
    labels, tokenizers = {}, []
    for name, path in (("type", sys.argv[1]), ("genre", sys.argv[2])):
        source = Source(path)
        with tempfile.TemporaryDirectory() as tmp:
            full = Path(tmp) / "full.onnx"
            labels[name] = build(source, full, small=False)
            build(source, out / f"{name}.onnx")
            with source.open("tokenizer.json") as f:
                tokenizers.append(f.read())
            tokenizer = Tokenizer.from_str(tokenizers[-1].decode("utf-8"))
            answers = []
            for model in (full, out / f"{name}.onnx"):
                options = onnxruntime.SessionOptions()
                if model == full:   # half a gigabyte: read it from the disk as it is, slower but light
                    options.graph_optimization_level = onnxruntime.GraphOptimizationLevel.ORT_DISABLE_ALL
                    options.enable_cpu_mem_arena = False
                    options.add_session_config_entry("session.disable_prepacking", "1")
                session = onnxruntime.InferenceSession(str(model), options, providers=["CPUExecutionProvider"])
                rows = []
                for text in SAMPLES:
                    e = tokenizer.encode(text)
                    rows.append(session.run(None, {"input_ids": np.array([e.ids]), "attention_mask": np.ones((1, len(e.ids)), dtype=np.int64)})[0][0])
                answers.append(1 / (1 + np.exp(-np.array(rows))) if name == "genre" else np.exp(rows) / np.exp(rows).sum(1, keepdims=True))
                del session
        print(f"\n{name}: {(out / f'{name}.onnx').stat().st_size / 1e6:.0f} MB, largest change in any score {np.abs(answers[0] - answers[1]).max():.3f}")
        for text, a, b in zip(SAMPLES, *answers):
            print(f"  {labels[name][a.argmax()]} {a.max():.2f} -> {labels[name][b.argmax()]} {b.max():.2f}   {text[:45]}", flush=True)
    assert tokenizers[0] == tokenizers[1], "the two models use different tokenizers"
    (out / "tokenizer.json").write_bytes(tokenizers[0])
    genre = Source(sys.argv[2]).json("genre_config.json")
    assert genre["labels"] == labels["genre"]
    (out / "labels.json").write_text(json.dumps({**labels, "max_chars": genre["max_chars"], "max_len": genre["max_len"], "min_chunks": genre["min_chunks"],
                                                 "genre_threshold": genre["book_threshold"]}, ensure_ascii=False, indent=1), encoding="utf-8")
    print(f"\nDone: {out}")


if __name__ == "__main__":
    main()
