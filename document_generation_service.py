from __future__ import annotations

import json
import re
import subprocess
import xml.etree.ElementTree as ET
import zipfile
from pathlib import Path

from ai_router import complete_text
from document_conversion_service import _write_simple_pdf_from_text, get_libreoffice_path


SUPPORTED_FORMATS = {
    "txt", "md", "html", "htm", "csv", "json", "xml", "rtf",
    "docx", "doc", "odt",
    "xlsx", "xls", "ods",
    "pptx", "ppt", "odp",
    "pdf", "zip",
}

ALIASES = {
    "word": "docx",
    "excel": "xlsx",
    "powerpoint": "pptx",
    "markdown": "md",
    "htm": "html",
    "text": "txt",
}

STRUCTURED_FORMATS = {
    "docx", "doc", "odt",
    "xlsx", "xls", "ods",
    "pptx", "ppt", "odp",
    "pdf",
}


def _clean_name(value: str) -> str:
    value = Path(str(value or "")).name
    value = re.sub(r"[^A-Za-z0-9._-]+", "_", value)
    value = value.strip("._-")
    return value[:80] or "generated_file"


def _strip_code_fence(text: str) -> str:
    return re.sub(
        r"^```(?:json|xml|csv|html|markdown|md|txt)?\s*|\s*```$",
        "",
        (text or "").strip(),
        flags=re.IGNORECASE,
    ).strip()


def _parse_json_response(text: str) -> dict:
    """Parse structured JSON content returned by the AI."""
    text = _strip_code_fence(text)

    try:
        result = json.loads(text)
    except json.JSONDecodeError:
        start = text.find("{")
        end = text.rfind("}")
        if start < 0 or end <= start:
            raise ValueError("The AI did not return valid structured document content.")
        try:
            result = json.loads(text[start:end + 1])
        except json.JSONDecodeError as exc:
            raise ValueError("The AI returned malformed document content. Please retry.") from exc

    if not isinstance(result, dict):
        raise ValueError("The generated document structure is invalid.")
    return result


def _generate_content(prompt: str, target_format: str):
    if target_format in STRUCTURED_FORMATS:
        system_prompt = """
You are Aethery's professional document-generation engine.

Create useful, complete, well-organized content based on the user's request.
Return ONLY valid JSON with no Markdown fences or extra prose.

Use this structure:
{
  "title": "Document title",
  "subtitle": "Optional subtitle",
  "paragraphs": ["Opening paragraph"],
  "sections": [{"heading": "Section heading", "paragraphs": ["Text"], "bullets": ["Point"]}],
  "tables": [{"title": "Table title", "headers": ["Col 1", "Col 2"], "rows": [["V1", "V2"]]}],
  "sheets": [{"name": "Sheet1", "headers": ["Col 1", "Col 2"], "rows": [["V1", "V2"]]}],
  "slides": [{"title": "Slide title", "bullets": ["Point"], "notes": "Optional notes"}]
}
"""
        user_prompt = f"Create content suitable for a .{target_format} file.\n\nUser request:\n{prompt}"
        return _parse_json_response(complete_text(system_prompt, user_prompt))

    system_prompt = (
        "You are Aethery's file-generation engine. "
        "Generate the actual contents of the requested file. "
        "Return ONLY the file contents with no introduction or Markdown code fences."
    )
    user_prompt = f"Generate the contents of a .{target_format} file.\n\nUser request:\n{prompt}"
    answer = complete_text(system_prompt, user_prompt)
    if not isinstance(answer, str) or not answer.strip():
        raise ValueError("The AI returned empty file content.")
    return _strip_code_fence(answer) if target_format in {"json", "xml", "csv", "html"} else answer.strip()


def _write_text(content: str, output: Path) -> Path:
    output.write_text(content, encoding="utf-8")
    return output


def _write_rtf(content: str, output: Path) -> Path:
    escaped = content.replace("\\", r"\\").replace("{", r"\{").replace("}", r"\}")
    escaped = escaped.replace("\n", r"\par " + "\n")
    document = r"{\rtf1\ansi\deff0{\fonttbl{\f0 Arial;}}\f0\fs22 " + escaped + "}"
    return _write_text(document, output)


def _structured_to_plain_text(data: dict) -> str:
    """Flatten structured document JSON into readable text for PDF fallback."""
    parts: list[str] = []
    if data.get("title"):
        parts.append(str(data["title"]).upper())
    if data.get("subtitle"):
        parts.append(str(data["subtitle"]))
    if parts:
        parts.append("")
    for p in data.get("paragraphs", []):
        parts.append(str(p))
        parts.append("")
    for section in data.get("sections", []):
        if not isinstance(section, dict):
            continue
        if section.get("heading"):
            parts.append(str(section["heading"]))
            parts.append("-" * min(60, len(str(section["heading"]))))
        for p in section.get("paragraphs", []):
            parts.append(str(p))
        for b in section.get("bullets", []):
            parts.append(f"  - {b}")
        parts.append("")
    for table in data.get("tables", []):
        if not isinstance(table, dict):
            continue
        if table.get("title"):
            parts.append(str(table["title"]))
        headers = [str(h) for h in (table.get("headers") or [])]
        if headers:
            parts.append(" | ".join(headers))
        for row in table.get("rows", []):
            if isinstance(row, (list, tuple)):
                parts.append(" | ".join(str(v) for v in row))
        parts.append("")
    return "\n".join(parts).strip() or "Generated Document"


def _write_docx(data: dict, output: Path) -> Path:
    from docx import Document
    from docx.shared import Inches

    document = Document()
    section = document.sections[0]
    section.top_margin = Inches(0.7)
    section.bottom_margin = Inches(0.7)

    title = str(data.get("title") or "Generated Document")
    document.add_heading(title, level=0)

    if data.get("subtitle"):
        document.add_paragraph(str(data["subtitle"]))

    for paragraph in data.get("paragraphs", []):
        document.add_paragraph(str(paragraph))

    for item in data.get("sections", []):
        if not isinstance(item, dict):
            continue
        if item.get("heading"):
            document.add_heading(str(item["heading"]), level=1)
        for paragraph in item.get("paragraphs", []):
            document.add_paragraph(str(paragraph))
        for bullet in item.get("bullets", []):
            document.add_paragraph(str(bullet), style="List Bullet")

    for table_data in data.get("tables", []):
        if not isinstance(table_data, dict):
            continue
        if table_data.get("title"):
            document.add_heading(str(table_data["title"]), level=2)
        headers = table_data.get("headers")
        rows = table_data.get("rows")
        if not isinstance(headers, list) or not headers:
            continue
        table = document.add_table(rows=1, cols=len(headers))
        table.style = "Table Grid"
        for index, header in enumerate(headers):
            table.rows[0].cells[index].text = str(header)
        if isinstance(rows, list):
            for row in rows:
                if not isinstance(row, (list, tuple)):
                    continue
                cells = table.add_row().cells
                for index, value in enumerate(row[:len(headers)]):
                    cells[index].text = str(value)

    # Fixed: removed bug that overwrote every Heading's font size down to 10pt
    document.save(str(output))
    return output


def _write_xlsx(data: dict, output: Path) -> Path:
    from openpyxl import Workbook
    from openpyxl.styles import Alignment, Font, PatternFill
    from openpyxl.utils import get_column_letter

    workbook = Workbook()
    workbook.remove(workbook.active)

    sheets = data.get("sheets")
    if not isinstance(sheets, list) or not sheets:
        sheets = [{
            "name": "Generated Data",
            "headers": ["Content"],
            "rows": [[p] for p in data.get("paragraphs", [])],
        }]

    for sheet_data in sheets:
        if not isinstance(sheet_data, dict):
            continue
        name = _clean_name(str(sheet_data.get("name") or "Sheet"))[:31]
        name = re.sub(r"[\[\]:*?/\\]", "_", name) or "Sheet"
        original_name = name
        counter = 1
        while name in workbook.sheetnames:
            suffix = f"_{counter}"
            name = original_name[:31 - len(suffix)] + suffix
            counter += 1

        sheet = workbook.create_sheet(name)
        headers = sheet_data.get("headers")
        rows = sheet_data.get("rows")

        if isinstance(headers, list) and headers:
            sheet.append([
                h if isinstance(h, (str, int, float, bool, type(None))) else str(h)
                for h in headers
            ])
            for cell in sheet[1]:
                cell.font = Font(bold=True, color="FFFFFF")
                cell.fill = PatternFill("solid", fgColor="334155")
                cell.alignment = Alignment(vertical="center", wrap_text=True)

        if isinstance(rows, list):
            for row in rows:
                if not isinstance(row, (list, tuple)):
                    row = [row]
                sheet.append([
                    v if isinstance(v, (str, int, float, bool, type(None))) else str(v)
                    for v in row
                ])

        sheet.freeze_panes = "A2"
        for column in sheet.columns:
            letter = get_column_letter(column[0].column)
            max_length = max((len(str(cell.value or "")) for cell in column), default=10)
            sheet.column_dimensions[letter].width = min(max(max_length + 2, 12), 45)

    if not workbook.sheetnames:
        workbook.create_sheet("Sheet1")

    workbook.save(str(output))
    return output


def _write_pptx(data: dict, output: Path) -> Path:
    from pptx import Presentation
    from pptx.util import Inches, Pt

    presentation = Presentation()
    presentation.slide_width = Inches(13.333)
    presentation.slide_height = Inches(7.5)

    slides = data.get("slides")
    if not isinstance(slides, list) or not slides:
        slides = [{"title": data.get("title", "Generated Presentation"), "bullets": data.get("paragraphs", [])}]

    for slide_data in slides:
        if not isinstance(slide_data, dict):
            continue
        slide = presentation.slides.add_slide(presentation.slide_layouts[1])
        if slide.shapes.title is not None:
            slide.shapes.title.text = str(slide_data.get("title") or " ")
        body = slide.placeholders[1].text_frame
        body.clear()
        bullets = slide_data.get("bullets")
        if not isinstance(bullets, list) or not bullets:
            bullets = [slide_data["notes"]] if slide_data.get("notes") else []
        for index, bullet in enumerate(bullets):
            paragraph = body.paragraphs[0] if index == 0 else body.add_paragraph()
            paragraph.text = str(bullet)
            paragraph.level = 0
            paragraph.font.size = Pt(22)

    presentation.save(str(output))
    return output


def _run_libreoffice(source: Path, target_format: str) -> Path:
    executable = get_libreoffice_path()
    if not executable:
        raise RuntimeError(
            "LibreOffice was not found on the machine running Aethery. "
            "Install LibreOffice or configure AETHERY_LIBREOFFICE_PATH."
        )

    output_dir = source.parent
    profile_dir = output_dir / f"lo_generate_{target_format}"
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
        raise RuntimeError("File generation timed out during Office conversion.") from exc

    output = output_dir / f"{source.stem}.{target_format}"
    if result.returncode != 0 or not output.is_file():
        details = (result.stderr or result.stdout or "").strip()
        raise RuntimeError(f"LibreOffice could not create the .{target_format} file. {details[:400]}")
    return output


def _write_zip(source: Path, output: Path) -> Path:
    with zipfile.ZipFile(output, "w", compression=zipfile.ZIP_DEFLATED) as archive:
        archive.write(source, arcname=source.name)
    return output


def generate_document_from_data(
    content,
    target_format: str,
    work_dir: str | Path,
    filename: str | None = None,
) -> Path:
    """Create a downloadable file directly from provided content or structured dict."""
    target = str(target_format).lower().strip().lstrip(".")
    target = ALIASES.get(target, target)
    if target not in SUPPORTED_FORMATS:
        raise ValueError(
            "Unsupported generation format. Supported formats: "
            + ", ".join(sorted(SUPPORTED_FORMATS))
        )

    work_dir = Path(work_dir)
    work_dir.mkdir(parents=True, exist_ok=True)
    base_name = Path(_clean_name(filename or "aethery_generated")).stem or "aethery_generated"

    if target == "zip":
        text = content if isinstance(content, str) else json.dumps(content, ensure_ascii=False, indent=2)
        source = _write_text(text, work_dir / f"{base_name}.md")
        return _write_zip(source, work_dir / f"{base_name}.zip")

    if target in {"txt", "md", "html", "csv", "json", "xml"}:
        output = work_dir / f"{base_name}.{target}"
        text = content if isinstance(content, str) else json.dumps(content, ensure_ascii=False, indent=2)
        text = _strip_code_fence(text) if target in {"json", "xml", "csv", "html"} else text

        if target == "json":
            try:
                parsed = json.loads(text)
            except json.JSONDecodeError as exc:
                raise ValueError("The AI generated invalid JSON. Please retry.") from exc
            text = json.dumps(parsed, ensure_ascii=False, indent=2)
        elif target == "xml":
            try:
                ET.fromstring(text)
            except ET.ParseError as exc:
                raise ValueError("The AI generated invalid XML. Please retry.") from exc
        elif target == "html" and "<html" not in text.lower():
            text = (
                '<!DOCTYPE html><html lang="en"><head><meta charset="UTF-8">'
                "<title>Generated by Aethery</title></head><body>"
                + text
                + "</body></html>"
            )
        return _write_text(text, output)

    if target == "rtf":
        text = content if isinstance(content, str) else _structured_to_plain_text(content)
        return _write_rtf(text, work_dir / f"{base_name}.rtf")

    data = content if isinstance(content, dict) else {"title": base_name, "paragraphs": [str(content)]}

    if target == "pdf":
        # Try LibreOffice DOCX->PDF when available, otherwise pure-Python PDF fallback
        if get_libreoffice_path() is not None:
            try:
                modern = _write_docx(data, work_dir / f"{base_name}.docx")
                return _run_libreoffice(modern, "pdf")
            except Exception:
                pass
        return _write_simple_pdf_from_text(
            _structured_to_plain_text(data),
            work_dir / f"{base_name}.pdf",
            title=str(data.get("title") or ""),
        )

    if target in {"docx", "doc", "odt"}:
        modern = _write_docx(data, work_dir / f"{base_name}.docx")
        return modern if target == "docx" else _run_libreoffice(modern, target)

    if target in {"xlsx", "xls", "ods"}:
        modern = _write_xlsx(data, work_dir / f"{base_name}.xlsx")
        return modern if target == "xlsx" else _run_libreoffice(modern, target)

    if target in {"pptx", "ppt", "odp"}:
        modern = _write_pptx(data, work_dir / f"{base_name}.pptx")
        return modern if target == "pptx" else _run_libreoffice(modern, target)

    raise ValueError(f"Generation for .{target} is not implemented.")


def generate_document(
    prompt: str,
    target_format: str,
    work_dir: str | Path,
    filename: str | None = None,
) -> Path:
    """Generate a downloadable file using Aethery's existing AI router."""
    if not isinstance(prompt, str) or not prompt.strip():
        raise ValueError("Please enter a description of the file.")
    if len(prompt) > 12000:
        raise ValueError("The generation prompt cannot exceed 12,000 characters.")

    target = str(target_format).lower().strip().lstrip(".")
    target = ALIASES.get(target, target)
    if target not in SUPPORTED_FORMATS:
        raise ValueError(
            "Unsupported generation format. Supported formats: "
            + ", ".join(sorted(SUPPORTED_FORMATS))
        )

    gen_target = "md" if target == "zip" else target
    content = _generate_content(prompt, gen_target)
    return generate_document_from_data(content, target, work_dir, filename=filename)
