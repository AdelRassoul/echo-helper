"""Turns a book file into plain paragraphs, then into passages for search."""
import re
import unicodedata
import zipfile
from html.parser import HTMLParser
from pathlib import Path
from urllib.parse import unquote
from xml.etree import ElementTree

TARGET_CHARS = 600   # same size the classifier was trained on
MAX_CHARS = 900
MIN_LETTERS = 80     # less than this in a whole book means there is no usable text
MAX_UNPACKED = 300 * 1024 * 1024

HEADING = re.compile(r"^(?:الفصل|الباب|الجزء|القسم|المقدمة|مقدمة|الخاتمة|خاتمة|تمهيد|فصل|باب)(?:\s|:|$)")
SENTENCE_END = re.compile(r"(?<=[.!?؟؛…])\s+")


class ExtractError(Exception):
    def __init__(self, code, message):
        super().__init__(message)
        self.code = code


def clean(text):
    """NFKC turns the joined letter shapes many PDFs store back into letters."""
    text = unicodedata.normalize("NFKC", text).replace("\x00", "")
    text = re.sub(r"[\u200b\u200e\u200f\u202a-\u202e\u2066-\u2069\ufeff\u00ad]", "", text)
    return re.sub(r"[^\S\n]+", " ", text).strip()


def is_heading(line):
    return len(line) <= 60 and bool(HEADING.match(line)) and not line.endswith((".", "،"))


# ---------- readers: each returns [(chapter or None, paragraph)] ----------

def _from_lines(paragraphs):
    chapter, out = None, []
    for p in paragraphs:
        p = clean(p)
        if not p:
            continue
        if is_heading(p):
            chapter = p
        out.append((chapter, p))
    return out


def read_text(path):
    raw = Path(path).read_bytes()
    if raw.startswith((b"\xff\xfe", b"\xfe\xff")):
        text = raw.decode("utf-16", errors="replace")
    else:
        try:
            text = raw.decode("utf-8-sig")
        except UnicodeDecodeError:
            text = raw.decode("cp1256", errors="replace")  # old Arabic Windows files
    return _from_lines(text.replace("\r\n", "\n").replace("\r", "\n").split("\n"))


def _check_zip(path):
    try:
        with zipfile.ZipFile(path) as z:
            if sum(i.file_size for i in z.infolist()) > MAX_UNPACKED:
                raise ExtractError("payload_too_large", "The file unpacks to too much data")
    except zipfile.BadZipFile:
        raise ExtractError("unsupported_file_type", "The file is damaged or not what its name says")


def read_docx(path):
    from docx import Document
    from docx.table import Table
    _check_zip(path)
    try:
        doc = Document(str(path))
    except Exception:
        raise ExtractError("unsupported_file_type", "The Word file could not be opened")
    chapter, out = None, []
    for block in doc.iter_inner_content():
        if isinstance(block, Table):
            texts = [(None, " | ".join(dict.fromkeys(clean(c.text) for c in row.cells if c.text.strip()))) for row in block.rows]
        else:
            style = (block.style.style_id if block.style is not None else "") or ""
            texts = [(style, clean(block.text))]
        for style, text in texts:
            if not text:
                continue
            if (style and style.lower().startswith(("heading", "title"))) or is_heading(text):
                chapter = text[:200]
            out.append((chapter, text))
    return out


def read_pdf(path):
    from pypdf import PdfReader
    try:
        reader = PdfReader(str(path))
        if reader.is_encrypted and not reader.decrypt(""):
            raise ExtractError("file_locked", "The PDF is protected with a password")
        pages = [[clean(l) for l in (p.extract_text() or "").split("\n")] for p in reader.pages]
    except ExtractError:
        raise
    except Exception:
        raise ExtractError("unsupported_file_type", "The PDF could not be read")
    pages = [[l for l in lines if l] for lines in pages]

    # Running headers and footers repeat on many pages; page numbers are bare digits.
    key = lambda l: re.sub(r"\d+", "#", l)
    edges = {}
    for lines in pages:
        for l in {key(x) for x in lines[:1] + lines[-1:]}:
            edges[l] = edges.get(l, 0) + 1
    repeated = {l for l, n in edges.items() if n >= max(4, len(pages) * 0.3)}

    chapter, out, buffer = None, [], ""
    def flush():
        nonlocal buffer
        if buffer:
            out.append((chapter, buffer))
            buffer = ""
    for lines in pages:
        width = max((len(l) for l in lines), default=0)
        for i, line in enumerate(lines):
            if re.fullmatch(r"[\W\d_]+", line) or (i in (0, len(lines) - 1) and key(line) in repeated):
                continue
            if is_heading(line):
                flush()
                chapter = line
                out.append((chapter, line))
                continue
            buffer = f"{buffer} {line}".strip()
            if re.search(r"[.!?؟»\":]$", line) and len(line) < width * 0.85 or len(buffer) > MAX_CHARS * 2:
                flush()
    flush()
    return out


class _Html(HTMLParser):
    BLOCKS = {"p", "div", "li", "br", "h1", "h2", "h3", "h4", "h5", "h6", "blockquote", "tr", "section"}

    def __init__(self):
        super().__init__()
        self.blocks, self.current, self.heading, self.skip = [], "", False, 0

    def flush(self):
        text = clean(self.current.replace("\n", " "))
        if text:
            self.blocks.append((self.heading, text))
        self.current = ""

    def handle_starttag(self, tag, attrs):
        if tag in ("script", "style", "head"):
            self.skip += 1
        if tag in self.BLOCKS:
            self.flush()
            self.heading = tag in ("h1", "h2", "h3")

    def handle_endtag(self, tag):
        if tag in ("script", "style", "head"):
            self.skip = max(0, self.skip - 1)
        if tag in self.BLOCKS:
            self.flush()
            self.heading = False

    def handle_data(self, data):
        if not self.skip:
            self.current += data


def _epub_package(z):
    ns = {"c": "urn:oasis:names:tc:opendocument:xmlns:container", "o": "http://www.idpf.org/2007/opf"}
    root = ElementTree.fromstring(z.read("META-INF/container.xml"))
    opf_path = root.find(".//c:rootfile", ns).get("full-path")
    return opf_path, ElementTree.fromstring(z.read(opf_path)), ns


def read_epub(path):
    _check_zip(path)
    chapter, out = None, []
    try:
        with zipfile.ZipFile(path) as z:
            opf_path, opf, ns = _epub_package(z)
            base = opf_path.rpartition("/")[0]
            items = {i.get("id"): i.get("href") for i in opf.findall(".//o:manifest/o:item", ns)}
            names = set(z.namelist())
            for ref in opf.findall(".//o:spine/o:itemref", ns):
                href = unquote((items.get(ref.get("idref")) or "").split("#")[0])
                name = f"{base}/{href}" if base else href
                if not href or name not in names:
                    continue
                parser = _Html()
                parser.feed(z.read(name).decode("utf-8", errors="replace"))
                parser.flush()
                for heading, text in parser.blocks:
                    if heading or is_heading(text):
                        chapter = text[:200]
                    out.append((chapter, text))
    except ExtractError:
        raise
    except Exception:
        raise ExtractError("unsupported_file_type", "The EPUB could not be read")
    return out


READERS = {"txt": read_text, "md": read_text, "docx": read_docx, "pdf": read_pdf, "epub": read_epub}


def looks_like(path, kind):
    """Checks the first bytes, so a renamed file is refused right away."""
    with open(path, "rb") as f:
        head = f.read(1024)
    if kind == "pdf":
        return b"%PDF" in head
    if kind in ("docx", "epub"):
        return head.startswith(b"PK\x03\x04")
    return not head.startswith((b"%PDF", b"PK\x03\x04", b"\x89PNG", b"\xd0\xcf\x11\xe0", b"MZ"))


def epub_metadata(path):
    try:
        with zipfile.ZipFile(path) as z:
            _, opf, _ = _epub_package(z)
        dc = "{http://purl.org/dc/elements/1.1/}"
        get = lambda tag: clean(opf.findtext(f".//{dc}{tag}") or "")[:200] or None
        return get("title"), get("creator")
    except Exception:
        return None, None


def read_book(path, kind):
    paragraphs = READERS[kind](path)
    letters = sum(ch.isalpha() for _, p in paragraphs for ch in p)
    if letters < MIN_LETTERS:
        if kind == "pdf":
            raise ExtractError("no_text", "The PDF has no selectable text. It is probably scanned.")
        raise ExtractError("no_text", "The file has no text")
    return paragraphs


# ---------- passages ----------

def _split_long(paragraph):
    if len(paragraph) <= MAX_CHARS:
        return [paragraph]
    out, buffer = [], ""
    for sentence in SENTENCE_END.split(paragraph):
        while len(sentence) > MAX_CHARS:
            cut = sentence.rfind(" ", 0, TARGET_CHARS)
            cut = cut if cut > 0 else TARGET_CHARS
            if buffer:
                out.append(buffer)
                buffer = ""
            out.append(sentence[:cut].strip())
            sentence = sentence[cut:].strip()
        if buffer and len(buffer) + len(sentence) + 1 > TARGET_CHARS:
            out.append(buffer)
            buffer = sentence
        else:
            buffer = f"{buffer} {sentence}".strip()
    if buffer:
        out.append(buffer)
    return out


def make_passages(paragraphs):
    """[(chapter, text)] of about TARGET_CHARS, never crossing a chapter."""
    out, chapter, buffer = [], None, ""
    for para_chapter, paragraph in paragraphs:
        if para_chapter != chapter and buffer:
            out.append((chapter, buffer))
            buffer = ""
        chapter = para_chapter
        for piece in _split_long(paragraph):
            if buffer and len(buffer) + len(piece) + 1 > MAX_CHARS:
                out.append((chapter, buffer))
                buffer = ""
            buffer = f"{buffer}\n{piece}" if buffer else piece
            if len(buffer) >= TARGET_CHARS:
                out.append((chapter, buffer))
                buffer = ""
    if buffer:
        out.append((chapter, buffer))
    return out
