# PyInstaller recipe: pyinstaller installer/EchoHelper.spec
import sys
from PyInstaller.utils.hooks import collect_all

datas, binaries, hiddenimports = [], [], []
for package in ("chromadb", "chromadb_rust_bindings", "onnxruntime", "tokenizers", "docx", "uvicorn", "pdfminer"):
    d, b, h = collect_all(package)
    datas += d; binaries += b; hiddenimports += h

datas += [(f"../language/{name}", "language") for name in ("ar.db", "spelling.db", "ar.aff")]
hiddenimports += ["spylls.hunspell.readers", "spylls.hunspell.readers.file_reader", "spylls.hunspell.algo.lookup", "spylls.hunspell.algo.capitalization", "spylls.hunspell.data.dic"]

a = Analysis(["../echo_app.py"], pathex=[".."], datas=datas, binaries=binaries, hiddenimports=hiddenimports + ["main"],
             excludes=["tkinter", "matplotlib", "torch", "tensorflow", "pytest", "IPython"])
exe = EXE(PYZ(a.pure), a.scripts, [], exclude_binaries=True, name="EchoHelper", icon="echo.icns" if sys.platform == "darwin" else "echo.ico", console=False, upx=False)
files = COLLECT(exe, a.binaries, a.datas, name="EchoHelper", upx=False)
if sys.platform == "darwin":
    import os
    BUNDLE(files, name="Echo.app", icon="echo.icns", bundle_identifier="app.echo.helper", version=os.environ.get("ECHO_VERSION", "0"),
           info_plist={"LSUIElement": True, "CFBundleURLTypes": [{"CFBundleURLName": "Echo helper", "CFBundleURLSchemes": ["echo-helper"]}]})
