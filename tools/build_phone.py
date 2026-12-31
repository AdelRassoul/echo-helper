"""Packs the helper for the phone's browser: python tools/build_phone.py ../echo/public/phone

helper.zip    this program and the Python parts it needs, made for WebAssembly (from PyPI)
language.zip  the words and the dictionary
"""
import hashlib
import io
import json
import re
import subprocess
import sys
import tempfile
import zipfile
from pathlib import Path

HERE = Path(__file__).resolve().parent.parent
OUT = Path(sys.argv[1])
PARTS = ["fastapi==0.169.1", "starlette", "pydantic==2.14.4", "pydantic_core==2.50.5", "annotated_types", "annotated_doc", "typing_extensions", "typing_inspection",
         "anyio", "idna", "python-multipart==0.0.37", "pypdf==7.4.2", "numpy==2.6.0", "spylls==0.1.7", "opentelemetry-api"]
SKIP = re.compile(r"(^|/)(tests?|testing|f2py|distutils|typing/tests|include|_pyinstaller)/|\.(pyi|a|h|c|pxd|pyx|dic|aff)$|/data/examples/")
MODULES = ["analysis", "arabic", "classifier", "database", "embedding", "extract", "history", "kinds", "language", "library", "main", "mywriting", "spelling",
           "suggestions", "transfer", "update", "writing"]

OUT.mkdir(parents=True, exist_ok=True)


def pack(name, files):
    data = io.BytesIO()
    with zipfile.ZipFile(data, "w", zipfile.ZIP_DEFLATED, compresslevel=9) as z:
        for path, content in sorted(files.items()):
            z.writestr(zipfile.ZipInfo(path, (2026, 1, 1, 0, 0, 0)), content, zipfile.ZIP_DEFLATED, 9)
    (OUT / name).write_bytes(data.getvalue())
    print(f"{name}: {len(data.getvalue()) / 1e6:.1f} MB, {len(files)} files")
    return hashlib.sha256(data.getvalue()).hexdigest()[:12]


files = {}
with tempfile.TemporaryDirectory() as folder:
    subprocess.run([sys.executable, "-m", "pip", "download", "-q", "--no-deps", "--only-binary=:all:", "--python-version", "3.14", "--implementation", "cp",
                    "--abi", "cp314", "--abi", "none", "--platform", "pyemscripten_2026_0_wasm32", "--platform", "any", "-d", folder, *PARTS], check=True)
    for wheel in Path(folder).glob("*.whl"):
        with zipfile.ZipFile(wheel) as z:
            files.update({f"pkg/{n}": z.read(n) for n in z.namelist() if not n.endswith("/") and not SKIP.search(n)})
for name in MODULES:
    files[f"app/{name}.py"] = (HERE / f"{name}.py").read_bytes()
files["app/browser.py"] = (HERE / "phone" / "browser.py").read_bytes()
marks = {"helper": pack("helper.zip", files),
         "language": pack("language.zip", {f"app/language/{n}": (HERE / "language" / n).read_bytes() for n in ("ar.db", "spelling.db", "ar.aff")})}
(OUT / "parts.json").write_text(json.dumps(marks) + "\n")
print(marks)
