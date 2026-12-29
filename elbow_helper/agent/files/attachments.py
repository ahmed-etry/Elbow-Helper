"""Authorized Discord attachment acquisition and bounded import artifacts."""

from __future__ import annotations

import asyncio
import csv
from contextlib import ExitStack, closing
from datetime import date, datetime, time, timedelta, timezone
import hashlib
import io
import logging
import math
from pathlib import PurePosixPath
import posixpath
import re
from threading import Lock
from time import monotonic
from typing import Any
from zipfile import BadZipFile, ZIP_DEFLATED, ZIP_STORED, ZipFile

from defusedxml.ElementTree import fromstring
from openpyxl import load_workbook
from openpyxl.utils import get_column_letter
from PIL import Image, ImageOps
import pypdfium2 as pdfium
import xlrd

from elbow_helper.infrastructure.ai.agent import AgentImage
from .html_text import visible_html_text

from .contracts import (
    MAX_CSV_BYTES,
    MAX_CSV_ROWS,
    MAX_CSV_CELL_CHARACTERS,
    MAX_XLSX_BYTES,
    MAX_XLSX_UNCOMPRESSED_BYTES,
    MAX_XLSX_ARCHIVE_ENTRIES,
    MAX_XLSX_SHEETS,
    MAX_XLSX_ROWS,
    MAX_XLSX_COLUMNS,
    MAX_XLSX_CELLS,
    MAX_XLSX_CELL_CHARACTERS,
    MAX_XLSX_PARSE_SECONDS,
    MAX_TEXT_CHARACTERS,
    MAX_TEXT_LINES,
    MAX_TEXT_LINE_CHARACTERS,
    SUPPORTED_CSV_CONTENT_TYPES,
    DELIMITERS,
    SUPPORTED_XLSX_CONTENT_TYPES,
    DOCUMENT_TYPES,
    document_size_limit,
    supported_text_type,
    TEXT_EXTENSIONS,
    REQUIRED_XLSX_PARTS,
    UNSUPPORTED_XLSX_PATH_PARTS,
    AttachmentValidationError,
    TextImportArtifact,
    CsvImportArtifact,
    XlsxSheet,
    XlsxImportArtifact,
    validate_shape,
    table_issues,
    unsupported_text_control,
    safe_filename,
)


LOGGER = logging.getLogger(__name__)
# PDFium cannot run concurrent calls, even for different documents.
_PDF_LOCK = Lock()
_MAX_PDF_PAGES = 250
_IMAGE_EDGE = 1600


def attachment_metadata(message: Any) -> tuple[dict[str, Any], ...]:
    result = []
    for attachment in getattr(message, "attachments", ()):
        attachment_id = getattr(attachment, "id", None)
        size = getattr(attachment, "size", None)
        if type(attachment_id) is not int or attachment_id <= 0:
            continue
        result.append({
            "attachment_id": attachment_id,
            "filename": str(getattr(attachment, "filename", "")),
            "content_type": getattr(attachment, "content_type", None),
            "size": size if type(size) is int and size >= 0 else None,
        })
    return tuple(result)


async def acquire_csv_attachment(
    message: Any, attachment_id: int, *, report_id: str,
    delimiter_name: str | None = None, imported_at: datetime | None = None,
) -> CsvImportArtifact:
    attachment = next((item for item in getattr(message, "attachments", ())
                       if getattr(item, "id", None) == attachment_id), None)
    if attachment is None:
        raise AttachmentValidationError("That attachment is not available on the authorized message")
    filename = str(getattr(attachment, "filename", ""))
    if not safe_filename(filename) or not filename.casefold().endswith((".csv", ".tsv")):
        raise AttachmentValidationError("Expected a CSV or TSV file")
    if filename.casefold().endswith(".tsv") and delimiter_name is None:
        delimiter_name = "tab"
    content_type = getattr(attachment, "content_type", None)
    if content_type:
        content_type = str(content_type).split(";", 1)[0].strip().casefold()
        if content_type not in SUPPORTED_CSV_CONTENT_TYPES:
            raise AttachmentValidationError("The attachment content type is not supported for CSV")
    declared_size = getattr(attachment, "size", None)
    if type(declared_size) is not int or declared_size < 0 or declared_size > MAX_CSV_BYTES:
        raise AttachmentValidationError("The attachment size is missing or exceeds the CSV limit")
    data = await attachment.read(use_cached=False)
    if not isinstance(data, bytes):
        raise AttachmentValidationError("The downloaded attachment did not contain bytes")
    if len(data) > MAX_CSV_BYTES:
        raise AttachmentValidationError("The downloaded attachment exceeds the CSV limit")
    if declared_size != len(data):
        raise AttachmentValidationError("The downloaded attachment size does not match its metadata")
    columns, rows, delimiter, issues = await asyncio.to_thread(
        parse_csv, data, delimiter_name=delimiter_name,
    )
    now = imported_at or datetime.now(timezone.utc)
    if now.tzinfo is None:
        now = now.replace(tzinfo=timezone.utc)
    return CsvImportArtifact(
        report_id=report_id, guild_id=message.guild.id, channel_id=message.channel.id,
        message_id=message.id, attachment_id=attachment_id, filename=filename,
        content_type=content_type, byte_size=len(data), sha256=hashlib.sha256(data).hexdigest(),
        imported_at=now.astimezone(timezone.utc).isoformat(), parser_version=1,
        encoding="utf-8-sig", delimiter=delimiter, columns=columns, rows=rows,
        issues=issues,
    )


async def acquire_xlsx_attachment(
    message: Any, attachment_id: int, *, report_id: str,
    imported_at: datetime | None = None,
) -> XlsxImportArtifact:
    attachment = next((item for item in getattr(message, "attachments", ())
                       if getattr(item, "id", None) == attachment_id), None)
    if attachment is None:
        raise AttachmentValidationError("That attachment is not available on the authorized message")
    filename = str(getattr(attachment, "filename", ""))
    if not safe_filename(filename) or not filename.casefold().endswith((".xlsx", ".xls")):
        raise AttachmentValidationError("Expected an XLSX or XLS file")
    content_type = getattr(attachment, "content_type", None)
    if content_type:
        content_type = str(content_type).split(";", 1)[0].strip().casefold()
        if content_type not in SUPPORTED_XLSX_CONTENT_TYPES:
            raise AttachmentValidationError("The attachment content type is not supported for XLSX")
    declared_size = getattr(attachment, "size", None)
    if type(declared_size) is not int or declared_size < 0 or declared_size > MAX_XLSX_BYTES:
        raise AttachmentValidationError("The attachment size is missing or exceeds the XLSX limit")
    data = await attachment.read(use_cached=False)
    if not isinstance(data, bytes):
        raise AttachmentValidationError("The downloaded attachment did not contain bytes")
    if len(data) > MAX_XLSX_BYTES:
        raise AttachmentValidationError("The downloaded attachment exceeds the XLSX limit")
    if declared_size != len(data):
        raise AttachmentValidationError("The downloaded attachment size does not match its metadata")
    parser = parse_xls if filename.casefold().endswith(".xls") else parse_xlsx
    sheets, uncompressed_size = await asyncio.to_thread(parser, data)
    now = imported_at or datetime.now(timezone.utc)
    if now.tzinfo is None:
        now = now.replace(tzinfo=timezone.utc)
    return XlsxImportArtifact(
        report_id=report_id, guild_id=message.guild.id, channel_id=message.channel.id,
        message_id=message.id, attachment_id=attachment_id, filename=filename,
        content_type=content_type, byte_size=len(data), uncompressed_size=uncompressed_size,
        sha256=hashlib.sha256(data).hexdigest(),
        imported_at=now.astimezone(timezone.utc).isoformat(), parser_version=1,
        sheets=sheets,
    )


async def _document_bytes(message: Any, attachment_id: int) -> tuple[str, str, str | None, bytes]:
    attachment = next((
        item for item in getattr(message, "attachments", ())
        if getattr(item, "id", None) == attachment_id
    ), None)
    if attachment is None:
        raise AttachmentValidationError(
            "That attachment is not available on the authorized message"
        )
    filename = str(getattr(attachment, "filename", ""))
    suffix = PurePosixPath(filename.casefold()).suffix
    if not safe_filename(filename) or suffix not in TEXT_EXTENSIONS:
        raise AttachmentValidationError("Unsupported document filename")
    size_limit = document_size_limit(suffix)
    content_type = getattr(attachment, "content_type", None)
    if content_type:
        content_type = str(content_type).split(";", 1)[0].strip().casefold()
        if not supported_text_type(suffix, content_type):
            raise AttachmentValidationError(
                "The attachment content type is not supported for text"
            )
    declared_size = getattr(attachment, "size", None)
    if (
        type(declared_size) is not int or declared_size <= 0
        or declared_size > size_limit
    ):
        raise AttachmentValidationError(
            "The attachment size is missing, empty, or exceeds the text limit"
        )
    data = await attachment.read(use_cached=False)
    if not isinstance(data, bytes):
        raise AttachmentValidationError(
            "The downloaded attachment did not contain bytes"
        )
    if len(data) > size_limit:
        raise AttachmentValidationError(
            "The downloaded attachment exceeds the text limit"
        )
    if declared_size != len(data):
        raise AttachmentValidationError(
            "The downloaded attachment size does not match its metadata"
        )
    return filename, suffix, content_type, data


async def acquire_text_attachment(
    message: Any, attachment_id: int, *, report_id: str,
    imported_at: datetime | None = None,
) -> TextImportArtifact:
    filename, suffix, content_type, data = await _document_bytes(message, attachment_id)
    text, line_count = await asyncio.to_thread(
        parse_text, data, html=TEXT_EXTENSIONS[suffix] == "html", suffix=suffix,
    )
    now = imported_at or datetime.now(timezone.utc)
    if now.tzinfo is None:
        now = now.replace(tzinfo=timezone.utc)
    return TextImportArtifact(
        report_id=report_id, guild_id=message.guild.id,
        channel_id=message.channel.id, message_id=message.id,
        attachment_id=attachment_id, filename=filename,
        content_type=content_type, byte_size=len(data),
        sha256=hashlib.sha256(data).hexdigest(),
        imported_at=now.astimezone(timezone.utc).isoformat(), parser_version=1,
        encoding="utf-8-sig", document_format=TEXT_EXTENSIONS[suffix],
        text=text, line_count=line_count,
    )


def _pdf_text(data: bytes) -> str:
    with _PDF_LOCK, pdfium.PdfDocument(data) as document:
        if len(document) > _MAX_PDF_PAGES:
            raise AttachmentValidationError("PDF exceeds the page limit")
        pages = []
        total = 0
        for number in range(1, len(document) + 1):
            with closing(document[number - 1]) as page, closing(page.get_textpage()) as textpage:
                total += textpage.count_chars()
                if total > MAX_TEXT_CHARACTERS:
                    raise AttachmentValidationError("PDF exceeds the text limit")
                text = textpage.get_text_bounded().replace("\r\n", "\n").strip()
                kinds = {obj.type for obj in page.get_objects()}
                visual = []
                if pdfium.raw.FPDF_PAGEOBJ_IMAGE in kinds:
                    visual.append("pictures")
                if kinds.intersection((pdfium.raw.FPDF_PAGEOBJ_PATH, pdfium.raw.FPDF_PAGEOBJ_SHADING)):
                    visual.append("graphics")
                note = f" [{', '.join(visual)}]" if visual else ""
                pages.append(f"Page {number}{note}\n{text or '[No text. Inspect this page visually.]'}")
        return "\n\n".join(pages)


def _chart_text(archive: ZipFile, name: str) -> str:
    """Use only the labels and values saved in Office's chart, never its linked workbook."""
    root = fromstring(archive.read(name), forbid_dtd=True)
    lines = ["[Chart, saved data only]"]
    for series in root.iterfind(".//{*}ser"):
        for field in series:
            label = {"tx": "Series", "cat": "Categories", "val": "Values",
                     "xVal": "X", "yVal": "Y"}.get(field.tag.split("}")[-1])
            if not label:
                continue
            points = [f"{point.get('idx')}: {point.findtext('{*}v', '')}"
                      for point in field.iterfind(".//{*}pt")]
            if points:
                lines.append(label + " " + ", ".join(points))
            elif field.findtext("{*}v"):
                lines.append(f"{label} {field.findtext('{*}v')}")
    return "\n".join(lines) if len(lines) > 1 else "[Chart without readable saved data]"


def _office_parts(archive: ZipFile, suffix: str, *, read_charts: bool = False):
    parts = archive.infolist()
    if (len(parts) > MAX_XLSX_ARCHIVE_ENTRIES
            or sum(item.file_size for item in parts) > MAX_XLSX_UNCOMPRESSED_BYTES):
        raise AttachmentValidationError("Office document exceeds the archive limits")
    names = set(archive.namelist())
    if len(names) != len(parts):
        raise AttachmentValidationError("Duplicate Office archive entries")
    if suffix == ".docx":
        sections = [(None, "word/document.xml")]
        prefix = "word/"
    else:
        sections = sorted((int(match[1]), name) for name in names
                          if (match := re.fullmatch(r"ppt/slides/slide(\d+)\.xml", name)))
        prefix = "ppt/"
    pictures = {}
    documents = []
    charts = {}
    for number, name in sections:
        folder, part = posixpath.split(name)
        rels = f"{folder}/_rels/{part}.rels"
        notes = []
        if rels in names:
            for rel in fromstring(archive.read(rels), forbid_dtd=True):
                if rel.get("TargetMode") == "External":
                    continue
                target = posixpath.normpath(posixpath.join(folder, rel.get("Target", ""))).lstrip("/")
                if target not in names:
                    continue
                if rel.get("Type", "").endswith("/image") and target.startswith(prefix + "media/"):
                    if target.lower().endswith((".png", ".jpg", ".jpeg", ".gif", ".webp", ".bmp", ".tif", ".tiff")):
                        index = pictures.setdefault(target, len(pictures) + 1)
                        notes.append(f"[Picture {index}]")
                    else:
                        notes.append("[Unsupported embedded graphic]")
                elif (read_charts and rel.get("Type", "").endswith("/chart")
                      and target.startswith(prefix + "charts/")):
                    if target not in charts:
                        charts[target] = _chart_text(archive, target)
                    notes.append(charts[target])
        documents.append((number, name, notes))
    return documents, list(pictures)


def _picture_bytes(image: Image.Image) -> bytes:
    image.thumbnail((_IMAGE_EDGE, _IMAGE_EDGE))
    rgb = Image.new("RGB", image.size, "white")
    rgba = image.convert("RGBA")
    rgb.paste(rgba, mask=rgba.getchannel("A"))
    stream = io.BytesIO()
    rgb.save(stream, format="JPEG", quality=90)
    return stream.getvalue()


def _render_document(data: bytes, suffix: str, numbers: list[int], label: str) -> tuple[AgentImage, ...]:
    images = []
    try:
        if suffix == ".pdf":
            with _PDF_LOCK, pdfium.PdfDocument(data) as document:
                for number in numbers:
                    if not 1 <= number <= min(_MAX_PDF_PAGES, len(document)):
                        raise AttachmentValidationError("Choose a page in the PDF")
                    with closing(document[number - 1]) as page:
                        scale = _IMAGE_EDGE / max(page.get_size())
                        with closing(page.render(scale=scale)) as bitmap:
                            content = _picture_bytes(bitmap.to_pil())
                    images.append(AgentImage("image/jpeg", content, f"{label}, page {number}"))
        else:
            with ZipFile(io.BytesIO(data)) as archive:
                _, pictures = _office_parts(archive, suffix)
                for number in numbers:
                    if not 1 <= number <= len(pictures):
                        raise AttachmentValidationError("Choose an embedded picture from the document")
                    with Image.open(io.BytesIO(archive.read(pictures[number - 1]))) as image:
                        if image.width * image.height > 25_000_000:
                            raise AttachmentValidationError("Embedded picture is too large to inspect")
                        content = _picture_bytes(ImageOps.exif_transpose(image))
                    images.append(AgentImage("image/jpeg", content, f"{label}, picture {number}"))
    except AttachmentValidationError:
        raise
    except Exception as error:
        raise AttachmentValidationError("Could not render the requested document visuals") from error
    return tuple(images)


async def document_images(message, attachment_id: int, numbers: list[int]) -> tuple[AgentImage, ...]:
    filename, suffix, _, data = await _document_bytes(message, attachment_id)
    if suffix not in DOCUMENT_TYPES:
        raise AttachmentValidationError("Choose a PDF, DOCX or PPTX attachment")
    label = f"Untrusted document {filename!r} from message {message.id}"
    return await asyncio.to_thread(_render_document, data, suffix, numbers, label)


def _document_text(data: bytes, suffix: str) -> str:
    try:
        if suffix == ".pdf":
            return _pdf_text(data)
        with ZipFile(io.BytesIO(data)) as archive:
            parts_to_read, pictures = _office_parts(archive, suffix, read_charts=True)
            lines = [f"[{len(pictures)} embedded pictures, numbered from 1]"] if pictures else []
            for number, name, notes in parts_to_read:
                root = fromstring(archive.read(name), forbid_dtd=True)
                if number is not None:
                    lines.append(f"Slide {number}")
                lines.extend(notes)
                for paragraph in root.iterfind(".//{*}p"):
                    line = "".join(node.text or "" for node in paragraph.iterfind(".//{*}t"))
                    if line.strip():
                        lines.append(line)
            return "\n".join(lines)
    except AttachmentValidationError:
        raise
    except Exception as error:
        raise AttachmentValidationError("Could not extract text from this document") from error


def parse_text(data: bytes, *, html: bool = False, suffix: str = "") -> tuple[str, int]:
    if not data or len(data) > document_size_limit(suffix):
        raise AttachmentValidationError("Text is empty or exceeds the byte limit")
    if suffix in DOCUMENT_TYPES:
        text = _document_text(data, suffix)
    else:
        try:
            text = data.decode("utf-8-sig")
        except UnicodeDecodeError as error:
            raise AttachmentValidationError("Text must use UTF-8 encoding") from error
    if html:
        text = visible_html_text(text)
    if not text or len(text) > MAX_TEXT_CHARACTERS:
        raise AttachmentValidationError(
            "Text is empty or exceeds the character limit"
        )
    if unsupported_text_control(text):
        raise AttachmentValidationError("Text contains unsupported control characters")
    lines = text.splitlines()
    if not 1 <= len(lines) <= MAX_TEXT_LINES:
        raise AttachmentValidationError("Text exceeds the line limit")
    if any(len(line) > MAX_TEXT_LINE_CHARACTERS for line in lines):
        raise AttachmentValidationError("Text contains an oversized line")
    return text, len(lines)


def parse_csv(
    data: bytes, *, delimiter_name: str | None = None,
) -> tuple[tuple[str, ...], tuple[tuple[str, ...], ...], str, tuple[str, ...]]:
    if len(data) > MAX_CSV_BYTES:
        raise AttachmentValidationError("CSV exceeds the byte limit")
    if b"\x00" in data:
        raise AttachmentValidationError("CSV contains NUL bytes")
    try:
        text = data.decode("utf-8-sig")
    except UnicodeDecodeError as error:
        raise AttachmentValidationError("CSV must use UTF-8 encoding") from error
    delimiter = _select_delimiter(text, delimiter_name)
    reader = csv.reader(io.StringIO(text, newline=""), delimiter=delimiter, strict=True)
    try:
        header = next(reader)
    except StopIteration as error:
        raise AttachmentValidationError("CSV is empty") from error
    except csv.Error as error:
        raise AttachmentValidationError("CSV header is malformed") from error
    columns = tuple(value.strip() for value in header)
    if not columns or any(not value for value in columns):
        raise AttachmentValidationError("CSV headings must not be empty")
    rows = []
    try:
        for row_number, row in enumerate(reader, start=2):
            if row_number > MAX_CSV_ROWS + 1:
                raise AttachmentValidationError("CSV exceeds the row limit")
            if len(row) != len(columns):
                raise AttachmentValidationError(f"CSV row {row_number} has {len(row)} cells; expected {len(columns)}")
            normalized = tuple(value.strip() for value in row)
            if any(len(value) > MAX_CSV_CELL_CHARACTERS for value in normalized):
                raise AttachmentValidationError(f"CSV row {row_number} contains an oversized cell")
            rows.append(normalized)
    except csv.Error as error:
        raise AttachmentValidationError("CSV data is malformed") from error
    result = tuple(rows)
    issues = table_issues(columns, result)
    validate_shape(columns, result)
    return columns, result, delimiter, issues


def _sheet(name: str, values: list[tuple[str, ...]]) -> XlsxSheet | None:
    while values and not any(values[-1]):
        values.pop()
    if not values:
        return None
    width = max(map(len, values))
    if width > MAX_XLSX_COLUMNS or width * len(values) > MAX_XLSX_CELLS:
        raise AttachmentValidationError("Worksheet exceeds the cell limit")
    padded = [row + ("",) * (width - len(row)) for row in values]
    if any(not cell for cell in padded[0]):
        # A title or merged row is data. Keep it and use Excel coordinates as headings.
        columns = tuple(get_column_letter(i + 1) for i in range(width))
        rows = tuple(padded)
    else:
        columns, rows = padded[0], tuple(padded[1:])
    return XlsxSheet(name, columns, rows, table_issues(columns, rows))


def parse_xls(data: bytes) -> tuple[tuple[XlsxSheet, ...], int]:
    deadline = monotonic() + MAX_XLSX_PARSE_SECONDS
    if len(data) > MAX_XLSX_BYTES or not data.startswith(xlrd.compdoc.SIGNATURE):
        raise AttachmentValidationError("Expected a legacy Excel workbook")
    try:
        parsed = []
        cells = 0
        with xlrd.open_workbook(file_contents=data, on_demand=True) as book:
            if book.nsheets > MAX_XLSX_SHEETS:
                raise AttachmentValidationError("XLS exceeds the sheet limit")
            for index in range(book.nsheets):
                sheet = book.sheet_by_index(index)
                if sheet.visibility:
                    continue
                cells += sheet.nrows * sheet.ncols
                if (sheet.ncols > MAX_XLSX_COLUMNS or sheet.nrows > MAX_XLSX_ROWS + 1
                        or cells > MAX_XLSX_CELLS):
                    raise AttachmentValidationError("XLS exceeds the table-size limit")
                values = []
                for row in sheet.get_rows():
                    _check_xlsx_deadline(deadline)
                    converted = []
                    for cell in row:
                        value = cell.value
                        if cell.ctype == xlrd.XL_CELL_DATE:
                            value = xlrd.xldate_as_datetime(value, book.datemode)
                        elif cell.ctype == xlrd.XL_CELL_BOOLEAN:
                            value = bool(value)
                        elif cell.ctype == xlrd.XL_CELL_ERROR:
                            value = xlrd.error_text_from_code.get(value, "#ERROR!")
                        converted.append(_xlsx_cell_text(value).strip())
                    values.append(tuple(converted))
                if table := _sheet(sheet.name, values):
                    parsed.append(table)
        if not parsed:
            raise AttachmentValidationError("No visible sheets contain data")
        return tuple(parsed), len(data)
    except AttachmentValidationError:
        raise
    except Exception as error:
        raise AttachmentValidationError("Could not read the XLS workbook") from error


def parse_xlsx(data: bytes) -> tuple[tuple[XlsxSheet, ...], int]:
    deadline = monotonic() + MAX_XLSX_PARSE_SECONDS
    if len(data) > MAX_XLSX_BYTES:
        raise AttachmentValidationError("XLSX exceeds the compressed byte limit")
    try:
        with ZipFile(io.BytesIO(data)) as archive:
            members = archive.infolist()
            if not 1 <= len(members) <= MAX_XLSX_ARCHIVE_ENTRIES:
                raise AttachmentValidationError("XLSX exceeds the archive entry limit")
            lowered_names: set[str] = set()
            uncompressed_size = 0
            for member in members:
                _check_xlsx_deadline(deadline)
                name = member.filename
                lowered = name.casefold()
                path = PurePosixPath(name)
                if (not name or "\\" in name or name.startswith("/") or ":" in name
                        or any(part in {"", ".", ".."} for part in path.parts)
                        or lowered in lowered_names):
                    raise AttachmentValidationError("XLSX contains an unsafe or duplicate archive path")
                lowered_names.add(lowered)
                if member.flag_bits & 1:
                    raise AttachmentValidationError("Encrypted XLSX entries are not supported")
                if member.compress_type not in {ZIP_STORED, ZIP_DEFLATED}:
                    raise AttachmentValidationError("XLSX uses an unsupported compression method")
                uncompressed_size += member.file_size
                if (member.file_size > MAX_XLSX_UNCOMPRESSED_BYTES
                        or uncompressed_size > MAX_XLSX_UNCOMPRESSED_BYTES):
                    raise AttachmentValidationError("XLSX exceeds the uncompressed byte limit")
                if lowered.endswith("vbaproject.bin") or any(
                    lowered.startswith(prefix) for prefix in UNSUPPORTED_XLSX_PATH_PARTS
                ):
                    raise AttachmentValidationError("XLSX contains unsupported executable, external, or embedded content")
            if not REQUIRED_XLSX_PARTS <= lowered_names:
                raise AttachmentValidationError("The attachment is not a valid XLSX workbook")
            for member in members:
                if not member.filename.casefold().endswith((".xml", ".rels")):
                    continue
                payload = archive.read(member)
                lowered_payload = payload.lower()
                if b"<!doctype" in lowered_payload or b"<!entity" in lowered_payload:
                    raise AttachmentValidationError("XLSX XML declarations are not supported")
                external = member.filename.casefold().endswith(".rels") and any(
                    rel.get("TargetMode") == "External" and not rel.get("Type", "").endswith("/hyperlink")
                    for rel in fromstring(payload, forbid_dtd=True)
                )
                if b"macroenabled" in lowered_payload or b"vbaproject" in lowered_payload or external:
                    raise AttachmentValidationError("XLSX contains unsupported executable or external content")
            _check_xlsx_deadline(deadline)
    except (BadZipFile, OSError, SyntaxError) as error:
        raise AttachmentValidationError("The attachment is not a valid XLSX archive") from error

    resources = ExitStack()
    try:
        workbook = load_workbook(io.BytesIO(data), read_only=True, data_only=True, keep_links=False)
        resources.callback(workbook.close)
        formulas = load_workbook(io.BytesIO(data), read_only=True, data_only=False, keep_links=False)
        resources.callback(formulas.close)
        _check_xlsx_deadline(deadline)
        if not 1 <= len(workbook.worksheets) <= MAX_XLSX_SHEETS:
            raise AttachmentValidationError("XLSX exceeds the sheet limit")
        parsed = []
        total_cells = 0
        for worksheet in workbook.worksheets:
            if worksheet.sheet_state != "visible":
                continue
            if (worksheet.max_row is not None and worksheet.max_row > MAX_XLSX_ROWS + 1
                    or worksheet.max_column is not None and worksheet.max_column > MAX_XLSX_COLUMNS):
                raise AttachmentValidationError("XLSX exceeds a worksheet shape limit")
            values: list[tuple[str, ...]] = []
            source = formulas[worksheet.title]
            pairs = zip(worksheet.iter_rows(), source.iter_rows(), strict=True)
            for row_number, (row, original) in enumerate(pairs, start=1):
                _check_xlsx_deadline(deadline)
                if len(row) > MAX_XLSX_COLUMNS:
                    raise AttachmentValidationError("XLSX exceeds a worksheet shape limit")
                converted = []
                for cell, raw in zip(row, original, strict=True):
                    if raw.data_type == "f" and cell.value is None:
                        expression = getattr(raw.value, "text", raw.value)
                        converted.append(f"[No saved result] {expression}" if isinstance(expression, str)
                                         else "[No saved result]")
                    else:
                        converted.append(_xlsx_cell_text(cell.value).strip())
                values.append(tuple(converted))
                total_cells += len(converted)
                if total_cells > MAX_XLSX_CELLS:
                    raise AttachmentValidationError("XLSX exceeds the workbook cell limit")
                if row_number > MAX_XLSX_ROWS + 1:
                    raise AttachmentValidationError("XLSX exceeds the row limit")
            if table := _sheet(worksheet.title, values):
                parsed.append(table)
        if not parsed:
            raise AttachmentValidationError("No visible sheets contain data")
        return tuple(parsed), uncompressed_size
    except AttachmentValidationError:
        raise
    except Exception as error:
        LOGGER.exception("XLSX workbook could not be parsed")
        raise AttachmentValidationError("The XLSX workbook could not be parsed safely") from error
    finally:
        resources.close()


def _select_delimiter(text: str, delimiter_name: str | None) -> str:
    if delimiter_name is not None:
        try:
            return DELIMITERS[delimiter_name]
        except KeyError as error:
            raise AttachmentValidationError("Unsupported CSV delimiter") from error
    sample = text[:8192]
    try:
        return csv.Sniffer().sniff(sample, delimiters=";,\t").delimiter
    except csv.Error:
        if all(character not in sample for character in (";", "\t")):
            return ","
        raise AttachmentValidationError("CSV delimiter is ambiguous; choose one explicitly")


def _xlsx_cell_text(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, datetime):
        return value.isoformat()
    if isinstance(value, (date, time)):
        return value.isoformat()
    if isinstance(value, timedelta):
        return str(value)
    if isinstance(value, int):
        return str(value)
    if isinstance(value, float):
        if not math.isfinite(value):
            raise AttachmentValidationError("XLSX contains a non-finite numeric cell")
        return str(value)
    if isinstance(value, str):
        if len(value) > MAX_XLSX_CELL_CHARACTERS:
            raise AttachmentValidationError("XLSX contains an oversized cell")
        return value
    raise AttachmentValidationError("XLSX contains an unsupported cell value")


def _check_xlsx_deadline(deadline: float) -> None:
    if monotonic() > deadline:
        raise AttachmentValidationError("XLSX parsing exceeded the time limit")
