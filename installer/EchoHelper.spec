# PyInstaller recipe: pyinstaller installer/EchoHelper.spec
from PyInstaller.utils.hooks import collect_all

datas, binaries, hiddenimports = [], [], []
for package in ("chromadb", "chromadb_rust_bindings", "onnxruntime", "tokenizers", "docx", "uvicorn"):
    d, b, h = collect_all(package)
    datas += d; binaries += b; hiddenimports += h

datas += [("../language/ar.db", "language")]

a = Analysis(["../echo_app.py"], pathex=[".."], datas=datas, binaries=binaries, hiddenimports=hiddenimports + ["main"],
             excludes=["tkinter", "matplotlib", "torch", "tensorflow", "pytest", "IPython"])
exe = EXE(PYZ(a.pure), a.scripts, [], exclude_binaries=True, name="EchoHelper", icon="echo.ico", console=False, upx=False)
COLLECT(exe, a.binaries, a.datas, name="EchoHelper", upx=False)
