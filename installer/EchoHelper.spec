# PyInstaller recipe: pyinstaller installer/EchoHelper.spec
from PyInstaller.utils.hooks import collect_all

datas, binaries, hiddenimports = [], [], []
for package in ("chromadb", "chromadb_rust_bindings", "onnxruntime", "tokenizers", "docx", "uvicorn", "pdfminer"):
    d, b, h = collect_all(package)
    datas += d; binaries += b; hiddenimports += h

datas += [(f"../language/{name}", "language") for name in ("ar.db", "spelling.db", "ar.aff")]
hiddenimports += ["spylls.hunspell.readers", "spylls.hunspell.readers.file_reader", "spylls.hunspell.algo.lookup", "spylls.hunspell.algo.capitalization", "spylls.hunspell.data.dic"]

a = Analysis(["../echo_app.py"], pathex=[".."], datas=datas, binaries=binaries, hiddenimports=hiddenimports + ["main"],
             excludes=["tkinter", "matplotlib", "torch", "tensorflow", "pytest", "IPython"])
exe = EXE(PYZ(a.pure), a.scripts, [], exclude_binaries=True, name="EchoHelper", icon="echo.ico", console=False, upx=False)
COLLECT(exe, a.binaries, a.datas, name="EchoHelper", upx=False)
