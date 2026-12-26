"""Render structured report sections into chat artifact files."""

import io
import json
import logging
import os
import re
from dataclasses import dataclass
from typing import Any, cast

import yaml

logger = logging.getLogger(__name__)

FORMAT_EXTENSIONS = {
    "docx": "docx",
    "xlsx": "xlsx",
    "pdf": "pdf",
    "markdown": "md",
    "yaml": "yaml",
    "json": "json",
}

FORMAT_MEDIA_TYPES = {
    "docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    "xlsx": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    "pdf": "application/pdf",
    "markdown": "text/markdown",
    "yaml": "application/yaml",
    "json": "application/json",
}

SECTION_TYPES = {"heading", "paragraph", "bullets", "table", "code"}

MAX_SECTIONS = 200
MAX_TEXT_CHARS = 20000
MAX_TABLE_ROWS = 1000
MAX_TABLE_COLUMNS = 50
MAX_PREVIEW_BYTES = 256 * 1024


class ReportRenderError(Exception):
    """The structured report cannot be rendered."""


@dataclass(frozen=True)
class RenderedReport:
    """One rendered report and its preview data."""

    format: str
    name: str
    media_type: str
    extension: str
    data: bytes
    preview: dict[str, Any]


def _text(value: Any, *, label: str, allow_empty: bool = False) -> str:
    if not isinstance(value, str):
        raise ReportRenderError(f"{label} must be a string")

    text = value.strip()
    if not text and not allow_empty:
        raise ReportRenderError(f"{label} must not be empty")

    if len(text) > MAX_TEXT_CHARS:
        raise ReportRenderError(f"{label} exceeds {MAX_TEXT_CHARS} characters")

    if "\x00" in text:
        raise ReportRenderError(f"{label} contains a null byte")

    return text


def _string_list(value: Any, *, label: str) -> list[str]:
    if not isinstance(value, list) or not value:
        raise ReportRenderError(f"{label} must be a non-empty array")

    if len(value) > MAX_TABLE_COLUMNS:
        raise ReportRenderError(f"{label} has too many entries")

    items: list[str] = []
    for item in value:
        if not isinstance(item, str):
            if isinstance(item, (int, float, bool)):
                item = str(item)
            else:
                raise ReportRenderError(f"{label} entries must be strings")
        items.append(item)

    return items


def normalize_sections(sections: Any) -> list[dict[str, Any]]:
    """Validate and normalize the report section list."""
    if not isinstance(sections, list) or not sections:
        raise ReportRenderError("sections must be a non-empty array")

    if len(sections) > MAX_SECTIONS:
        raise ReportRenderError(f"sections exceeds {MAX_SECTIONS} entries")

    normalized: list[dict[str, Any]] = []

    for index, section in enumerate(sections):
        if not isinstance(section, dict):
            raise ReportRenderError(f"sections[{index}] must be an object")

        section_type = section.get("type")
        if section_type not in SECTION_TYPES:
            raise ReportRenderError(f"sections[{index}] has an unknown type")

        if section_type == "heading":
            level = section.get("level", 1)
            if not isinstance(level, int) or level not in (1, 2, 3):
                raise ReportRenderError(f"sections[{index}].level must be 1, 2, or 3")

            normalized.append(
                {
                    "type": "heading",
                    "text": _text(section.get("text"), label=f"sections[{index}].text"),
                    "level": level,
                }
            )
        elif section_type == "paragraph":
            normalized.append(
                {
                    "type": "paragraph",
                    "text": _text(section.get("text"), label=f"sections[{index}].text"),
                }
            )
        elif section_type == "bullets":
            items = section.get("items")
            if not isinstance(items, list) or not items:
                raise ReportRenderError(
                    f"sections[{index}].items must be a non-empty array"
                )
            normalized.append(
                {
                    "type": "bullets",
                    "items": [
                        _text(item, label=f"sections[{index}].items") for item in items
                    ],
                }
            )
        elif section_type == "table":
            columns = _string_list(
                section.get("columns"), label=f"sections[{index}].columns"
            )
            rows = section.get("rows")
            if not isinstance(rows, list) or not rows:
                raise ReportRenderError(
                    f"sections[{index}].rows must be a non-empty array"
                )
            if len(rows) > MAX_TABLE_ROWS:
                raise ReportRenderError(f"sections[{index}].rows has too many entries")

            normalized_rows: list[list[str]] = []
            for row_index, row in enumerate(rows):
                if not isinstance(row, list):
                    raise ReportRenderError(
                        f"sections[{index}].rows[{row_index}] must be an array"
                    )

                cells = [
                    str(cell) if isinstance(cell, (int, float, bool)) else cell
                    for cell in row
                ]
                if not all(isinstance(cell, str) for cell in cells):
                    raise ReportRenderError(
                        f"sections[{index}].rows[{row_index}] cells must be strings"
                    )

                cells = cells[: len(columns)]
                while len(cells) < len(columns):
                    cells.append("")

                normalized_rows.append(cells)

            normalized.append(
                {
                    "type": "table",
                    "columns": columns,
                    "rows": normalized_rows,
                }
            )
        else:
            code = {
                "type": "code",
                "text": _text(
                    section.get("text"),
                    label=f"sections[{index}].text",
                    allow_empty=True,
                ),
            }
            language = section.get("language")
            if isinstance(language, str) and language.strip():
                code["language"] = language.strip()[:40]
            normalized.append(code)

    return normalized


def _file_stem(title: str, file_name: str | None, extension: str) -> str:
    candidate = file_name or title
    candidate = os.path.splitext(candidate)[0]
    candidate = re.sub(r"[^A-Za-z0-9._ -]+", "-", candidate)
    candidate = re.sub(r"\s+", " ", candidate).strip(" .-_")
    if not candidate:
        candidate = "report"
    return candidate[:80]


def _fit_text_preview(text: str) -> str:
    encoded = text.encode("utf-8")
    if len(encoded) <= MAX_PREVIEW_BYTES:
        return text

    low, high = 0, len(text)
    while low < high:
        middle = (low + high + 1) // 2
        if len(text[:middle].encode("utf-8")) <= MAX_PREVIEW_BYTES:
            low = middle
        else:
            high = middle - 1

    return text[:low]


def _preview_size(preview: dict[str, Any]) -> int:
    return len(json.dumps(preview, ensure_ascii=False, default=str).encode("utf-8"))


def _fit_structured_preview(preview: dict[str, Any]) -> dict[str, Any]:
    if _preview_size(preview) <= MAX_PREVIEW_BYTES:
        return preview

    trimmed = dict(preview)
    blocks = trimmed.get("blocks")
    if isinstance(blocks, list):
        while blocks and _preview_size(trimmed) > MAX_PREVIEW_BYTES:
            if len(blocks) > 1:
                blocks = blocks[: len(blocks) // 2]
            else:
                first = dict(blocks[0])
                text = first.get("text")
                if isinstance(text, str) and text:
                    first["text"] = text[: max(1, len(text) // 2)]
                    blocks = [first]
                else:
                    blocks = []
            trimmed["blocks"] = blocks

    sheets = trimmed.get("sheets")
    if isinstance(sheets, list):
        while sheets and _preview_size(trimmed) > MAX_PREVIEW_BYTES:
            # mypy does not carry the isinstance narrowing into the lambda
            largest = max(
                range(len(sheets)),
                key=lambda i: len(
                    cast(list[dict[str, Any]], sheets)[i].get("rows", [])
                ),
            )
            rows = sheets[largest].get("rows", [])
            sheets = list(sheets)
            if len(rows) > 1:
                updated = dict(sheets[largest])
                updated["rows"] = rows[: len(rows) // 2]
                sheets[largest] = updated
            else:
                sheets = sheets[:largest] + sheets[largest + 1 :]
            trimmed["sheets"] = sheets

    if _preview_size(trimmed) > MAX_PREVIEW_BYTES:
        return {
            "format": preview.get("format"),
            "title": preview.get("title"),
            "truncated": True,
        }

    return trimmed


def _render_docx(title: str, sections: list[dict[str, Any]]) -> bytes:
    from docx import Document
    from docx.shared import Pt

    document = Document()
    document.add_heading(title, level=0)

    for section in sections:
        if section["type"] == "heading":
            document.add_heading(section["text"], level=section["level"])
        elif section["type"] == "paragraph":
            document.add_paragraph(section["text"])
        elif section["type"] == "bullets":
            for item in section["items"]:
                document.add_paragraph(item, style="List Bullet")
        elif section["type"] == "table":
            columns = section["columns"]
            table = document.add_table(rows=1, cols=len(columns))
            table.style = "Table Grid"
            for index, column in enumerate(columns):
                cell = table.rows[0].cells[index]
                cell.text = column
                for run in cell.paragraphs[0].runs:
                    run.bold = True
            for row in section["rows"]:
                cells = table.add_row().cells
                for index, value in enumerate(row):
                    cells[index].text = value
        else:
            paragraph = document.add_paragraph()
            run = paragraph.add_run(section["text"])
            run.font.name = "Consolas"
            run.font.size = Pt(9)

    buffer = io.BytesIO()
    document.save(buffer)
    return buffer.getvalue()


def _render_xlsx(
    title: str, sections: list[dict[str, Any]]
) -> tuple[bytes, list[dict[str, Any]]]:
    from openpyxl import Workbook
    from openpyxl.styles import Font

    workbook = Workbook()
    summary_rows: list[list[str]] = []
    tables: list[dict[str, Any]] = []
    current_heading = ""

    for section in sections:
        if section["type"] == "heading":
            current_heading = section["text"]
            summary_rows.append([section["text"]])
        elif section["type"] == "paragraph":
            summary_rows.append([section["text"]])
        elif section["type"] == "bullets":
            summary_rows.extend([[f"- {item}"] for item in section["items"]])
        elif section["type"] == "table":
            tables.append(
                {
                    "name": current_heading or f"Table {len(tables) + 1}",
                    "columns": section["columns"],
                    "rows": section["rows"],
                }
            )
        else:
            summary_rows.extend(
                [[line] for line in section["text"].splitlines() or [""]]
            )

    used_names: set[str] = set()

    def unique_sheet_name(name: str, fallback: str) -> str:
        sanitized = re.sub(r"[\[\]:*?/\\]+", "-", name).strip() or fallback
        sanitized = sanitized[:31]
        candidate = sanitized
        counter = 2
        while candidate in used_names:
            suffix = f" {counter}"
            candidate = f"{sanitized[: 31 - len(suffix)]}{suffix}"
            counter += 1
        used_names.add(candidate)
        return candidate

    preview_sheets: list[dict[str, Any]] = []

    if summary_rows:
        sheet = workbook.active
        sheet.title = unique_sheet_name("Report", "Report")
        sheet.cell(row=1, column=1, value=title).font = Font(bold=True, size=14)
        for row_index, row in enumerate(summary_rows, start=3):
            sheet.cell(row=row_index, column=1, value=row[0])
        preview_sheets.append(
            {
                "name": sheet.title,
                "columns": ["Content"],
                "rows": summary_rows,
            }
        )
    else:
        workbook.remove(workbook.active)

    for table in tables:
        sheet_name = unique_sheet_name(
            table["name"], f"Table {len(preview_sheets) + 1}"
        )
        sheet = workbook.create_sheet(sheet_name)
        for column_index, column in enumerate(table["columns"], start=1):
            cell = sheet.cell(row=1, column=column_index, value=column)
            cell.font = Font(bold=True)
        for row_index, row in enumerate(table["rows"], start=2):
            for column_index, value in enumerate(row, start=1):
                sheet.cell(row=row_index, column=column_index, value=value)
        preview_sheets.append(
            {
                "name": sheet_name,
                "columns": table["columns"],
                "rows": table["rows"],
            }
        )

    if not preview_sheets:
        sheet = workbook.active
        sheet.title = "Report"
        sheet.cell(row=1, column=1, value=title).font = Font(bold=True, size=14)
        preview_sheets.append({"name": "Report", "columns": ["Content"], "rows": []})

    buffer = io.BytesIO()
    workbook.save(buffer)
    return buffer.getvalue(), preview_sheets


def _render_pdf(title: str, sections: list[dict[str, Any]]) -> bytes:
    from xml.sax.saxutils import escape

    from reportlab.lib import colors
    from reportlab.lib.pagesizes import letter
    from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
    from reportlab.lib.units import inch
    from reportlab.platypus import (
        ListFlowable,
        ListItem,
        Paragraph,
        Preformatted,
        SimpleDocTemplate,
        Spacer,
        Table,
        TableStyle,
    )

    buffer = io.BytesIO()
    document = SimpleDocTemplate(
        buffer,
        pagesize=letter,
        title=title,
        leftMargin=0.75 * inch,
        rightMargin=0.75 * inch,
        topMargin=0.75 * inch,
        bottomMargin=0.75 * inch,
    )

    styles = getSampleStyleSheet()
    code_style = ParagraphStyle(
        "Code",
        parent=styles["Code"],
        fontName="Courier",
        fontSize=8,
        leading=10,
        backColor=colors.whitesmoke,
        borderPadding=4,
        spaceAfter=8,
    )

    story: list[Any] = [Paragraph(escape(title), styles["Title"]), Spacer(1, 12)]

    for section in sections:
        if section["type"] == "heading":
            style = styles.get(f"Heading{section['level']}", styles["Heading1"])
            story.append(Paragraph(escape(section["text"]), style))
        elif section["type"] == "paragraph":
            story.append(
                Paragraph(
                    escape(section["text"]).replace("\n", "<br/>"),
                    styles["BodyText"],
                )
            )
            story.append(Spacer(1, 6))
        elif section["type"] == "bullets":
            story.append(
                ListFlowable(
                    [
                        ListItem(
                            Paragraph(escape(item), styles["BodyText"]),
                            leftIndent=12,
                        )
                        for item in section["items"]
                    ],
                    bulletType="bullet",
                )
            )
            story.append(Spacer(1, 6))
        elif section["type"] == "table":
            data = [
                [
                    Paragraph(f"<b>{escape(column)}</b>", styles["BodyText"])
                    for column in section["columns"]
                ]
            ]
            data.extend(
                [
                    [Paragraph(escape(cell), styles["BodyText"]) for cell in row]
                    for row in section["rows"]
                ]
            )
            table = Table(data, repeatRows=1)
            table.setStyle(
                TableStyle(
                    [
                        ("GRID", (0, 0), (-1, -1), 0.5, colors.grey),
                        ("BACKGROUND", (0, 0), (-1, 0), colors.lightgrey),
                        ("VALIGN", (0, 0), (-1, -1), "TOP"),
                    ]
                )
            )
            story.append(table)
            story.append(Spacer(1, 8))
        else:
            story.append(Preformatted(section["text"], code_style))
            story.append(Spacer(1, 6))

    document.build(story)
    return buffer.getvalue()


def _render_text(format: str, title: str, sections: list[dict[str, Any]]) -> str:
    if format == "markdown":
        lines = [f"# {title}", ""]
        for section in sections:
            if section["type"] == "heading":
                lines.extend(["#" * (section["level"] + 1) + f" {section['text']}", ""])
            elif section["type"] == "paragraph":
                lines.extend([section["text"], ""])
            elif section["type"] == "bullets":
                lines.extend([f"- {item}" for item in section["items"]])
                lines.append("")
            elif section["type"] == "table":
                lines.append("| " + " | ".join(section["columns"]) + " |")
                lines.append(
                    "| " + " | ".join("---" for _ in section["columns"]) + " |"
                )
                for row in section["rows"]:
                    lines.append("| " + " | ".join(row) + " |")
                lines.append("")
            else:
                language = section.get("language", "")
                lines.extend([f"```{language}", section["text"], "```", ""])
        return "\n".join(lines).rstrip() + "\n"

    payload = {"title": title, "sections": sections}
    if format == "json":
        return json.dumps(payload, ensure_ascii=False, indent=2) + "\n"

    return cast(str, yaml.safe_dump(payload, allow_unicode=True, sort_keys=False))


def render_report(
    format: str,
    title: str,
    sections: Any,
    file_name: str | None = None,
) -> RenderedReport:
    """Render one structured report to bytes and preview data."""
    if format not in FORMAT_EXTENSIONS:
        raise ReportRenderError("Unsupported report format")

    title_text = _text(title, label="title")
    if len(title_text) > 200:
        raise ReportRenderError("title exceeds 200 characters")

    if file_name is not None and not isinstance(file_name, str):
        raise ReportRenderError("file_name must be a string")

    normalized = normalize_sections(sections)
    extension = FORMAT_EXTENSIONS[format]
    stem = _file_stem(title_text, file_name, extension)
    name = f"{stem}.{extension}"[:200]

    preview: dict[str, Any]
    data: bytes

    try:
        if format == "docx":
            data = _render_docx(title_text, normalized)
            preview = {"format": "docx", "title": title_text, "blocks": normalized}
        elif format == "xlsx":
            data, sheets = _render_xlsx(title_text, normalized)
            preview = {"format": "xlsx", "title": title_text, "sheets": sheets}
        elif format == "pdf":
            data = _render_pdf(title_text, normalized)
            preview = {"format": "pdf", "title": title_text}
        else:
            text = _render_text(format, title_text, normalized)
            data = text.encode("utf-8")
            preview = {
                "format": format,
                "title": title_text,
                "text": _fit_text_preview(text),
            }
    except ReportRenderError:
        raise
    except Exception as err:
        logger.exception("Failed to render %s report", format)
        raise ReportRenderError(f"Failed to render {format} report") from err

    if len(data) > 20 * 1024 * 1024:
        raise ReportRenderError("Rendered report exceeds the single file size limit")

    return RenderedReport(
        format=format,
        name=name,
        media_type=FORMAT_MEDIA_TYPES[format],
        extension=extension,
        data=data,
        preview=_fit_structured_preview(preview),
    )
