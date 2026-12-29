"""Spreadsheet export and CWL handoff for clan health."""

from __future__ import annotations

import asyncio
import io
import zipfile
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, Iterator, List, Set, Tuple
from xml.sax.saxutils import escape as xml_escape

import discord
import logging

from elbow_helper.infrastructure.discord.file_buttons import add_file_buttons
from elbow_helper.infrastructure.exports import unique_sheet_name
from elbow_helper.infrastructure.exports import xlsx_column_name

LOGGER = logging.getLogger(__name__)


class HealthWorkbookError(RuntimeError):
    """The requested workbook could not be built."""


@dataclass(frozen=True, slots=True)
class PreparedHealthExport:
    workbook_name: str
    workbook_title: str
    summary_lines: tuple[str, ...]
    google_link: str | None
    workbook_data: bytes | None


_INTEGER_HEADERS = {
    "members",
    "needs review",
    "watch",
    "healthy",
    "th",
    "hero sum",
    "pet sum",
    "equipment sum",
    "troop sum",
    "spell sum",
    "th delta",
    "hero delta",
    "pet delta",
    "equipment delta",
    "troop delta",
    "spell delta",
    "capital delta",
    "clan games score",
    "clan games delta",
    "cg gain",
    "warnings",
    "total players",
}
_DECIMAL_MARKERS = ("actual", "expected", "delta", "adjustment", "destruction", "score", "ratio")
_WRAPPED_TEXT_HEADERS = {
    "reason",
    "why",
    "read",
    "readability",
    "flags",
    "interpretation",
    "top signals",
    "computation",
    "why it is used",
    "note",
    "context",
    "what it shows",
    "how to read it",
    "how it was judged",
    "target / expectation",
    "example",
    "primary warning",
    "next step",
    "top concerns",
    "recommended focus",
    "score interpretation",
    "notes",
    "temperature",
    "penalty / context",
}
_TAB_COLOR_MAP = {
    "overview": "FF2F5597",
    "review grid": "FF0F766E",
    "guide": "FF7F8C8D",
    "timeline": "FF6C5CE7",
    "history": "FF6C5CE7",
    "clan history": "FF6C5CE7",
    "clan games": "FFF39C12",
    "signals": "FFF39C12",
    "breakdown": "FFF39C12",
    "war log": "FFC0392B",
    "war": "FFC0392B",
    "wars": "FFC0392B",
    "cwl": "FFD4AF37",
    "raid log": "FF8E44AD",
    "raids": "FF8E44AD",
    "roster fit": "FF1F618D",
    "war intel": "FFC0392B",
    "raid intel": "FF8E44AD",
    "clan games intel": "FFF39C12",
    "activity": "FF16A085",
    "context": "FF2980B9",
    "progression": "FF16A085",
    "donations": "FF2980B9",
    "trend intel": "FF6C5CE7",
    "signals used": "FFF39C12",
    "metadata": "FF7F8C8D",
    "summary": "FF2F5597",
    "metrics": "FF16A085",
    "signal coverage": "FFF39C12",
    "trend history": "FF6C5CE7",
    "clan movement": "FF0984E3",
}
_SCORE_HEATMAP_HEADERS = {
    "overall score",
    "war score",
    "raid score",
    "clan games score",
    "progress score",
    "support score",
    "donation score",
    "final delta",
}


def _is_blank(value: Any) -> bool:
    return value is None or (isinstance(value, str) and not value.strip())


def _is_banner(row: List[Any]) -> bool:
    return len(row) >= 2 and not _is_blank(row[0]) and all(_is_blank(value) for value in row[1:])


def _column_xml(rows: List[List[Any]], headers: Dict[int, str], max_cols: int) -> str:
    widths: Dict[int, int] = {}
    for row in rows:
        # Long banner text overflows into the empty columns beside it.
        if _is_banner(row):
            continue
        for idx, value in enumerate(row, start=1):
            text = "" if value is None else str(value)
            widths[idx] = max(widths.get(idx, 0), len(text))

    minimums = {"verdict": 14, "player": 22, "name": 22, "why": 48}
    parts = ["<cols>"]
    for idx in range(1, max_cols + 1):
        minimum = minimums.get(headers.get(idx, ""), 10)
        width = min(62, max(minimum, widths.get(idx, 10) + 2))
        parts.append(f'<col min="{idx}" max="{idx}" width="{width}" customWidth="1"/>')
    parts.append("</cols>")
    return "".join(parts)


def _is_section_header(values: List[str]) -> bool:
    if not values:
        return False
    if values[0] == "clan":
        return "health" in values or "player" in values
    return values[0] == "verdict" and "player" in values


def _section_headers(rows: List[List[Any]]) -> Dict[int, Dict[int, str]]:
    sections = {}
    for idx, row in enumerate(rows, start=1):
        if not row or row[0] is None:
            continue
        headers = {
            col: str(value).strip().lower()
            for col, value in enumerate(row, start=1)
            if value is not None
        }
        if _is_section_header(list(headers.values())):
            sections[idx] = headers
    return sections


def _text_style(header: str, text: str) -> int | None:
    if header in {"status", "health", "verdict", "confidence", "result"}:
        if text in {"needs review", "below", "empty", "no records", "insufficient sample", "low"}:
            return 8
        if text in {
            "watch", "monitor next window", "not tracked", "insufficient data",
            "expected", "partial", "not started", "medium",
        }:
            return 9
        if text in {"healthy", "good", "no action needed", "good fit", "strong", "high", "available"}:
            return 10
        if header == "result":
            return {"ok": 10, "did not participate": 8, "no activity": 8, "not enough data": 9}.get(text)
        if header == "health":
            return {"at risk": 8, "monitor": 9}.get(text)
    if header in {
        "participation", "performance", "progression", "support", "donations",
        "war hit rate", "raid hit rate", "clan games active rate", "participation score",
        "performance score", "progress score", "support score", "donation score",
    }:
        if text.startswith("strong"):
            return 10
        if text.startswith("mixed") or text == "no data":
            return 9
        if text.startswith("weak"):
            return 8
    if header in {"support band", "donation band", "donations"}:
        if text in {"strong", "target met", "excellent"}:
            return 10
        if text in {"moderate", "near target", "low volume", "no baseline", "insufficient baseline"}:
            return 9
        if text in {"low", "below target", "low contribution", "no activity (0/0)"}:
            return 8
    if header == "fit":
        return {"poor fit": 8, "borderline": 9, "good fit": 10}.get(text)
    if header == "priority":
        return {"high": 8, "medium": 9, "low": 10}.get(text)
    if header == "clan games score band":
        if text in {"maxed event", "strong"}:
            return 10
        if text in {"low", "no baseline"}:
            return 9
        if text == "no contribution":
            return 8
    if header.startswith("trend"):
        if text.startswith("getting better"):
            return 10
        if text.startswith("getting worse"):
            return 8
        if text.startswith("no change") or text == "not enough history to compare":
            return 9
    if header in {"warning", "primary warning"}:
        if text in {"ok", "no major issues"}:
            return 10
        if "no " in text and "data" in text:
            return 9
        if text in {"low request volume", "low volume", "raid participation baseline is estimated"}:
            return 9
        return 8
    return None


def _cell_style(header: str, value: Any, row_idx: int) -> int:
    if isinstance(value, str):
        style = _text_style(header, value.strip().lower())
        if style is not None:
            return style
    zebra = row_idx % 2 == 0
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        if header in _INTEGER_HEADERS or isinstance(value, int):
            return 7 if zebra else 4
        if float(value).is_integer() and not any(marker in header for marker in _DECIMAL_MARKERS):
            return 7 if zebra else 4
        return 6 if zebra else 3
    if header in _WRAPPED_TEXT_HEADERS:
        return 12 if zebra else 11
    return 5 if zebra else 2


def _sheet_data_xml(
    rows: List[List[Any]], headers: Dict[int, str], sections: Dict[int, Dict[int, str]], overview: bool,
) -> Iterator[str]:
    first_section = min(sections, default=0)
    yield "<sheetData>"
    for row_idx, row in enumerate(rows, start=1):
        headers = sections.get(row_idx, headers)
        row_style = None
        if row_idx == 1:
            row_style = 1
        elif overview:
            # Overview header styling ignores leading missing cells.
            if _is_section_header([str(v).strip().lower() for v in row if v is not None]):
                row_style = 1
            elif row_idx < first_section:
                row_style = 11

        yield f'<row r="{row_idx}">'
        for col_idx, value in enumerate(row, start=1):
            if value is None:
                continue
            cell_ref = f"{xlsx_column_name(col_idx)}{row_idx}"
            style = row_style or _cell_style(headers.get(col_idx, ""), value, row_idx)
            if isinstance(value, (int, float)) and not isinstance(value, bool):
                yield f'<c r="{cell_ref}" s="{style}"><v>{value}</v></c>'
            else:
                text = xml_escape(str(value)).replace("\n", "&#10;")
                yield f'<c r="{cell_ref}" t="inlineStr" s="{style}"><is><t xml:space="preserve">{text}</t></is></c>'
        yield "</row>"
    yield "</sheetData>"


def _tab_xml(sheet_key: str) -> str:
    color = _TAB_COLOR_MAP.get(sheet_key)
    if color is None:
        if sheet_key.endswith(" health"):
            color = "FF1F618D"
        elif sheet_key.endswith(" intel"):
            color = "FF16A085"
    return f'<sheetPr><tabColor rgb="{color}"/></sheetPr>' if color else ""


def _heatmap_xml(headers: Dict[int, str], row_count: int) -> Iterator[str]:
    if row_count < 2:
        return
    priority = 1
    for col_idx, header in headers.items():
        low, high = "FFF8696B", "FF63BE7B"
        if header in _SCORE_HEATMAP_HEADERS:
            scale = '<cfvo type="min"/><cfvo type="num" val="50"/><cfvo type="max"/>'
        elif header == "stars":
            scale = '<cfvo type="num" val="0"/><cfvo type="num" val="2"/><cfvo type="num" val="3"/>'
        elif header in {"destruction", "destruction %"}:
            scale = '<cfvo type="num" val="0"/><cfvo type="num" val="70"/><cfvo type="num" val="100"/>'
        elif header == "needs %":
            low, high = high, low
            scale = '<cfvo type="min"/><cfvo type="num" val="15"/><cfvo type="max"/>'
        elif "delta" in header or "adjustment" in header:
            scale = '<cfvo type="min"/><cfvo type="num" val="0"/><cfvo type="max"/>'
        else:
            continue
        column = xlsx_column_name(col_idx)
        yield (
            f'<conditionalFormatting sqref="{column}2:{column}{row_count}">'
            f'<cfRule type="colorScale" priority="{priority}"><colorScale>'
            f'{scale}<color rgb="{low}"/><color rgb="FFFFEB84"/><color rgb="{high}"/>'
            "</colorScale></cfRule></conditionalFormatting>"
        )
        priority += 1


class ClanHealthExportMixin:
    async def write_health_workbook(
        self, sheets: List[Tuple[str, List[List[Any]]]],
    ) -> Path:
        deleted, cleanup_warning = await asyncio.to_thread(
            self.local_exports.cleanup, "*.xlsx",
        )
        if deleted:
            LOGGER.info("Deleted %s abandoned local export files", deleted)
        if cleanup_warning:
            LOGGER.warning("Local cleanup warning: %s", cleanup_warning)
        workbook_path = self.local_exports.temporary_path("clan_health")
        try:
            await asyncio.to_thread(self._write_health_xlsx_file, workbook_path, sheets)
        except (OSError, TypeError, ValueError):
            LOGGER.exception("Export write failed for %s", workbook_path)
            raise
        return workbook_path

    def _build_health_sheet_xml(self, _sheet_name: str, rows: List[List[Any]]) -> str:
        max_cols = max((len(row) for row in rows), default=1)
        row_count = max(len(rows), 1)
        last_col = xlsx_column_name(max_cols)
        sheet_key = str(_sheet_name or "").strip().lower()
        overview = sheet_key == "overview"
        sections = _section_headers(rows)
        filter_row = min(sections, default=1)
        header_row = rows[filter_row - 1] if rows else []
        headers = {
            idx: str(value).strip().lower()
            for idx, value in enumerate(header_row, start=1)
            if not _is_blank(value)
        }
        parts = [
            '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>',
            '<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">',
            _tab_xml(sheet_key),
            f'<dimension ref="A1:{last_col}{row_count}"/>',
        ]
        if overview:
            parts.append('<sheetViews><sheetView workbookViewId="0"/></sheetViews>')
        else:
            parts.append(
                f'<sheetViews><sheetView workbookViewId="0"><pane ySplit="{filter_row}" '
                f'topLeftCell="A{filter_row + 1}" activePane="bottomLeft" '
                'state="frozen"/></sheetView></sheetViews>'
            )
        parts.append(_column_xml(rows, headers, max_cols))
        parts.extend(_sheet_data_xml(rows, headers, sections, overview))
        parts.append(f'<autoFilter ref="A{filter_row}:{last_col}{filter_row}"/>')
        banners = [idx for idx in range(1, filter_row) if _is_banner(rows[idx - 1])]
        if banners:
            parts.append(f'<mergeCells count="{len(banners)}">')
            for idx in banners:
                parts.append(f'<mergeCell ref="A{idx}:{last_col}{idx}"/>')
            parts.append("</mergeCells>")
        parts.extend(_heatmap_xml(headers, row_count))
        parts.append("</worksheet>")
        return "".join(parts)

    def _write_health_xlsx_file(self, file_path: Path, sheets: List[Tuple[str, List[List[Any]]]]) -> None:
        used_names: Set[str] = set()
        normalized = [
            (unique_sheet_name(name, used_names), rows)
            for name, rows in sheets
        ]
        # Build XLSX parts directly to avoid runtime dependency on spreadsheet libs.

        workbook_xml_parts = [
            '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>',
            '<workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" ',
            'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">',
            "<sheets>",
        ]
        for idx, (name, _) in enumerate(normalized, start=1):
            workbook_xml_parts.append(
                f'<sheet name="{xml_escape(name)}" sheetId="{idx}" r:id="rId{idx}"/>'
            )
        workbook_xml_parts.append("</sheets></workbook>")
        workbook_xml = "".join(workbook_xml_parts)

        workbook_rels_parts = [
            '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>',
            '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">',
        ]
        for idx, _ in enumerate(normalized, start=1):
            workbook_rels_parts.append(
                f'<Relationship Id="rId{idx}" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/worksheet" Target="worksheets/sheet{idx}.xml"/>'
            )
        workbook_rels_parts.append(
            f'<Relationship Id="rId{len(normalized) + 1}" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/styles" Target="styles.xml"/>'
        )
        workbook_rels_parts.append("</Relationships>")
        workbook_rels_xml = "".join(workbook_rels_parts)

        content_types_parts = [
            '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>',
            '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">',
            '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>',
            '<Default Extension="xml" ContentType="application/xml"/>',
            '<Override PartName="/xl/workbook.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet.main+xml"/>',
            '<Override PartName="/xl/styles.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.styles+xml"/>',
        ]
        for idx, _ in enumerate(normalized, start=1):
            content_types_parts.append(
                f'<Override PartName="/xl/worksheets/sheet{idx}.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.worksheet+xml"/>'
            )
        content_types_parts.append("</Types>")
        content_types_xml = "".join(content_types_parts)

        styles_xml = (
            '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            '<styleSheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
            '<fonts count="3">'
            '<font><sz val="11"/><name val="Calibri"/></font>'
            '<font><b/><sz val="11"/><name val="Calibri"/></font>'
            '<font><b/><color rgb="FFFFFFFF"/><sz val="11"/><name val="Calibri"/></font>'
            '</fonts>'
            '<fills count="7">'
            '<fill><patternFill patternType="none"/></fill>'
            '<fill><patternFill patternType="gray125"/></fill>'
            '<fill><patternFill patternType="solid"><fgColor rgb="FF0F766E"/><bgColor indexed="64"/></patternFill></fill>'
            '<fill><patternFill patternType="solid"><fgColor rgb="FFF5F7FB"/><bgColor indexed="64"/></patternFill></fill>'
            '<fill><patternFill patternType="solid"><fgColor rgb="FFFCE8E6"/><bgColor indexed="64"/></patternFill></fill>'
            '<fill><patternFill patternType="solid"><fgColor rgb="FFFFF4E5"/><bgColor indexed="64"/></patternFill></fill>'
            '<fill><patternFill patternType="solid"><fgColor rgb="FFEAF6EE"/><bgColor indexed="64"/></patternFill></fill>'
            '</fills>'
            '<borders count="2">'
            '<border><left/><right/><top/><bottom/><diagonal/></border>'
            '<border><left style="thin"><color auto="1"/></left><right style="thin"><color auto="1"/></right><top style="thin"><color auto="1"/></top><bottom style="thin"><color auto="1"/></bottom><diagonal/></border>'
            '</borders>'
            '<cellStyleXfs count="1"><xf numFmtId="0" fontId="0" fillId="0" borderId="0"/></cellStyleXfs>'
            '<cellXfs count="13">'
            '<xf numFmtId="0" fontId="0" fillId="0" borderId="0" xfId="0"/>'
            '<xf numFmtId="0" fontId="2" fillId="2" borderId="1" xfId="0" applyFont="1" applyFill="1" applyBorder="1" applyAlignment="1"><alignment horizontal="center" vertical="center" wrapText="1"/></xf>'
            '<xf numFmtId="0" fontId="0" fillId="0" borderId="1" xfId="0" applyBorder="1"/>'
            '<xf numFmtId="2" fontId="0" fillId="0" borderId="1" xfId="0" applyNumberFormat="1" applyBorder="1"/>'
            '<xf numFmtId="1" fontId="0" fillId="0" borderId="1" xfId="0" applyNumberFormat="1" applyBorder="1"/>'
            '<xf numFmtId="0" fontId="0" fillId="3" borderId="1" xfId="0" applyFill="1" applyBorder="1"/>'
            '<xf numFmtId="2" fontId="0" fillId="3" borderId="1" xfId="0" applyNumberFormat="1" applyFill="1" applyBorder="1"/>'
            '<xf numFmtId="1" fontId="0" fillId="3" borderId="1" xfId="0" applyNumberFormat="1" applyFill="1" applyBorder="1"/>'
            '<xf numFmtId="0" fontId="1" fillId="4" borderId="1" xfId="0" applyFont="1" applyFill="1" applyBorder="1" applyAlignment="1"><alignment horizontal="center" vertical="center" wrapText="1"/></xf>'
            '<xf numFmtId="0" fontId="1" fillId="5" borderId="1" xfId="0" applyFont="1" applyFill="1" applyBorder="1" applyAlignment="1"><alignment horizontal="center" vertical="center" wrapText="1"/></xf>'
            '<xf numFmtId="0" fontId="1" fillId="6" borderId="1" xfId="0" applyFont="1" applyFill="1" applyBorder="1" applyAlignment="1"><alignment horizontal="center" vertical="center" wrapText="1"/></xf>'
            '<xf numFmtId="0" fontId="0" fillId="0" borderId="1" xfId="0" applyBorder="1" applyAlignment="1"><alignment vertical="top" wrapText="1"/></xf>'
            '<xf numFmtId="0" fontId="0" fillId="3" borderId="1" xfId="0" applyFill="1" applyBorder="1" applyAlignment="1"><alignment vertical="top" wrapText="1"/></xf>'
            '</cellXfs>'
            '<cellStyles count="1"><cellStyle name="Normal" xfId="0" builtinId="0"/></cellStyles>'
            '</styleSheet>'
        )

        root_rels_xml = (
            '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
            '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" Target="xl/workbook.xml"/>'
            "</Relationships>"
        )

        file_path.parent.mkdir(parents=True, exist_ok=True)
        with zipfile.ZipFile(file_path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
            zf.writestr("[Content_Types].xml", content_types_xml)
            zf.writestr("_rels/.rels", root_rels_xml)
            zf.writestr("xl/workbook.xml", workbook_xml)
            zf.writestr("xl/_rels/workbook.xml.rels", workbook_rels_xml)
            zf.writestr("xl/styles.xml", styles_xml)
            for idx, (name, rows) in enumerate(normalized, start=1):
                zf.writestr(f"xl/worksheets/sheet{idx}.xml", self._build_health_sheet_xml(name, rows))

    async def prepare_health_export(
        self, *, workbook_name: str, workbook_title: str,
        summary_lines: List[str], sheets: List[Tuple[str, List[List[Any]]]],
    ) -> PreparedHealthExport:
        try:
            workbook_path = await self.write_health_workbook(sheets)
        except (OSError, TypeError, ValueError) as error:
            raise HealthWorkbookError from error
        try:
            google_link, google_warning = await self.google_publisher.upload_workbook(
                workbook_path, workbook_title,
            )
            data = (None if google_link else
                    await asyncio.to_thread(workbook_path.read_bytes))
            lines = tuple(summary_lines)
            if not google_link and google_warning:
                lines += (google_warning,)
                LOGGER.warning("Google warning: %s", google_warning)
            return PreparedHealthExport(
                workbook_name, workbook_title, lines, google_link, data,
            )
        finally:
            warning = await asyncio.to_thread(self.local_exports.delete, workbook_path)
            if warning:
                LOGGER.warning("Local cleanup warning: %s", warning)

    async def send_prepared_health_export(
        self, interaction: discord.Interaction, export: PreparedHealthExport,
    ) -> None:
        export_view = discord.ui.View(timeout=None)
        if add_file_buttons(export_view, google_link=export.google_link):
            await interaction.followup.send(
                content=export.workbook_title, view=export_view, wait=True,
            )
            return

        attachment = discord.File(
            io.BytesIO(export.workbook_data or b""), filename=export.workbook_name,
        )
        try:
            msg = await interaction.followup.send(
                "\n".join(export.summary_lines), wait=True, file=attachment,
            )
        finally:
            attachment.close()
        if msg.attachments and add_file_buttons(export_view, attachment_url=msg.attachments[0].url):
            await msg.edit(content=export.workbook_title, view=export_view)
