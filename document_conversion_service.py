from __future__ import annotations

import csv
import html
import io
import json
import os
import re
import shutil
import subprocess
import xml.etree.ElementTree as ET
import zipfile
from io import BytesIO
from pathlib import Path

try:
    import pymupdf
except ImportError:
    pymupdf = None


MAX_PDF_PAGES = 100

SUPPORTED_TARGETS = {
    "pdf", "docx", "pptx", "xlsx", "csv",
    "txt", "html", "md", "json", "xml",
    "png", "jpg", "webp", "bmp", "tiff", "gif",
    "odt", "ods", "odp",
}

PDF_EXPORT_FORMATS = {
    "docx", "pptx", "xlsx", "csv", "txt",
    "html", "md", "png", "jpg", "webp",
    "odt", "ods", "odp",
}

IMAGE_INPUTS = {
    ".png", ".jpg", ".jpeg", ".webp",
    ".bmp", ".tif", ".tiff", ".gif",
}

IMAGE_OUTPUTS = {"png", "jpg", "webp", "bmp", "tiff", "gif"}


def _safe_arcname(name: str, fallback: str = "sheet", seen: set[str] | None = None) -> str:
    """Sanitize ZIP entry names to prevent path traversal, invalid chars, and collisions."""
    cleaned = re.sub(r"[^A-Za-z0-9._-]+", "_", str(name or fallback)).strip("._-")
    base = cleaned[:60] or fallback
    if seen is None:
        return base
    candidate = base
    suffix = 2
    while candidate.lower() in seen:
        tag = f"_{suffix}"
        candidate = f"{base[: max(1, 60 - len(tag))]}{tag}"
        suffix += 1
    seen.add(candidate.lower())
    return candidate


def get_libreoffice_path():
    """Find LibreOffice on Windows, Linux, or a configured server."""
    candidates = [
        os.environ.get("AETHERY_LIBREOFFICE_PATH"),
        shutil.which("soffice"),
        shutil.which("libreoffice"),
        r"C:\Program Files\LibreOffice\program\soffice.exe",
        r"C:\Program Files (x86)\LibreOffice\program\soffice.exe",
        "/usr/bin/soffice",
        "/usr/bin/libreoffice",
        "/usr/local/bin/soffice",
    ]

    for candidate in candidates:
        if not candidate:
            continue
        candidate = os.path.expandvars(str(candidate).strip().strip('"'))
        if os.path.isdir(candidate):
            candidate = os.path.join(candidate, "program", "soffice.exe")
        if os.path.isfile(candidate):
            return candidate

    return None


def _require_pymupdf():
    if pymupdf is None:
        raise RuntimeError("Install pymupdf to process PDF files.")
    return pymupdf


def _open_pdf(path: Path):
    mupdf = _require_pymupdf()
    with path.open("rb") as file:
        if file.read(5) != b"%PDF-":
            raise ValueError("The uploaded file is not a valid PDF.")

    try:
        doc = mupdf.open(str(path))
    except Exception as exc:
        raise ValueError("Could not read this PDF file.") from exc

    if doc.page_count < 1:
        doc.close()
        raise ValueError("The PDF does not contain any pages.")

    if doc.page_count > MAX_PDF_PAGES:
        doc.close()
        raise ValueError(f"PDFs are limited to {MAX_PDF_PAGES} pages per conversion.")

    return doc


def _write_simple_pdf_from_text(text: str, output: Path, title: str = "") -> Path:
    """
    Create a real multi-page PDF without requiring LibreOffice.
    Uses PyMuPDF when installed, otherwise falls back to a valid minimal PDF 1.4 writer.
    """
    content_text = (f"{title}\n\n" if title else "") + (text or "")

    if pymupdf is not None:
        doc = pymupdf.open()
        margin = 48
        page_w, page_h = 595, 842  # A4
        usable_w = page_w - 2 * margin
        usable_h = page_h - 2 * margin
        line_h = 14
        max_lines = max(1, int(usable_h // line_h))

        lines: list[str] = []
        for raw_line in content_text.splitlines():
            if not raw_line:
                lines.append("")
                continue
            # Wrap long lines conservatively
            chunk_size = 90
            for start in range(0, len(raw_line), chunk_size):
                lines.append(raw_line[start:start + chunk_size])

        if not lines:
            lines = [""]

        for start in range(0, len(lines), max_lines):
            page = doc.new_page(width=page_w, height=page_h)
            page_text = "\n".join(lines[start:start + max_lines])
            rect = pymupdf.Rect(margin, margin, page_w - margin, page_h - margin)
            page.insert_textbox(rect, page_text, fontsize=10, fontname="helv")

        doc.save(str(output))
        doc.close()
        return output

    # Minimal pure-Python PDF 1.4 fallback (no external deps needed)
    def _pdf_escape(s: str) -> str:
        ascii_safe = s.encode("latin-1", errors="replace").decode("latin-1")
        return ascii_safe.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")

    wrapped: list[str] = []
    for raw_line in content_text.splitlines():
        if not raw_line:
            wrapped.append("")
            continue
        for i in range(0, len(raw_line), 85):
            wrapped.append(raw_line[i:i + 85])
    if not wrapped:
        wrapped = [""]

    lines_per_page = 50
    pages_lines = [wrapped[i:i + lines_per_page] for i in range(0, len(wrapped), lines_per_page)]

    objects: list[bytes] = []
    # Object 1: Catalog, Object 2: Pages, Object 3: Font
    font_obj_num = 3
    page_obj_nums: list[int] = []
    content_obj_nums: list[int] = []

    next_num = 4
    for _ in pages_lines:
        page_obj_nums.append(next_num)
        content_obj_nums.append(next_num + 1)
        next_num += 2

    objects.append(b"1 0 obj\n<< /Type /Catalog /Pages 2 0 R >>\nendobj\n")
    kids = " ".join(f"{n} 0 R" for n in page_obj_nums)
    objects.append(f"2 0 obj\n<< /Type /Pages /Kids [{kids}] /Count {len(page_obj_nums)} >>\nendobj\n".encode("ascii"))
    objects.append(b"3 0 obj\n<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>\nendobj\n")

    for p_num, c_num, p_lines in zip(page_obj_nums, content_obj_nums, pages_lines):
        objects.append(
            f"{p_num} 0 obj\n<< /Type /Page /Parent 2 0 R /MediaBox [0 0 595 842] "
            f"/Resources << /Font << /F1 {font_obj_num} 0 R >> >> /Contents {c_num} 0 R >>\nendobj\n".encode("ascii")
        )
        cmds = ["BT", "/F1 10 Tf", "48 790 Td", "14 TL"]
        for idx, line in enumerate(p_lines):
            if idx > 0:
                cmds.append("T*")
            cmds.append(f"({_pdf_escape(line)}) Tj")
        cmds.append("ET")
        stream_data = "\n".join(cmds).encode("latin-1", errors="replace")
        objects.append(
            f"{c_num} 0 obj\n<< /Length {len(stream_data)} >>\nstream\n".encode("ascii")
            + stream_data
            + b"\nendstream\nendobj\n"
        )

    buf = io.BytesIO()
    buf.write(b"%PDF-1.4\n%\xe2\xe3\xcf\xd3\n")
    offsets = [0]
    for obj in objects:
        offsets.append(buf.tell())
        buf.write(obj)

    xref_pos = buf.tell()
    buf.write(f"xref\n0 {len(offsets)}\n".encode("ascii"))
    buf.write(b"0000000000 65535 f \n")
    for offset in offsets[1:]:
        buf.write(f"{offset:010d} 00000 n \n".encode("ascii"))
    buf.write(
        f"trailer\n<< /Size {len(offsets)} /Root 1 0 R >>\nstartxref\n{xref_pos}\n%%EOF\n".encode("ascii")
    )
    output.write_bytes(buf.getvalue())
    return output


# --------------------------------------------------
# PDF EXPORTS
# --------------------------------------------------

def _pdf_to_text(source: Path, output: Path):
    doc = _open_pdf(source)
    try:
        pages = [f"PAGE {index + 1}\n\n{page.get_text('text', sort=True)}" for index, page in enumerate(doc)]
        output.write_text(("\n\n" + "=" * 60 + "\n\n").join(pages), encoding="utf-8")
    finally:
        doc.close()
    return output


def _pdf_to_markdown(source: Path, output: Path):
    doc = _open_pdf(source)
    try:
        sections = [f"# Page {index + 1}\n\n{page.get_text('text', sort=True).strip()}" for index, page in enumerate(doc)]
        output.write_text("\n\n---\n\n".join(sections), encoding="utf-8")
    finally:
        doc.close()
    return output


def _pdf_to_html(source: Path, output: Path):
    doc = _open_pdf(source)
    try:
        sections = [
            f"<section><h2>Page {index + 1}</h2><pre>{html.escape(page.get_text('text', sort=True))}</pre></section>"
            for index, page in enumerate(doc)
        ]
        document = (
            "<!DOCTYPE html><html lang='en'><head><meta charset='UTF-8'>"
            "<meta name='viewport' content='width=device-width, initial-scale=1'>"
            "<title>Converted PDF</title>"
            "<style>body{font-family:Arial,sans-serif;max-width:960px;margin:32px auto;padding:20px;line-height:1.6}"
            "section{padding:16px 0;border-bottom:1px solid #ddd}pre{white-space:pre-wrap;font-family:inherit}</style>"
            f"</head><body>{''.join(sections)}</body></html>"
        )
        output.write_text(document, encoding="utf-8")
    finally:
        doc.close()
    return output


def _extract_pdf_tables(source: Path):
    doc = _open_pdf(source)
    results = []
    try:
        for page_number, page in enumerate(doc, start=1):
            find_tables = getattr(page, "find_tables", None)
            if not callable(find_tables):
                continue
            try:
                finder = find_tables()
            except Exception:
                continue
            for table_number, table in enumerate(finder.tables, start=1):
                rows = table.extract()
                cleaned_rows = [["" if cell is None else str(cell).strip() for cell in row] for row in rows]
                if any(any(cell for cell in row) for row in cleaned_rows):
                    results.append((page_number, table_number, cleaned_rows))
    finally:
        doc.close()
    return results


def _pdf_to_xlsx(source: Path, output: Path):
    from openpyxl import Workbook

    tables = _extract_pdf_tables(source)
    doc = _open_pdf(source)
    try:
        workbook = Workbook()
        default_sheet = workbook.active
        if tables:
            workbook.remove(default_sheet)
            for page_number, table_number, rows in tables:
                sheet = workbook.create_sheet(title=f"P{page_number}_T{table_number}"[:31])
                for row in rows:
                    sheet.append(row)
                sheet.freeze_panes = "A2"
                sheet.auto_filter.ref = sheet.dimensions
        else:
            sheet = default_sheet
            sheet.title = "Extracted Text"
            sheet.append(["Page", "Text"])
            for page_number, page in enumerate(doc, start=1):
                for line in page.get_text("text", sort=True).splitlines():
                    line = line.strip()
                    if line:
                        sheet.append([page_number, line])
        workbook.save(output)
    finally:
        doc.close()
    return output


def _pdf_to_csv(source: Path, output: Path):
    tables = _extract_pdf_tables(source)
    doc = _open_pdf(source)
    try:
        with output.open("w", newline="", encoding="utf-8-sig") as file:
            writer = csv.writer(file)
            if tables:
                for page_number, table_number, rows in tables:
                    writer.writerow([f"Page {page_number} - Table {table_number}"])
                    writer.writerows(rows)
                    writer.writerow([])
            else:
                writer.writerow(["Page", "Text"])
                for page_number, page in enumerate(doc, start=1):
                    for line in page.get_text("text", sort=True).splitlines():
                        line = line.strip()
                        if line:
                            writer.writerow([page_number, line])
    finally:
        doc.close()
    return output


def _pdf_to_docx(source: Path, output: Path):
    from pdf2docx import Converter

    converter = Converter(str(source))
    try:
        converter.convert(str(output))
    finally:
        converter.close()
    if not output.is_file():
        raise RuntimeError("PDF-to-Word conversion failed.")
    return output


def _pdf_to_pptx(source: Path, output: Path):
    from pptx import Presentation
    from pptx.util import Inches

    doc = _open_pdf(source)
    try:
        presentation = Presentation()
        presentation.slide_width = Inches(13.333)
        presentation.slide_height = Inches(7.5)
        blank_layout = presentation.slide_layouts[6]
        slide_width = presentation.slide_width
        slide_height = presentation.slide_height

        for page in doc:
            pixmap = page.get_pixmap(dpi=130, alpha=False)
            image_stream = BytesIO(pixmap.tobytes("png"))
            page_ratio = page.rect.width / max(page.rect.height, 1)
            slide_ratio = slide_width / slide_height

            if page_ratio > slide_ratio:
                picture_width = slide_width
                picture_height = int(slide_width / page_ratio)
            else:
                picture_height = slide_height
                picture_width = int(slide_height * page_ratio)

            left = (slide_width - picture_width) // 2
            top = (slide_height - picture_height) // 2
            slide = presentation.slides.add_slide(blank_layout)
            slide.shapes.add_picture(image_stream, left, top, width=picture_width, height=picture_height)

        presentation.save(output)
    finally:
        doc.close()
    return output


def _pdf_to_images(source: Path, output_dir: Path, image_format: str):
    from PIL import Image

    image_format = {"jpeg": "jpg", "tif": "tiff"}.get(image_format.lower(), image_format.lower())
    if image_format not in IMAGE_OUTPUTS:
        raise ValueError("Unsupported image output format.")

    doc = _open_pdf(source)
    page_images = []
    try:
        for index, page in enumerate(doc, start=1):
            pixmap = page.get_pixmap(dpi=130, alpha=False)
            png_bytes = pixmap.tobytes("png")
            if image_format == "png":
                image_bytes = png_bytes
            else:
                image = Image.open(BytesIO(png_bytes)).convert("RGB")
                image_buffer = BytesIO()
                pil_format = {
                    "jpg": "JPEG", "webp": "WEBP", "bmp": "BMP",
                    "tiff": "TIFF", "gif": "GIF",
                }[image_format]
                image.save(image_buffer, format=pil_format, quality=90)
                image_bytes = image_buffer.getvalue()
                image.close()
            page_images.append((f"page_{index:03d}.{image_format}", image_bytes))
    finally:
        doc.close()

    if len(page_images) == 1:
        output = output_dir / f"converted.{image_format}"
        output.write_bytes(page_images[0][1])
        return output

    output = output_dir / "converted_pages.zip"
    with zipfile.ZipFile(output, "w", compression=zipfile.ZIP_DEFLATED) as archive:
        for filename, content in page_images:
            archive.writestr(filename, content)
    return output


# --------------------------------------------------
# IMAGE CONVERSIONS (including Image -> Image!)
# --------------------------------------------------

def _image_to_image(source: Path, output: Path, target_format: str):
    from PIL import Image, ImageOps

    pil_map = {
        "png": "PNG",
        "jpg": "JPEG",
        "webp": "WEBP",
        "bmp": "BMP",
        "tiff": "TIFF",
        "gif": "GIF",
    }
    pil_format = pil_map.get(target_format)
    if not pil_format:
        raise ValueError(f"Unsupported image format: .{target_format}")

    with Image.open(source) as original:
        image = ImageOps.exif_transpose(original)
        if target_format in {"jpg", "bmp"} and image.mode in ("RGBA", "LA", "P"):
            background = Image.new("RGB", image.size, (255, 255, 255))
            rgba = image.convert("RGBA")
            background.paste(rgba, mask=rgba.split()[-1])
            image = background
        elif target_format in {"jpg", "bmp"}:
            image = image.convert("RGB")

        save_kwargs = {}
        if target_format in {"jpg", "webp"}:
            save_kwargs["quality"] = 92
        image.save(output, format=pil_format, **save_kwargs)

    return output


def _image_to_pdf(source: Path, output: Path):
    from PIL import Image, ImageOps, ImageSequence

    frames = []
    try:
        with Image.open(source) as original:
            for frame in ImageSequence.Iterator(original):
                if len(frames) >= MAX_PDF_PAGES:
                    raise ValueError("Too many image frames for one PDF.")
                frames.append(ImageOps.exif_transpose(frame.copy()).convert("RGB"))
        if not frames:
            raise ValueError("No readable image frames were found.")
        first, *remaining = frames
        first.save(output, format="PDF", save_all=True, append_images=remaining, resolution=150)
    finally:
        for image in frames:
            image.close()
    return output


def _image_to_docx(source: Path, output: Path, work_dir: Path):
    from PIL import Image, ImageOps
    from docx import Document
    from docx.shared import Inches

    png_path = work_dir / "image_for_word.png"
    with Image.open(source) as original:
        ImageOps.exif_transpose(original).convert("RGB").save(png_path, format="PNG")
    document = Document()
    document.add_picture(str(png_path), width=Inches(6.2))
    document.save(output)
    return output


def _image_to_pptx(source: Path, output: Path, work_dir: Path):
    from PIL import Image, ImageOps
    from pptx import Presentation
    from pptx.util import Inches

    png_path = work_dir / "image_for_powerpoint.png"
    with Image.open(source) as original:
        ImageOps.exif_transpose(original).convert("RGB").save(png_path, format="PNG")
    presentation = Presentation()
    slide = presentation.slides.add_slide(presentation.slide_layouts[6])
    slide.shapes.add_picture(str(png_path), Inches(0.5), Inches(0.5), width=Inches(12.3))
    presentation.save(output)
    return output


# --------------------------------------------------
# LIBREOFFICE HELPERS
# --------------------------------------------------

def _office_to_pdf(source: Path, output_dir: Path):
    executable = get_libreoffice_path()
    if not executable:
        # Pure-Python fallback for text-like inputs
        if source.suffix.lower() in {".txt", ".md", ".csv", ".json", ".xml", ".html", ".htm"}:
            text = source.read_text(encoding="utf-8", errors="replace")
            return _write_simple_pdf_from_text(text, output_dir / f"{source.stem}.pdf", title=source.stem)
        raise RuntimeError(
            "LibreOffice was not found on the machine running Aethery. "
            "Install LibreOffice or configure AETHERY_LIBREOFFICE_PATH."
        )

    profile_dir = output_dir / "lo_profile"
    profile_dir.mkdir(exist_ok=True)
    command = [
        executable,
        f"-env:UserInstallation={profile_dir.resolve().as_uri()}",
        "--headless",
        "--convert-to",
        "pdf",
        "--outdir",
        str(output_dir),
        str(source),
    ]
    try:
        result = subprocess.run(command, capture_output=True, text=True, timeout=120, check=False)
    except subprocess.TimeoutExpired as exc:
        raise RuntimeError("Office conversion timed out. Try a smaller document.") from exc

    output = output_dir / f"{source.stem}.pdf"
    if result.returncode != 0 or not output.is_file():
        raise RuntimeError("LibreOffice could not convert this document to PDF.")
    return output


def _office_to_format(source: Path, target_format: str, output_dir: Path):
    executable = get_libreoffice_path()
    if not executable:
        raise RuntimeError(
            "LibreOffice was not found on the machine running Aethery. "
            "Install LibreOffice or configure AETHERY_LIBREOFFICE_PATH."
        )

    target_format = target_format.lower().lstrip(".")
    profile_dir = output_dir / f"lo_profile_{target_format}"
    profile_dir.mkdir(exist_ok=True)
    command = [
        executable,
        f"-env:UserInstallation={profile_dir.resolve().as_uri()}",
        "--headless",
        "--convert-to",
        target_format,
        "--outdir",
        str(output_dir),
        str(source),
    ]
    try:
        result = subprocess.run(command, capture_output=True, text=True, timeout=120, check=False)
    except subprocess.TimeoutExpired as exc:
        raise RuntimeError("Office conversion timed out.") from exc

    output = output_dir / f"{source.stem}.{target_format}"
    if result.returncode != 0 or not output.is_file():
        details = (result.stderr or result.stdout or "").strip()
        raise RuntimeError(
            f"LibreOffice could not convert {source.suffix} to .{target_format}. {details[:500]}"
        )
    return output


# --------------------------------------------------
# OFFICE & STRUCTURED DATA CONVERSIONS
# --------------------------------------------------

def _docx_to_xlsx(source: Path, output: Path):
    from docx import Document
    from openpyxl import Workbook

    document = Document(str(source))
    workbook = Workbook()
    text_sheet = workbook.active
    text_sheet.title = "Document Text"
    text_sheet.append(["Paragraph", "Content"])

    for index, paragraph in enumerate(document.paragraphs, start=1):
        text = paragraph.text.strip()
        if text:
            text_sheet.append([index, text])

    for table_number, table in enumerate(document.tables, start=1):
        sheet = workbook.create_sheet(f"Table {table_number}"[:31])
        for row in table.rows:
            sheet.append([cell.text.strip() for cell in row.cells])
        sheet.freeze_panes = "A2"
        sheet.auto_filter.ref = sheet.dimensions

    workbook.save(output)
    return output


def _xlsx_to_docx(source: Path, output: Path):
    from docx import Document
    from openpyxl import load_workbook

    workbook = load_workbook(str(source), read_only=True, data_only=True)
    try:
        document = Document()
        document.add_heading("Converted Excel Workbook", level=1)
        for worksheet in workbook.worksheets:
            document.add_heading(worksheet.title, level=2)
            rows = [list(row) for row in worksheet.iter_rows(values_only=True)]
            rows = [row for row in rows if any(value is not None for value in row)]
            if not rows:
                document.add_paragraph("No data in this worksheet.")
                continue
            column_count = max(len(row) for row in rows)
            if column_count > 63:
                raise ValueError(f"Worksheet '{worksheet.title}' has too many columns for a Word table.")
            table = document.add_table(rows=0, cols=column_count)
            table.style = "Table Grid"
            for row_data in rows:
                cells = table.add_row().cells
                for index, value in enumerate(row_data):
                    if index < column_count:
                        cells[index].text = "" if value is None else str(value)
        document.save(output)
    finally:
        workbook.close()
    return output


def _pptx_to_docx(source: Path, output: Path):
    from docx import Document
    from pptx import Presentation

    presentation = Presentation(str(source))
    document = Document()
    document.add_heading("Converted PowerPoint", level=1)

    for slide_number, slide in enumerate(presentation.slides, start=1):
        document.add_heading(f"Slide {slide_number}", level=2)
        for shape in slide.shapes:
            if getattr(shape, "has_text_frame", False):
                text = shape.text.strip()
                if text:
                    document.add_paragraph(text)
            if getattr(shape, "has_table", False):
                ppt_table = shape.table
                rows, cols = len(ppt_table.rows), len(ppt_table.columns)
                word_table = document.add_table(rows=rows, cols=cols)
                word_table.style = "Table Grid"
                for r in range(rows):
                    for c in range(cols):
                        word_table.cell(r, c).text = ppt_table.cell(r, c).text
    document.save(output)
    return output


def _pptx_to_xlsx(source: Path, output: Path):
    from openpyxl import Workbook
    from pptx import Presentation

    presentation = Presentation(str(source))
    workbook = Workbook()
    workbook.remove(workbook.active)

    for slide_number, slide in enumerate(presentation.slides, start=1):
        sheet = workbook.create_sheet(f"Slide {slide_number}"[:31])
        for shape in slide.shapes:
            if getattr(shape, "has_text_frame", False):
                text = shape.text.strip()
                if text:
                    sheet.append(["Text", text])
            if getattr(shape, "has_table", False):
                sheet.append(["Table"])
                for row in shape.table.rows:
                    sheet.append([cell.text for cell in row.cells])

    if not workbook.sheetnames:
        workbook.create_sheet("Extracted Data")
    workbook.save(output)
    return output


def _docx_to_pptx(source: Path, output: Path):
    from docx import Document
    from pptx import Presentation

    document = Document(str(source))
    presentation = Presentation()
    content = [p.text.strip() for p in document.paragraphs if p.text.strip()]

    for table_number, table in enumerate(document.tables, start=1):
        content.append(f"Table {table_number}")
        for row in table.rows:
            content.append(" | ".join(cell.text.strip() for cell in row.cells))

    if not content:
        content = ["No readable text was found in this document."]

    for start in range(0, len(content), 6):
        chunk = content[start:start + 6]
        slide = presentation.slides.add_slide(presentation.slide_layouts[1])
        if slide.shapes.title is not None:
            slide.shapes.title.text = f"Document - {start // 6 + 1}"
        body = slide.placeholders[1].text_frame
        body.clear()
        for index, text in enumerate(chunk):
            paragraph = body.paragraphs[0] if index == 0 else body.add_paragraph()
            paragraph.text = text

    presentation.save(output)
    return output


def _xlsx_to_pptx(source: Path, output: Path):
    from openpyxl import load_workbook
    from pptx import Presentation
    from pptx.util import Inches, Pt

    workbook = load_workbook(str(source), read_only=True, data_only=True)
    presentation = Presentation()
    presentation.slide_width = Inches(13.333)
    presentation.slide_height = Inches(7.5)

    try:
        for worksheet in workbook.worksheets:
            rows = [list(row) for row in worksheet.iter_rows(values_only=True)]
            rows = [row for row in rows if any(value is not None for value in row)]
            if not rows:
                continue
            column_count = max(len(row) for row in rows)
            if column_count > 12:
                raise ValueError(
                    f"Worksheet '{worksheet.title}' has more than 12 columns. "
                    "Reduce the columns before converting."
                )
            for start in range(0, len(rows), 12):
                chunk = rows[start:start + 12]
                slide = presentation.slides.add_slide(presentation.slide_layouts[6])
                title_box = slide.shapes.add_textbox(Inches(0.5), Inches(0.2), Inches(12.3), Inches(0.6))
                title_box.text_frame.text = f"{worksheet.title} - Part {start // 12 + 1}"
                table = slide.shapes.add_table(
                    len(chunk), column_count, Inches(0.5), Inches(1.1), Inches(12.3), Inches(5.8)
                ).table
                for r, row_data in enumerate(chunk):
                    for c in range(column_count):
                        value = row_data[c] if c < len(row_data) else None
                        cell = table.cell(r, c)
                        cell.text = "" if value is None else str(value)
                        for paragraph in cell.text_frame.paragraphs:
                            for run in paragraph.runs:
                                run.font.size = Pt(9)
    finally:
        workbook.close()

    # Fixed: blank layout (index 6) has no title placeholder; use textbox instead
    if not presentation.slides:
        slide = presentation.slides.add_slide(presentation.slide_layouts[6])
        box = slide.shapes.add_textbox(Inches(1), Inches(3), Inches(11), Inches(1))
        box.text_frame.text = "No worksheet data found"

    presentation.save(output)
    return output


def _docx_to_html(source: Path, output: Path):
    from docx import Document

    document = Document(str(source))
    parts = []
    for paragraph in document.paragraphs:
        text = html.escape(paragraph.text)
        if text.strip():
            parts.append(f"<p>{text}</p>")

    for table in document.tables:
        parts.append("<table border='1' cellspacing='0' cellpadding='6'>")
        for row in table.rows:
            parts.append("<tr>" + "".join(f"<td>{html.escape(cell.text)}</td>" for cell in row.cells) + "</tr>")
        parts.append("</table>")

    page = (
        "<!DOCTYPE html><html lang='en'><head><meta charset='UTF-8'>"
        "<meta name='viewport' content='width=device-width, initial-scale=1'>"
        "<title>Converted Word Document</title>"
        "<style>body{font-family:Arial,sans-serif;max-width:960px;margin:32px auto;padding:20px;line-height:1.6}"
        "table{border-collapse:collapse;width:100%;margin:20px 0}td{padding:8px}</style>"
        f"</head><body>{''.join(parts)}</body></html>"
    )
    output.write_text(page, encoding="utf-8")
    return output


def _text_to_docx(source: Path, output: Path):
    from docx import Document

    document = Document()
    for line in source.read_text(encoding="utf-8", errors="replace").splitlines():
        document.add_paragraph(line)
    document.save(output)
    return output


def _markdown_to_html_body(md_text: str) -> str:
    """Convert common Markdown constructs safely into HTML."""
    lines = md_text.splitlines()
    out: list[str] = []
    in_list = False

    def _inline(s: str) -> str:
        s = html.escape(s)
        s = re.sub(r"\*\*([^*]+)\*\*", r"<strong>\1</strong>", s)
        s = re.sub(r"\*([^*]+)\*", r"<em>\1</em>", s)
        s = re.sub(r"`([^`]+)`", r"<code>\1</code>", s)
        return s

    for line in lines:
        stripped = line.strip()
        if re.match(r"^[-*]\s+", stripped):
            if not in_list:
                out.append("<ul>")
                in_list = True
            item_text = re.sub(r"^[-*]\s+", "", stripped)
            out.append(f"<li>{_inline(item_text)}</li>")
            continue

        if in_list:
            out.append("</ul>")
            in_list = False

        if not stripped:
            continue
        if stripped.startswith("### "):
            out.append(f"<h3>{_inline(stripped[4:])}</h3>")
        elif stripped.startswith("## "):
            out.append(f"<h2>{_inline(stripped[3:])}</h2>")
        elif stripped.startswith("# "):
            out.append(f"<h1>{_inline(stripped[2:])}</h1>")
        elif stripped in ("---", "***"):
            out.append("<hr>")
        else:
            out.append(f"<p>{_inline(stripped)}</p>")

    if in_list:
        out.append("</ul>")
    return "\n".join(out)


def _text_to_html(source: Path, output: Path, *, is_markdown: bool = False):
    text = source.read_text(encoding="utf-8", errors="replace")
    if is_markdown:
        body = _markdown_to_html_body(text)
    else:
        body = "".join(f"<p>{html.escape(line)}</p>" for line in text.splitlines())

    page = (
        "<!DOCTYPE html><html lang='en'><head><meta charset='UTF-8'>"
        "<meta name='viewport' content='width=device-width, initial-scale=1'>"
        "<title>Converted Document</title>"
        "<style>body{font-family:Arial,sans-serif;max-width:860px;margin:32px auto;padding:20px;line-height:1.6}</style>"
        f"</head><body>{body}</body></html>"
    )
    output.write_text(page, encoding="utf-8")
    return output


def _csv_to_xlsx(source: Path, output: Path):
    from openpyxl import Workbook

    workbook = Workbook()
    sheet = workbook.active
    sheet.title = "CSV Data"
    with source.open("r", newline="", encoding="utf-8-sig", errors="replace") as file:
        for row in csv.reader(file):
            sheet.append(row)
    sheet.freeze_panes = "A2"
    if sheet.max_row and sheet.max_column:
        sheet.auto_filter.ref = sheet.dimensions
    workbook.save(output)
    return output


def _csv_to_json(source: Path, output: Path):
    with source.open("r", newline="", encoding="utf-8-sig", errors="replace") as file:
        rows = list(csv.DictReader(file))
    output.write_text(json.dumps(rows, ensure_ascii=False, indent=2), encoding="utf-8")
    return output


def _csv_to_markdown(source: Path, output: Path):
    with source.open("r", newline="", encoding="utf-8-sig", errors="replace") as file:
        rows = list(csv.reader(file))
    if not rows:
        output.write_text("", encoding="utf-8")
        return output
    header = rows[0]
    lines = [
        "| " + " | ".join(cell.replace("|", "\\|") for cell in header) + " |",
        "| " + " | ".join("---" for _ in header) + " |",
    ]
    for row in rows[1:]:
        padded = row + [""] * max(0, len(header) - len(row))
        lines.append("| " + " | ".join(str(cell).replace("|", "\\|") for cell in padded[:len(header)]) + " |")
    output.write_text("\n".join(lines), encoding="utf-8")
    return output


def _json_to_csv(source: Path, output: Path):
    parsed = json.loads(source.read_text(encoding="utf-8", errors="replace"))
    if isinstance(parsed, dict):
        parsed = [parsed]
    if not isinstance(parsed, list) or not parsed:
        raise ValueError("JSON must contain an object or a non-empty array of objects to convert to CSV.")
    headers: list[str] = []
    for item in parsed:
        if isinstance(item, dict):
            for k in item.keys():
                if k not in headers:
                    headers.append(str(k))
    if not headers:
        raise ValueError("JSON array items must be objects to convert to CSV.")
    with output.open("w", newline="", encoding="utf-8-sig") as file:
        writer = csv.DictWriter(file, fieldnames=headers)
        writer.writeheader()
        for item in parsed:
            if isinstance(item, dict):
                writer.writerow({k: (json.dumps(v) if isinstance(v, (dict, list)) else v) for k, v in item.items()})
    return output


def _json_to_xml(source: Path, output: Path):
    parsed = json.loads(source.read_text(encoding="utf-8", errors="replace"))

    def _safe_tag(name: str) -> str:
        tag = re.sub(r"[^A-Za-z0-9_.-]", "_", str(name))
        return tag if tag and tag[0].isalpha() else f"item_{tag}"

    def _build(parent: ET.Element, data):
        if isinstance(data, dict):
            for k, v in data.items():
                child = ET.SubElement(parent, _safe_tag(k))
                _build(child, v)
        elif isinstance(data, list):
            for item in data:
                child = ET.SubElement(parent, "item")
                _build(child, item)
        else:
            parent.text = "" if data is None else str(data)

    root = ET.Element("root")
    _build(root, parsed)
    tree = ET.ElementTree(root)
    ET.indent(tree, space="  ")
    tree.write(output, encoding="utf-8", xml_declaration=True)
    return output


def _xlsx_to_csv(source: Path, output_dir: Path):
    from openpyxl import load_workbook

    workbook = load_workbook(str(source), read_only=True, data_only=True)
    try:
        if len(workbook.worksheets) == 1:
            output = output_dir / "converted.csv"
            worksheet = workbook.worksheets[0]
            with output.open("w", newline="", encoding="utf-8-sig") as file:
                writer = csv.writer(file)
                writer.writerows(worksheet.iter_rows(values_only=True))
            return output

        zip_path = output_dir / "converted_sheets.zip"
        used_names: set[str] = set()
        with zipfile.ZipFile(zip_path, "w", compression=zipfile.ZIP_DEFLATED) as archive:
            for idx, worksheet in enumerate(workbook.worksheets, start=1):
                base = _safe_arcname(worksheet.title, fallback=f"sheet_{idx}")
                candidate = f"{base}.csv"
                counter = 1
                while candidate in used_names:
                    candidate = f"{base}_{counter}.csv"
                    counter += 1
                used_names.add(candidate)

                text_buffer = io.StringIO()
                writer = csv.writer(text_buffer)
                writer.writerows(worksheet.iter_rows(values_only=True))
                archive.writestr(candidate, text_buffer.getvalue())
        return zip_path
    finally:
        workbook.close()


def _html_to_text(source: Path, output: Path):
    from html.parser import HTMLParser

    class TextExtractor(HTMLParser):
        SKIP = {"script", "style", "noscript", "svg"}

        def __init__(self):
            super().__init__()
            self.parts: list[str] = []
            self._skip = 0

        def handle_starttag(self, tag, attrs):
            if tag in self.SKIP:
                self._skip += 1

        def handle_endtag(self, tag):
            if tag in self.SKIP and self._skip:
                self._skip -= 1

        def handle_data(self, data):
            if not self._skip and data.strip():
                self.parts.append(data.strip())

    extractor = TextExtractor()
    extractor.feed(source.read_text(encoding="utf-8", errors="replace"))
    output.write_text(html.unescape("\n".join(extractor.parts)), encoding="utf-8")
    return output


# --------------------------------------------------
# DISPATCHER
# --------------------------------------------------

def convert_document(
    input_path: str | Path,
    target_format: str,
    work_dir: str | Path,
    _normalized: bool = False,
) -> Path:
    source = Path(input_path)
    work_dir = Path(work_dir)
    work_dir.mkdir(parents=True, exist_ok=True)

    if not source.is_file():
        raise ValueError("The uploaded file could not be found.")

    target = str(target_format).lower().strip().lstrip(".")
    aliases = {
        "jpeg": "jpg",
        "tif": "tiff",
        "word": "docx",
        "excel": "xlsx",
        "powerpoint": "pptx",
        "markdown": "md",
        "htm": "html",
        "text": "txt",
    }
    target = aliases.get(target, target)
    source_ext = source.suffix.lower()

    if target not in SUPPORTED_TARGETS:
        raise ValueError(f"The output format .{target} is not supported.")

    # Same-format copy
    if source_ext == f".{target}" or (source_ext == ".jpeg" and target == "jpg") or (source_ext == ".tif" and target == "tiff"):
        output = work_dir / f"converted.{target}"
        shutil.copy2(source, output)
        return output

    # PDF CONVERSIONS
    if source_ext == ".pdf":
        if target not in PDF_EXPORT_FORMATS:
            raise ValueError(f"PDF cannot currently be converted to .{target}.")
        if target == "docx":
            return _pdf_to_docx(source, work_dir / "converted.docx")
        if target == "pptx":
            return _pdf_to_pptx(source, work_dir / "converted.pptx")
        if target == "xlsx":
            return _pdf_to_xlsx(source, work_dir / "converted.xlsx")
        if target == "csv":
            return _pdf_to_csv(source, work_dir / "converted.csv")
        if target == "txt":
            return _pdf_to_text(source, work_dir / "converted.txt")
        if target == "md":
            return _pdf_to_markdown(source, work_dir / "converted.md")
        if target == "html":
            return _pdf_to_html(source, work_dir / "converted.html")
        if target in IMAGE_OUTPUTS:
            return _pdf_to_images(source, work_dir, target)
        if target == "odt":
            return _office_to_format(_pdf_to_docx(source, work_dir / "intermediate.docx"), "odt", work_dir)
        if target == "ods":
            return _office_to_format(_pdf_to_xlsx(source, work_dir / "intermediate.xlsx"), "ods", work_dir)
        if target == "odp":
            return _office_to_format(_pdf_to_pptx(source, work_dir / "intermediate.pptx"), "odp", work_dir)

    # IMAGE CONVERSIONS (now includes image -> image!)
    if source_ext in IMAGE_INPUTS:
        if target == "pdf":
            return _image_to_pdf(source, work_dir / "converted.pdf")
        if target == "docx":
            return _image_to_docx(source, work_dir / "converted.docx", work_dir)
        if target == "pptx":
            return _image_to_pptx(source, work_dir / "converted.pptx", work_dir)
        if target in IMAGE_OUTPUTS:
            return _image_to_image(source, work_dir / f"converted.{target}", target)

    # LEGACY / OPEN DOCUMENT NORMALIZATION (with recursion guard)
    normalize_formats = {
        ".doc": "docx", ".odt": "docx",
        ".xls": "xlsx", ".ods": "xlsx",
        ".ppt": "pptx", ".odp": "pptx",
    }
    if not _normalized and source_ext in normalize_formats and target != "pdf":
        normalized_format = normalize_formats[source_ext]
        intermediate = _office_to_format(source, normalized_format, work_dir)
        return convert_document(intermediate, target, work_dir, _normalized=True)

    # WORD CONVERSIONS
    if source_ext == ".docx":
        if target == "pdf":
            return _office_to_pdf(source, work_dir)
        if target == "xlsx":
            return _docx_to_xlsx(source, work_dir / "converted.xlsx")
        if target == "csv":
            return _xlsx_to_csv(_docx_to_xlsx(source, work_dir / "intermediate.xlsx"), work_dir)
        if target == "pptx":
            return _docx_to_pptx(source, work_dir / "converted.pptx")
        if target == "html":
            return _docx_to_html(source, work_dir / "converted.html")
        if target == "txt":
            from docx import Document
            doc = Document(str(source))
            output = work_dir / "converted.txt"
            output.write_text("\n".join(p.text for p in doc.paragraphs), encoding="utf-8")
            return output
        if target == "md":
            from docx import Document
            doc = Document(str(source))
            lines = []
            for p in doc.paragraphs:
                text = p.text.strip()
                if not text:
                    continue
                style = p.style.name.lower() if p.style else ""
                if "heading 1" in style:
                    lines.append(f"# {text}")
                elif "heading 2" in style:
                    lines.append(f"## {text}")
                elif "heading 3" in style:
                    lines.append(f"### {text}")
                else:
                    lines.append(text)
            output = work_dir / "converted.md"
            output.write_text("\n\n".join(lines), encoding="utf-8")
            return output
        if target == "odt":
            return _office_to_format(source, "odt", work_dir)

    # EXCEL CONVERSIONS
    if source_ext == ".xlsx":
        if target == "pdf":
            return _office_to_pdf(source, work_dir)
        if target == "docx":
            return _xlsx_to_docx(source, work_dir / "converted.docx")
        if target == "pptx":
            return _xlsx_to_pptx(source, work_dir / "converted.pptx")
        if target == "csv":
            return _xlsx_to_csv(source, work_dir)
        if target == "ods":
            return _office_to_format(source, "ods", work_dir)

    # POWERPOINT CONVERSIONS
    if source_ext == ".pptx":
        if target == "pdf":
            return _office_to_pdf(source, work_dir)
        if target == "docx":
            return _pptx_to_docx(source, work_dir / "converted.docx")
        if target == "xlsx":
            return _pptx_to_xlsx(source, work_dir / "converted.xlsx")
        if target == "odp":
            return _office_to_format(source, "odp", work_dir)

    # CSV CONVERSIONS
    if source_ext == ".csv":
        if target == "pdf":
            return _write_simple_pdf_from_text(source.read_text(encoding="utf-8-sig", errors="replace"), work_dir / "converted.pdf", title=source.stem)
        if target == "xlsx":
            return _csv_to_xlsx(source, work_dir / "converted.xlsx")
        if target == "json":
            return _csv_to_json(source, work_dir / "converted.json")
        if target == "md":
            return _csv_to_markdown(source, work_dir / "converted.md")
        if target == "docx":
            return _xlsx_to_docx(_csv_to_xlsx(source, work_dir / "intermediate.xlsx"), work_dir / "converted.docx")
        if target == "pptx":
            return _xlsx_to_pptx(_csv_to_xlsx(source, work_dir / "intermediate.xlsx"), work_dir / "converted.pptx")
        if target == "html":
            return _text_to_html(source, work_dir / "converted.html")
        if target == "txt":
            output = work_dir / "converted.txt"
            shutil.copy2(source, output)
            return output

    # JSON CONVERSIONS
    if source_ext == ".json":
        if target == "csv":
            return _json_to_csv(source, work_dir / "converted.csv")
        if target == "xml":
            return _json_to_xml(source, work_dir / "converted.xml")
        if target == "txt":
            output = work_dir / "converted.txt"
            shutil.copy2(source, output)
            return output
        if target == "html":
            return _text_to_html(source, work_dir / "converted.html")
        if target == "pdf":
            return _write_simple_pdf_from_text(source.read_text(encoding="utf-8", errors="replace"), work_dir / "converted.pdf", title=source.stem)

    # XML CONVERSIONS
    if source_ext == ".xml":
        if target == "txt":
            output = work_dir / "converted.txt"
            shutil.copy2(source, output)
            return output
        if target == "html":
            return _text_to_html(source, work_dir / "converted.html")
        if target == "pdf":
            return _write_simple_pdf_from_text(source.read_text(encoding="utf-8", errors="replace"), work_dir / "converted.pdf", title=source.stem)

    # TEXT & MARKDOWN CONVERSIONS
    if source_ext in {".txt", ".md"}:
        if target == "pdf":
            return _office_to_pdf(source, work_dir)
        if target == "docx":
            return _text_to_docx(source, work_dir / "converted.docx")
        if target == "html":
            return _text_to_html(source, work_dir / "converted.html", is_markdown=(source_ext == ".md"))
        if target == "txt":
            output = work_dir / "converted.txt"
            shutil.copy2(source, output)
            return output
        if target == "md":
            output = work_dir / "converted.md"
            shutil.copy2(source, output)
            return output
        if target == "pptx":
            return _docx_to_pptx(_text_to_docx(source, work_dir / "intermediate.docx"), work_dir / "converted.pptx")

    # HTML CONVERSIONS
    if source_ext in {".html", ".htm"}:
        if target == "pdf":
            return _office_to_pdf(source, work_dir)
        if target == "docx":
            return _office_to_format(source, "docx", work_dir)
        if target == "txt":
            return _html_to_text(source, work_dir / "converted.txt")
        if target == "md":
            txt_path = _html_to_text(source, work_dir / "intermediate.txt")
            output = work_dir / "converted.md"
            shutil.copy2(txt_path, output)
            return output

    raise ValueError(
        f"Conversion from {source_ext or 'unknown'} to .{target} is not supported yet."
    )
