"""Echo's helper as a program for Windows, Mac and Linux: no window, an icon near the clock
(not on Linux, where most desktops have no place for one), and one copy at a time.

    EchoHelper.exe                 starts the helper (or finds it running) and opens Echo
    EchoHelper.exe --background    starts it quietly, as Windows does at sign-in
    EchoHelper.exe --self-test     checks that every part is inside the program, then exits
"""
import os
import socket
import sys
import threading
import webbrowser

SITE = "https://echo-mu-beryl.vercel.app"
HOST, PORT = "127.0.0.1", 8731


def claim_port():
    """The address doubles as the lock: two helpers on one folder would damage the library.
    It is taken before the database is opened, and Windows frees it even after a crash."""
    s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        if sys.platform == "win32":
            s.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        else:
            s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        s.bind((HOST, PORT))
        s.listen(128)
        return s
    except OSError:
        s.close()
        return None


def make_server(**options):
    import uvicorn
    import main
    return uvicorn.Server(uvicorn.Config(main.app, host=HOST, port=PORT, **options))


def serve_here():
    """python main.py: the same helper in a terminal, for development."""
    port = claim_port()
    if not port:
        sys.exit("The helper is already running.")
    make_server().run(sockets=[port])


def log_to_file():
    """A program without a window has nowhere to print."""
    from database import ECHO_DIR
    ECHO_DIR.mkdir(parents=True, exist_ok=True)
    path = ECHO_DIR / "helper.log"
    if path.exists() and path.stat().st_size > 2_000_000:
        os.replace(path, path.with_suffix(".old.log"))
    sys.stdout = sys.stderr = open(path, "a", encoding="utf-8", buffering=1)


def picture(size=64):
    """The icon: a point and its echoes."""
    from PIL import Image, ImageDraw
    big = size * 4
    image = Image.new("RGBA", (big, big), (0, 0, 0, 0))
    draw = ImageDraw.Draw(image)
    draw.rounded_rectangle((0, 0, big - 1, big - 1), radius=big // 4, fill=(23, 24, 27, 255))
    x, y = big * 0.70, big / 2
    draw.ellipse((x - big * .07, y - big * .07, x + big * .07, y + big * .07), fill=(242, 243, 238, 255))
    for r, shade in ((.20, 255), (.33, 190), (.46, 120)):
        draw.arc((x - big * r, y - big * r, x + big * r, y + big * r), 125, 235, fill=(242, 243, 238, shade), width=max(1, big // 16))
    return image.resize((size, size), Image.LANCZOS)


def self_test():
    """Uses each part that is easy to leave out when the program is packed."""
    import tempfile
    os.environ["ECHO_DATA_DIR"] = tempfile.mkdtemp(prefix="echo-self-test-")
    import numpy as np
    import onnxruntime
    if sys.platform != "linux":
        import pystray  # noqa: F401
    import tokenizers
    from docx import Document
    from lxml import etree
    import pypdf
    import main  # noqa: F401
    import vectors
    main.get_db_connection().close()
    if hasattr(main, "init_db"):
        main.init_db()
    v = np.eye(1, vectors.embedding.DIM, dtype=np.float32)
    vectors.add(1, 1, [1], v)
    assert vectors.search(1, v, 1)[0][0] == 1
    etree.fromstring("<a/>"), Document(), tokenizers.Tokenizer, pypdf.PdfReader, picture()
    assert "CPUExecutionProvider" in onnxruntime.get_available_providers()
    import language
    assert "المدينة" in language.suggest("المد", [])
    import spelling
    assert spelling.corrections("المدينه")[0] == "المدينة" and spelling.is_right("المدينة") and not spelling.is_right("لاكن")
    print("self-test passed")


def open_folder(path):
    if sys.platform == "win32":
        os.startfile(path)
    else:
        import subprocess
        subprocess.Popen(["open", str(path)])


def run():
    if "--self-test" in sys.argv:
        self_test()
        return
    quiet = "--background" in sys.argv
    port = claim_port()
    if not port:                      # already running: this start only opens Echo
        if not quiet:
            webbrowser.open(SITE)
        return
    log_to_file()
    server = make_server(log_level="info", use_colors=False, access_log=False)
    if sys.platform == "linux":
        if not quiet:
            threading.Timer(2, webbrowser.open, [SITE]).start()
        server.run(sockets=[port])
        return
    worker = threading.Thread(target=server.run, kwargs={"sockets": [port]}, name="server")
    worker.start()
    if not quiet:
        webbrowser.open(SITE)

    import pystray
    from database import ECHO_DIR

    def stop(icon, _):
        server.should_exit = True
        icon.stop()

    pystray.Icon("Echo", picture(), "صدى", pystray.Menu(
        pystray.MenuItem("افتح صدى", lambda: webbrowser.open(SITE), default=True),
        pystray.MenuItem("افتح مجلد عملي", lambda: open_folder(ECHO_DIR)),
        pystray.Menu.SEPARATOR,
        pystray.MenuItem("أوقف المساعد", stop))).run()
    server.should_exit = True
    worker.join(timeout=20)


if __name__ == "__main__":
    run()
