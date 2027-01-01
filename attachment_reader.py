import base64
import html
import importlib
import logging
import re
import threading
from html.parser import HTMLParser
from pathlib import Path

from docx import Document
from pypdf import PdfReader

from config import OCR_ENABLED, OCR_MAX_PAGES, SCAN_VISION_PAGES
from file_service import BASE_DIR, get_stored_file

logger = logging.getLogger(__name__)


MAX_FILES_PER_MESSAGE = 10
MAX_TEXT_PER_FILE = 30000
MAX_TOTAL_TEXT = 80000
MAX_IMAGE_SIZE = 8 * 1024 * 1024

# Reading limits for large documents.
MAX_PDF_PAGES = 300
MAX_SHEETS = 20
MAX_SHEET_ROWS = 500
MAX_SHEET_COLUMNS = 40

# A PDF page with less selectable text than this is treated as scanned.
MIN_PAGE_TEXT_CHARS = 30

# Pictures of pages are sent at this size when the AI reads them itself.
VISION_PAGE_MAX_SIDE = 1600
OCR_PAGE_MAX_SIDE = 2200

OCR_CACHE_DIR = BASE_DIR / "ocr_cache"

# Photos and screenshots: the AI looks at these directly.
IMAGE_TYPES = {
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".webp": "image/webp",
    ".gif": "image/gif"
}

# Scanner output: every page is a picture of a page, so Aethery reads
# these with text recognition (OCR) like a scanned PDF.
SCAN_IMAGE_EXTENSIONS = {".tif", ".tiff", ".bmp"}

TEXT_EXTENSIONS = {
    ".txt", ".md", ".csv", ".tsv", ".json", ".xml", ".log",
    ".yaml", ".yml", ".ini", ".toml", ".sql",
    ".py", ".js", ".ts", ".css",
}

HTML_EXTENSIONS = {".html", ".htm"}


# --------------------------------------------------
# OPTIONAL LIBRARIES
# --------------------------------------------------

def _load_pymupdf():

    for name in ("pymupdf", "fitz"):

        try:
            return importlib.import_module(name)

        except ImportError:
            continue

    return None


pymupdf = _load_pymupdf()

_ocr_state = {"checked": False, "engine": None}
_ocr_load_lock = threading.Lock()
_ocr_run_lock = threading.Lock()


def _load_ocr():
    """
    Returns the text recognition engine, or None when it is not installed.
    Install it with:  pip install rapidocr-onnxruntime
    """

    if not OCR_ENABLED:
        return None

    with _ocr_load_lock:

        if _ocr_state["checked"]:
            return _ocr_state["engine"]

        _ocr_state["checked"] = True

        for module_name in ("rapidocr_onnxruntime", "rapidocr"):

            try:

                module = importlib.import_module(module_name)

                _ocr_state["engine"] = module.RapidOCR()

                logger.info("Text recognition (OCR) is ready.")

                break

            except Exception:
                continue

        if _ocr_state["engine"] is None:

            logger.warning(
                "OCR is not installed, so scanned pages are sent to the AI "
                "as pictures instead. For better results run: "
                "pip install rapidocr-onnxruntime"
            )

        return _ocr_state["engine"]


def _recognise(engine, png_bytes):
    """Run OCR on one page image and return its text."""

    try:

        with _ocr_run_lock:
            output = engine(png_bytes)

        # rapidocr-onnxruntime returns (lines, timing);
        # newer rapidocr versions return an object with .txts.
        if isinstance(output, tuple):

            lines = [
                item[1] for item in (output[0] or [])
                if len(item) > 1
            ]

        else:
            lines = list(getattr(output, "txts", None) or [])

        return "\n".join(str(line) for line in lines).strip()

    except Exception:

        logger.exception("Text recognition failed on one page.")

        return ""


# --------------------------------------------------
# OCR CACHE (so a scanned file is only read once)
# --------------------------------------------------

def _cache_file(file_id):
    return OCR_CACHE_DIR / f"{file_id}.txt"


def _read_cache(file_id):

    try:

        path = _cache_file(file_id)

        if path.is_file():
            return path.read_text(encoding="utf-8")

    except OSError:
        pass

    return None


def _write_cache(file_id, text):

    try:

        OCR_CACHE_DIR.mkdir(parents=True, exist_ok=True)

        _cache_file(file_id).write_text(text, encoding="utf-8")

    except OSError:
        logger.warning("Could not save the OCR cache.")


# --------------------------------------------------
# PAGE RENDERING
# --------------------------------------------------

def _render_page(page, dpi, max_side):
    """Render one page to a pixmap, never larger than max_side pixels."""

    rect = page.rect

    zoom = min(
        dpi / 72,
        max_side / max(rect.width, rect.height, 1)
    )

    return page.get_pixmap(
        matrix=pymupdf.Matrix(zoom, zoom),
        alpha=False
    )


def _looks_scanned(page, force_scanned):
    """A page with a picture on it may hold text only as pixels."""

    if force_scanned:
        return True

    try:
        return bool(page.get_images())

    except Exception:
        return False


# --------------------------------------------------
# PDF AND SCANNED PAGES
# --------------------------------------------------

PASSWORD_MESSAGE = (
    "This PDF is password-protected. Please upload an unlocked copy."
)


def read_pdf_text_only(path):
    """Fallback reader for when PyMuPDF is not installed."""

    try:
        reader = PdfReader(str(path))

        if reader.is_encrypted:
            raise ValueError(PASSWORD_MESSAGE)

        text = []

        for page in reader.pages:
            text.append(page.extract_text() or "")

        return "\n".join(text)

    except ValueError:
        raise

    except Exception as error:
        raise ValueError(
            "This PDF could not be read. "
            "It may be damaged or use an unsupported format."
        ) from error


def _page_ranges(numbers):
    """[3, 4, 5, 9] -> '3-5, 9'"""

    parts = []
    start = previous = None

    for number in numbers:

        if start is None:
            start = previous = number
            continue

        if number == previous + 1:
            previous = number
            continue

        parts.append(f"{start}-{previous}" if start != previous else f"{start}")
        start = previous = number

    if start is not None:
        parts.append(f"{start}-{previous}" if start != previous else f"{start}")

    return ", ".join(parts)


def read_paged_document(path, name, file_id, state, force_scanned=False):
    """
    Read a PDF (or a scanner image such as a TIFF) page by page.

      - Pages with real text are read directly.
      - Scanned pages are read with OCR when it is installed.
      - Otherwise up to SCAN_VISION_PAGES scanned pages are returned as
        pictures for the AI to look at.

    Returns (text, page_images).
    """

    cached = _read_cache(file_id)

    if cached is not None:
        return cached, []

    document = pymupdf.open(str(path))

    try:

        if getattr(document, "needs_pass", False):
            raise ValueError(PASSWORD_MESSAGE)

        total_pages = document.page_count
        engine = _load_ocr()

        sections = []
        images = []
        skipped = []
        picture_pages = []

        used_ocr = False
        characters = 0
        readable = 0
        stopped_at = None

        for index in range(min(total_pages, MAX_PDF_PAGES)):

            number = index + 1
            page = document[index]

            native = (
                ""
                if force_scanned
                else (page.get_text("text") or "").strip()
            )

            text = native
            note = ""

            if (
                len(native) < MIN_PAGE_TEXT_CHARS
                and _looks_scanned(page, force_scanned)
            ):

                if engine is not None:

                    if state["ocr_pages"] < OCR_MAX_PAGES:

                        recognised = _recognise(
                            engine,
                            _render_page(
                                page, 150, OCR_PAGE_MAX_SIDE
                            ).tobytes("png")
                        )

                        state["ocr_pages"] += 1
                        used_ocr = True

                        if len(recognised) > len(native):
                            text = recognised

                    else:
                        skipped.append(number)

                elif state["vision_pages"] < SCAN_VISION_PAGES:

                    pixmap = _render_page(
                        page, 110, VISION_PAGE_MAX_SIDE
                    )

                    data = pixmap.tobytes("jpeg", jpg_quality=80)

                    if len(data) <= MAX_IMAGE_SIZE:

                        images.append({
                            "name": f"{name} (page {number})",
                            "mime_type": "image/jpeg",
                            "data": base64.b64encode(data).decode("ascii")
                        })

                        state["vision_pages"] += 1
                        picture_pages.append(number)
                        note = "[Scanned page - attached as a picture.]"

                    else:
                        skipped.append(number)

                else:
                    skipped.append(number)

            if text or note:

                sections.append(
                    f"--- Page {number} ---\n{text or note}"
                )

                characters += len(text)
                readable += len(text.strip())

            # No point reading pages that will be cut off anyway.
            if characters >= MAX_TEXT_PER_FILE:
                stopped_at = number
                break

        notes = []

        if stopped_at is not None and stopped_at < total_pages:
            notes.append(
                f"[Pages {stopped_at + 1}-{total_pages} were not read: "
                "the text limit for one file was reached.]"
            )

        elif total_pages > MAX_PDF_PAGES:
            notes.append(
                f"[Only the first {MAX_PDF_PAGES} of {total_pages} pages "
                "were read.]"
            )

        if skipped:

            if engine is not None:
                reason = "the scanned-page limit for one message was reached"

            elif picture_pages:
                reason = (
                    "the limit for scanned pages sent as pictures "
                    "was reached"
                )

            else:
                reason = "scanned pages need OCR, which is not installed"

            notes.append(
                f"[Scanned page(s) {_page_ranges(skipped)} were skipped: "
                f"{reason}.]"
            )

        if picture_pages:
            notes.append(
                f"[Scanned page(s) {_page_ranges(picture_pages)} are "
                "attached as pictures. Read the text from the pictures.]"
            )

        text = "\n\n".join(sections + notes)

        # Only a complete OCR result is saved for later messages.
        if (
            used_ocr
            and not images
            and not skipped
            and stopped_at is None
            and total_pages <= MAX_PDF_PAGES
            and readable
        ):
            _write_cache(file_id, text)

        # Nothing at all could be read from a scanned file.
        if skipped and not readable and not images:

            raise ValueError(
                f"{name} is a scanned document, but this server cannot "
                "read scanned pages yet (text recognition is not installed)."
            )

        return text, images

    finally:
        document.close()


def read_pdf_file(path, name, file_id, state):
    """Returns (text, page_images) for a PDF."""

    if pymupdf is None:

        text = read_pdf_text_only(path)

        if not text.strip():
            raise ValueError(
                f"{name} has no selectable text. It looks like a scan, but "
                "this server cannot read scanned pages yet "
                "(PyMuPDF is not installed)."
            )

        return text, []

    try:
        return read_paged_document(path, name, file_id, state)

    except ValueError:
        raise

    except Exception:

        logger.exception("PyMuPDF could not read %s. Trying pypdf.", name)

        return read_pdf_text_only(path), []


def read_scan_image_file(path, name, file_id, state):
    """TIFF / BMP scans. Returns (text, page_images)."""

    if pymupdf is None:
        raise ValueError(
            f"{name} needs PyMuPDF to be read. "
            "Run: pip install pymupdf"
        )

    try:
        return read_paged_document(
            path, name, file_id, state, force_scanned=True
        )

    except ValueError:
        raise

    except Exception as error:
        raise ValueError(f"{name} could not be read.") from error


# --------------------------------------------------
# OFFICE FILES
# --------------------------------------------------

def read_docx(path):
    try:
        document = Document(str(path))

        paragraphs = [
            paragraph.text
            for paragraph in document.paragraphs
            if paragraph.text.strip()
        ]

        for table in document.tables:
            for row in table.rows:
                paragraphs.append(
                    " | ".join(cell.text for cell in row.cells)
                )

        return "\n".join(paragraphs)

    except Exception as error:
        raise ValueError(
            "This Word document could not be read."
        ) from error


def _shape_lines(shape):
    """All text inside one PowerPoint shape (including groups and tables)."""

    lines = []

    children = getattr(shape, "shapes", None)

    if children is not None:

        for child in children:
            lines.extend(_shape_lines(child))

        return lines

    if getattr(shape, "has_text_frame", False) and shape.has_text_frame:

        for paragraph in shape.text_frame.paragraphs:

            text = "".join(run.text for run in paragraph.runs).strip()

            if text:
                lines.append(text)

    if getattr(shape, "has_table", False) and shape.has_table:

        for row in shape.table.rows:

            lines.append(
                " | ".join(cell.text.strip() for cell in row.cells)
            )

    return lines


def read_pptx(path):

    try:
        from pptx import Presentation

    except ImportError as error:
        raise ValueError(
            "PowerPoint files are not supported on this server yet. "
            "Run: pip install python-pptx"
        ) from error

    try:

        presentation = Presentation(str(path))

        slides = []

        for number, slide in enumerate(presentation.slides, start=1):

            lines = []

            for shape in slide.shapes:
                lines.extend(_shape_lines(shape))

            if slide.has_notes_slide:

                notes = slide.notes_slide.notes_text_frame.text.strip()

                if notes:
                    lines.append(f"[Speaker notes] {notes}")

            slides.append(
                f"--- Slide {number} ---\n" + "\n".join(lines)
            )

        return "\n\n".join(slides)

    except Exception as error:
        raise ValueError(
            "This PowerPoint file could not be read."
        ) from error


def read_xlsx(path):

    try:
        from openpyxl import load_workbook

    except ImportError as error:
        raise ValueError(
            "Excel files are not supported on this server yet. "
            "Run: pip install openpyxl"
        ) from error

    try:

        workbook = load_workbook(
            str(path),
            read_only=True,
            data_only=True
        )

    except Exception as error:
        raise ValueError(
            "This Excel file could not be read."
        ) from error

    try:

        sheets = []

        for sheet in workbook.worksheets[:MAX_SHEETS]:

            rows = []

            for row in sheet.iter_rows(
                max_row=MAX_SHEET_ROWS,
                max_col=MAX_SHEET_COLUMNS,
                values_only=True
            ):

                cells = ["" if cell is None else str(cell) for cell in row]

                if any(cell.strip() for cell in cells):
                    rows.append(" | ".join(cells).rstrip(" |"))

            sheets.append(
                f"--- Sheet: {sheet.title} ---\n" + "\n".join(rows)
            )

        return "\n\n".join(sheets)

    except Exception as error:
        raise ValueError(
            "This Excel file could not be read."
        ) from error

    finally:
        workbook.close()


# --------------------------------------------------
# TEXT AND HTML
# --------------------------------------------------

def read_text_file(path):
    return path.read_text(
        encoding="utf-8",
        errors="replace"
    )


class _HTMLText(HTMLParser):

    SKIPPED = {"script", "style", "noscript", "template", "svg"}

    def __init__(self):
        super().__init__()
        self.parts = []
        self._skip = 0

    def handle_starttag(self, tag, attrs):
        if tag in self.SKIPPED:
            self._skip += 1

    def handle_endtag(self, tag):
        if tag in self.SKIPPED and self._skip:
            self._skip -= 1

    def handle_data(self, data):
        if not self._skip and data.strip():
            self.parts.append(data.strip())


def read_html_file(path):

    parser = _HTMLText()

    parser.feed(read_text_file(path))

    return html.unescape("\n".join(parser.parts))


# --------------------------------------------------
# LOAD ATTACHMENTS FOR A MESSAGE
# --------------------------------------------------

def load_chat_attachments(file_ids, owner_id):

    if not isinstance(file_ids, list):
        raise ValueError("Invalid attachment list.")

    if len(file_ids) > MAX_FILES_PER_MESSAGE:
        raise ValueError(
            "You can attach a maximum of 10 files per message."
        )

    text_sections = []
    images = []
    total_text = 0

    # Scanned-page budgets are shared by all files in one message.
    state = {"ocr_pages": 0, "vision_pages": 0}

    for file_id in file_ids:

        stored = get_stored_file(file_id, owner_id)

        if not stored:
            raise ValueError(
                "An attached file could not be found in your Library."
            )

        path, metadata = stored

        name = (
            metadata.get("original_name")
            or metadata.get("name")
            or path.name
        )

        extension = Path(name).suffix.lower()

        # IMAGE FILES
        if extension in IMAGE_TYPES:

            if path.stat().st_size > MAX_IMAGE_SIZE:
                raise ValueError(
                    f"{name} is too large for image analysis."
                )

            images.append({
                "name": name,
                "mime_type": IMAGE_TYPES[extension],
                "data": base64.b64encode(
                    path.read_bytes()
                ).decode("ascii")
            })

            continue

        # DOCUMENT FILES
        if extension == ".doc":
            raise ValueError(
                f"{name} is an older Word document. "
                "Please save it as DOCX first."
            )

        if extension in {".ppt", ".xls"}:
            raise ValueError(
                f"{name} is an older Office file. Please save it as "
                f"{'PPTX' if extension == '.ppt' else 'XLSX'} first."
            )

        supported = (
            extension in {".pdf", ".docx", ".pptx", ".xlsx"}
            or extension in SCAN_IMAGE_EXTENSIONS
            or extension in TEXT_EXTENSIONS
            or extension in HTML_EXTENSIONS
        )

        if not supported:
            raise ValueError(
                f"Cannot read this file type: {extension}"
            )

        remaining = MAX_TOTAL_TEXT - total_text

        # Continue rather than break, so later images are still processed.
        if remaining <= 0:

            text_sections.append(
                f"FILE: {name}\n"
                "CONTENT:\n[Not read: the attachment text limit for this "
                "message was reached.]"
            )

            continue

        page_images = []

        if extension == ".pdf":
            extracted, page_images = read_pdf_file(
                path, name, metadata.get("id", ""), state
            )

        elif extension in SCAN_IMAGE_EXTENSIONS:
            extracted, page_images = read_scan_image_file(
                path, name, metadata.get("id", ""), state
            )

        elif extension == ".docx":
            extracted = read_docx(path)

        elif extension == ".pptx":
            extracted = read_pptx(path)

        elif extension == ".xlsx":
            extracted = read_xlsx(path)

        elif extension in HTML_EXTENSIONS:
            extracted = read_html_file(path)

        else:
            extracted = read_text_file(path)

        images.extend(page_images)

        allowed = min(MAX_TEXT_PER_FILE, remaining)
        was_cut = len(extracted) > allowed

        extracted = extracted[:allowed]

        if not extracted.strip():
            extracted = "[No readable text was found in this file.]"

        elif was_cut:
            extracted += (
                "\n[The rest of this file was cut off: attachment "
                "size limit reached.]"
            )

        text_sections.append(
            f"FILE: {name}\n"
            f"CONTENT:\n{extracted}"
        )

        total_text += len(extracted)

    context = "\n\n".join(text_sections)

    return context, images
