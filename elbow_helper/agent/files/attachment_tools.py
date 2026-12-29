"""Tools for bounded imports from authorized Discord attachments."""

from typing import Any, Mapping
from uuid import uuid4

from elbow_helper.infrastructure.ai import AgentToolDefinition

from ..engine.capability_contract import CapabilityContract
from elbow_helper.agent.safety.access import accessible_message_channel, require_evidence_access
from ..reports.base import ArtifactCapacityError, retain_report
from .contracts import (
    AttachmentValidationError,
    CsvImportArtifact,
    TextImportArtifact,
    XlsxImportArtifact,
    MAX_TEXT_PAGE_CHARACTERS,
)
from .attachments import (
    acquire_csv_attachment,
    acquire_text_attachment,
    acquire_xlsx_attachment,
    attachment_metadata,
)
from elbow_helper.agent.engine.models import AgentRequestContext, RegisteredAgentTool


USAGE_NOTES = {
    "import_xlsx_attachment": (
        "Use a listed attachment_id; formulas, macros and hidden content are rejected."
    ),
    "read_xlsx_import": "Supply the exact sheet_name when more than one sheet was imported.",
}


TOOL_CONTRACTS = {
    "list_supported_attachments": CapabilityContract(
        entity_fields=(), source_scope="request_attachment",
        result_channel_lists=(("attachments", "channel_id"),),
    ),
    "import_csv_attachment": CapabilityContract(
        entity_fields=(("attachment_id", "discord_attachment"),),
        source_scope="request_attachment", result_channel_fields=("source_channel_id",),
        filter_fields=("delimiter",),
    ),
    "read_csv_import": CapabilityContract(
        entity_fields=(("report_id", "csv_import"),), source_scope="retained_attachment",
        result_channel_fields=("source_channel_id",), retained_fields=("report_id",),
    ),
    "import_xlsx_attachment": CapabilityContract(
        entity_fields=(("attachment_id", "discord_attachment"),),
        source_scope="request_attachment", result_channel_fields=("source_channel_id",),
    ),
    "read_xlsx_import": CapabilityContract(
        entity_fields=(("report_id", "xlsx_import"), ("sheet_name", "workbook_sheet")),
        source_scope="retained_attachment", result_channel_fields=("source_channel_id",),
        retained_fields=("report_id",),
    ),
    "import_text_attachment": CapabilityContract(
        entity_fields=(("attachment_id", "discord_attachment"),),
        source_scope="request_attachment", result_channel_fields=("source_channel_id",),
    ),
    "read_text_import": CapabilityContract(
        entity_fields=(("report_id", "text_import"),), source_scope="retained_attachment",
        result_channel_fields=("source_channel_id",), retained_fields=("report_id",),
    ),
}


def attachment_tools() -> tuple[RegisteredAgentTool, ...]:
    definitions = (
        ("list_supported_attachments",
         "List supported attachments on the request and replied-to message.",
         {}, (), list_supported_attachments),
        ("import_csv_attachment", "Import a listed CSV attachment into a saved result.",
         {"attachment_id": {"type": "integer", "minimum": 1},
          "delimiter": {"type": "string", "enum": ["comma", "semicolon", "tab"]}},
         ("attachment_id",), import_csv_attachment),
        ("read_csv_import", "Read a page of the retained csv import.",
         {"report_id": {"type": "string", "maxLength": 32},
          "offset": {"type": "integer", "minimum": 0},
          "limit": {"type": "integer", "minimum": 1, "maximum": 25}},
         ("report_id",), read_csv_import),
        ("import_xlsx_attachment", "Import a listed XLSX attachment into a saved result.",
         {"attachment_id": {"type": "integer", "minimum": 1}},
         ("attachment_id",), import_xlsx_attachment),
        ("read_xlsx_import", (
            "Read a sheet page from a saved XLSX import without downloading or parsing the "
            "attachment again."
        ),
         {"report_id": {"type": "string", "maxLength": 32},
          "sheet_name": {"type": "string", "minLength": 1, "maxLength": 31},
          "offset": {"type": "integer", "minimum": 0},
          "limit": {"type": "integer", "minimum": 1, "maximum": 25}},
         ("report_id",), read_xlsx_import),
        ("import_text_attachment",
         "Import a listed TXT, Markdown or HTML attachment into a report.",
         {"attachment_id": {"type": "integer", "minimum": 1}},
         ("attachment_id",), import_text_attachment),
        ("read_text_import",
         "Read a page of the retained text import.",
         {"report_id": {"type": "string", "maxLength": 32},
          "offset": {"type": "integer", "minimum": 0},
          "limit": {"type": "integer", "minimum": 1,
                    "maximum": MAX_TEXT_PAGE_CHARACTERS}},
         ("report_id",), read_text_import),
    )
    return tuple(RegisteredAgentTool(AgentToolDefinition(
        name=name, description=description,
        parameters={"type": "object", "properties": properties,
                    "required": list(required), "additionalProperties": False},
        usage_note=USAGE_NOTES.get(name, ""),
    ), handler,
        contract=TOOL_CONTRACTS[name],
    ) for name, description, properties, required, handler in definitions)




async def list_supported_attachments(
    context: AgentRequestContext, arguments: Mapping[str, Any],
) -> Mapping[str, Any]:
    await require_evidence_access(context)
    candidates = []
    for index, message in enumerate(context.attachment_sources):
        if getattr(getattr(message, "guild", None), "id", None) != context.guild.id:
            continue
        if await accessible_message_channel(context, message.channel.id) is None:
            continue
        context.state.source_channels.add(message.channel.id)
        source = "request" if index == 0 else "replied_message"
        for metadata in attachment_metadata(message):
            filename = metadata["filename"].casefold()
            if filename.endswith(".csv"):
                kind = "csv"
            elif filename.endswith(".xlsx"):
                kind = "xlsx"
            elif filename.endswith(".txt"):
                kind = "text"
            elif filename.endswith((".md", ".markdown")):
                kind = "markdown"
            elif filename.endswith((".html", ".htm")):
                kind = "html"
            else:
                continue
            candidates.append({
                **metadata, "kind": kind, "source": source, "message_id": message.id,
                "channel_id": message.channel.id,
            })
    await require_evidence_access(context)
    return {"attachments": candidates, "count": len(candidates),
            "coverage": "Supported files on the request and its replied message."}


async def import_csv_attachment(
    context: AgentRequestContext, arguments: Mapping[str, Any],
) -> Mapping[str, Any]:
    await require_evidence_access(context)
    matches = [
        message for message in context.attachment_sources
        if any(getattr(item, "id", None) == arguments["attachment_id"]
               for item in getattr(message, "attachments", ()))
    ]
    if len(matches) != 1:
        return {"error": "That attachment ID is missing or ambiguous in the authorized messages."}
    source = matches[0]
    if (
        getattr(getattr(source, "guild", None), "id", None) != context.guild.id
        or await accessible_message_channel(context, source.channel.id) is None
    ):
        return {"error": "That attachment source is no longer accessible.", "cause": "access_denied"}
    context.state.source_channels.add(source.channel.id)
    try:
        report = await acquire_csv_attachment(
            source, arguments["attachment_id"], report_id=uuid4().hex,
            delimiter_name=arguments.get("delimiter"),
        )
    except AttachmentValidationError as error:
        return {"error": str(error)}
    await require_evidence_access(context)
    try:
        retain_report(context.state.reports, report)
    except ArtifactCapacityError:
        return {"error": "The complete CSV import is too large to retain in this conversation."}
    context.state.source_channels.add(report.channel_id)
    return report.page()


async def read_csv_import(
    context: AgentRequestContext, arguments: Mapping[str, Any],
) -> Mapping[str, Any]:
    await require_evidence_access(context)
    report = context.state.reports.get(arguments["report_id"])
    if not isinstance(report, CsvImportArtifact) or report.guild_id != context.guild.id:
        return {"error": "That CSV import is not available in this conversation. Import the attachment again."}
    result = report.page(offset=arguments.get("offset", 0), limit=arguments.get("limit", 25))
    await require_evidence_access(context)
    return result


async def import_xlsx_attachment(
    context: AgentRequestContext, arguments: Mapping[str, Any],
) -> Mapping[str, Any]:
    await require_evidence_access(context)
    matches = [
        message for message in context.attachment_sources
        if any(getattr(item, "id", None) == arguments["attachment_id"]
               for item in getattr(message, "attachments", ()))
    ]
    if len(matches) != 1:
        return {"error": "That attachment ID is missing or ambiguous in the authorized messages."}
    source = matches[0]
    if (
        getattr(getattr(source, "guild", None), "id", None) != context.guild.id
        or await accessible_message_channel(context, source.channel.id) is None
    ):
        return {"error": "That attachment source is no longer accessible.", "cause": "access_denied"}
    context.state.source_channels.add(source.channel.id)
    try:
        report = await acquire_xlsx_attachment(
            source, arguments["attachment_id"], report_id=uuid4().hex,
        )
    except AttachmentValidationError as error:
        return {"error": str(error)}
    await require_evidence_access(context)
    try:
        retain_report(context.state.reports, report)
    except ArtifactCapacityError:
        return {"error": "The complete XLSX import is too large to retain in this conversation."}
    context.state.source_channels.add(report.channel_id)
    if len(report.sheets) == 1:
        return report.page()
    return {**report.manifest(), "source_channel_id": report.channel_id}


async def read_xlsx_import(
    context: AgentRequestContext, arguments: Mapping[str, Any],
) -> Mapping[str, Any]:
    await require_evidence_access(context)
    report = context.state.reports.get(arguments["report_id"])
    if not isinstance(report, XlsxImportArtifact) or report.guild_id != context.guild.id:
        return {"error": "That XLSX import is not available in this conversation. Import the attachment again."}
    try:
        result = report.page(
            sheet_name=arguments.get("sheet_name"), offset=arguments.get("offset", 0),
            limit=arguments.get("limit", 25),
        )
    except AttachmentValidationError as error:
        return {"error": str(error)}
    await require_evidence_access(context)
    return result


async def import_text_attachment(
    context: AgentRequestContext, arguments: Mapping[str, Any],
) -> Mapping[str, Any]:
    await require_evidence_access(context)
    matches = [
        message for message in context.attachment_sources
        if any(
            getattr(item, "id", None) == arguments["attachment_id"]
            for item in getattr(message, "attachments", ())
        )
    ]
    if len(matches) != 1:
        return {
            "error": (
                "That attachment ID is missing or ambiguous in the authorized "
                "messages."
            )
        }
    source = matches[0]
    if (
        getattr(getattr(source, "guild", None), "id", None) != context.guild.id
        or await accessible_message_channel(context, source.channel.id) is None
    ):
        return {"error": "That attachment source is no longer accessible.", "cause": "access_denied"}
    context.state.source_channels.add(source.channel.id)
    try:
        report = await acquire_text_attachment(
            source, arguments["attachment_id"], report_id=uuid4().hex,
        )
    except AttachmentValidationError as error:
        return {"error": str(error)}
    await require_evidence_access(context)
    try:
        retain_report(context.state.reports, report)
    except ArtifactCapacityError:
        return {
            "error": (
                "The complete text import is too large to retain in this "
                "conversation."
            )
        }
    context.state.source_channels.add(report.channel_id)
    return report.page()


async def read_text_import(
    context: AgentRequestContext, arguments: Mapping[str, Any],
) -> Mapping[str, Any]:
    await require_evidence_access(context)
    report = context.state.reports.get(arguments["report_id"])
    if not isinstance(report, TextImportArtifact) or report.guild_id != context.guild.id:
        return {
            "error": (
                "That text import is not available in this conversation. "
                "Import the attachment again."
            )
        }
    try:
        result = report.page(
            offset=arguments.get("offset", 0),
            limit=arguments.get("limit", MAX_TEXT_PAGE_CHARACTERS),
        )
    except AttachmentValidationError as error:
        return {"error": str(error)}
    await require_evidence_access(context)
    return result
