"""Turn uploaded files into plain text."""
import io
import os

ALLOWED_EXTENSIONS = {
    ".pdf", ".docx", ".pptx", ".xlsx", ".odt", ".odp",
    ".csv", ".html", ".htm", ".rtf", ".txt", ".md",
}
# Shown in the upload dialogs and error messages
ACCEPT_ATTR = ",".join(sorted(ALLOWED_EXTENSIONS))
FRIENDLY_TYPES = "PDF, Word, PowerPoint, Excel, OpenDocument, CSV, HTML, RTF or text"
OLD_FORMATS = {".doc": ".docx", ".ppt": ".pptx", ".xls": ".xlsx"}
MAX_UPLOAD_BYTES = 15 * 1024 * 1024
MAX_TEXT_CHARS = 200_000


class ParseError(Exception):
    pass


def extension_ok(filename):
    return os.path.splitext(filename or "")[1].lower() in ALLOWED_EXTENSIONS


def unsupported_message(filename):
    ext = os.path.splitext(filename or "")[1].lower()
    if ext in OLD_FORMATS:
        return (f"Old {ext} files can't be read. Open it and save it as {OLD_FORMATS[ext]} "
                "(or export a PDF), then upload that.")
    return f"That file type isn't supported. Please upload {FRIENDLY_TYPES}."


def extract_text(filename, data):
    """Return plain text from any supported upload."""
    ext = os.path.splitext(filename or "")[1].lower()
    if ext not in ALLOWED_EXTENSIONS:
        raise ParseError(unsupported_message(filename))
    if len(data) > MAX_UPLOAD_BYTES:
        raise ParseError("That file is over 15 MB. Please upload a smaller one.")
    _check_archive(ext, data)
    try:
        reader = _READERS.get(ext)
        text = reader(data) if reader else _decode(data)
    except ParseError:
        raise
    except Exception as exc:  # corrupt or password-protected files
        raise ParseError(f"Could not read that file: {exc}") from exc
    text = text.replace("\x00", "").strip()
    if not text:
        raise ParseError(
            "No text found in that file. If it is a scan, run it through OCR first or paste the text into a .txt file."
        )
    return text[:MAX_TEXT_CHARS]


ZIP_BASED = {".docx", ".pptx", ".xlsx", ".odt", ".odp"}
MAX_UNZIPPED_BYTES = 100 * 1024 * 1024   # a small file can hide a huge one inside ("zip bomb")
MAX_ZIP_ENTRIES = 2000
MAX_PDF_PAGES = 600


def _check_archive(ext, data):
    """Refuse Office/OpenDocument files whose contents unpack to something enormous."""
    if ext not in ZIP_BASED:
        return
    import zipfile

    try:
        with zipfile.ZipFile(io.BytesIO(data)) as zf:
            infos = zf.infolist()
    except zipfile.BadZipFile as exc:
        raise ParseError("That file looks damaged or is not a real document.") from exc
    if len(infos) > MAX_ZIP_ENTRIES or sum(i.file_size for i in infos) > MAX_UNZIPPED_BYTES:
        raise ParseError("That file is unusually large once opened, so Sylla-bot will not read it.")


def _pdf_text(data):
    from pypdf import PdfReader

    reader = PdfReader(io.BytesIO(data))
    if reader.is_encrypted:
        raise ParseError("That PDF is password protected.")
    if len(reader.pages) > MAX_PDF_PAGES:
        raise ParseError(f"That PDF has more than {MAX_PDF_PAGES} pages. Upload the part you need.")
    return "\n".join((page.extract_text() or "") for page in reader.pages)


def _docx_text(data):
    import docx

    document = docx.Document(io.BytesIO(data))
    lines = [p.text for p in document.paragraphs]
    for table in document.tables:
        for row in table.rows:
            lines.append(" | ".join(cell.text.strip() for cell in row.cells))
    return "\n".join(lines)


def _decode(data):
    for enc in ("utf-8-sig", "utf-16"):
        try:
            return data.decode(enc)
        except UnicodeError:
            continue
    return data.decode("latin-1", errors="replace")


def _pptx_text(data):
    from pptx import Presentation

    deck = Presentation(io.BytesIO(data))
    out = []
    for number, slide in enumerate(deck.slides, 1):
        out.append(f"--- Slide {number} ---")
        for shape in slide.shapes:
            out.extend(_shape_lines(shape))
        if slide.has_notes_slide:
            notes = slide.notes_slide.notes_text_frame.text.strip()
            if notes:
                out.append("Notes: " + notes)
    return "\n".join(out)


def _shape_lines(shape):
    lines = []
    if getattr(shape, "has_text_frame", False) and shape.has_text_frame:
        lines.append(shape.text_frame.text)
    if getattr(shape, "has_table", False) and shape.has_table:
        for row in shape.table.rows:
            lines.append(" | ".join(cell.text.strip() for cell in row.cells))
    if shape.shape_type == 6:  # grouped shapes
        for inner in shape.shapes:
            lines.extend(_shape_lines(inner))
    return [line for line in lines if line.strip()]


def _xlsx_text(data):
    import openpyxl

    book = openpyxl.load_workbook(io.BytesIO(data), read_only=True, data_only=True)
    out = []
    for sheet in book.worksheets:
        out.append(f"--- Sheet: {sheet.title} ---")
        for row in sheet.iter_rows(values_only=True):
            cells = ["" if c is None else str(c) for c in row]
            if any(c.strip() for c in cells):
                out.append(" | ".join(cells).rstrip(" |"))
    return "\n".join(out)


def _csv_text(data):
    import csv

    rows = csv.reader(io.StringIO(_decode(data)))
    return "\n".join(" | ".join(cell.strip() for cell in row) for row in rows if any(row))


def _html_text(data):
    from html.parser import HTMLParser

    class Strip(HTMLParser):
        def __init__(self):
            super().__init__()
            self.parts, self.skip = [], 0

        def handle_starttag(self, tag, attrs):
            if tag in ("script", "style"):
                self.skip += 1
            elif tag in ("br", "p", "div", "li", "tr", "h1", "h2", "h3", "h4"):
                self.parts.append("\n")

        def handle_endtag(self, tag):
            if tag in ("script", "style") and self.skip:
                self.skip -= 1

        def handle_data(self, text):
            if not self.skip:
                self.parts.append(text)

    parser = Strip()
    parser.feed(_decode(data))
    lines = (" ".join(line.split()) for line in "".join(parser.parts).splitlines())
    return "\n".join(line for line in lines if line)


def _rtf_text(data):
    import re

    text = _decode(data)
    text = re.sub(r"\\'([0-9a-fA-F]{2})", lambda m: bytes.fromhex(m.group(1)).decode("cp1252", "replace"), text)
    text = re.sub(r"\\(par|line|tab)\b ?", lambda m: "\t" if m.group(1) == "tab" else "\n", text)
    text = re.sub(r"\{\\\*[^{}]*\}", "", text)
    text = re.sub(r"\\[a-zA-Z]+-?\d* ?", "", text)
    return text.replace("{", "").replace("}", "").replace("\\", "")


def _odf_text(data):
    from odf import teletype
    from odf.opendocument import load
    from odf import text as odf_text

    doc = load(io.BytesIO(data))
    lines = []
    for node in doc.getElementsByType(odf_text.P) + doc.getElementsByType(odf_text.H):
        line = teletype.extractText(node).strip()
        if line:
            lines.append(line)
    return "\n".join(lines)


_READERS = {
    ".pdf": _pdf_text,
    ".docx": _docx_text,
    ".pptx": _pptx_text,
    ".xlsx": _xlsx_text,
    ".odt": _odf_text,
    ".odp": _odf_text,
    ".csv": _csv_text,
    ".html": _html_text,
    ".htm": _html_text,
    ".rtf": _rtf_text,
}
