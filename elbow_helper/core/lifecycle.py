"""Discord bot construction and startup lifecycle."""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
import logging
import time

import discord
from discord import app_commands
from discord.ext import commands

from elbow_helper.infrastructure.discord.publishing import PublishingQueue

from elbow_helper.infrastructure.ai import AgentModel
from elbow_helper.infrastructure.ai import TextGenerator
from elbow_helper.infrastructure.clash import ClashClient
from elbow_helper.infrastructure.exports import GoogleSheetsPublisher
from elbow_helper.infrastructure.exports import LocalExportStore
from elbow_helper.infrastructure.exports import WorkbookWriter

from elbow_helper.infrastructure.persistence.documents import read_document, write_document
from .logging import log_box
from .paths import ApplicationPaths


LOGGER = logging.getLogger("elbow.boot")
COMMAND_SYNC_ATTEMPTS = 3
COMMAND_SYNC_BACKOFF_SECONDS = 1.0

REQUIRED_EXTENSIONS = (
    "elbow_helper.features.support_tickets",
    "elbow_helper.features.event_stats",
    "elbow_helper.features.help",
    "elbow_helper.features.wars",
    "elbow_helper.features.achievements",
    "elbow_helper.features.hibernation",
    "elbow_helper.features.member_lifecycle",
    "elbow_helper.features.diagnostics",
    "elbow_helper.features.clan_transfers",
    "elbow_helper.features.auto_reactions",
    "elbow_helper.features.role_connections",
    "elbow_helper.features.account_links",
    "elbow_helper.features.recruitment",
    "elbow_helper.features.clan_health",
    "elbow_helper.features.attack_plans",
    "elbow_helper.features.rosters",
    "elbow_helper.features.cwl",
    "elbow_helper.features.examination",
    "elbow_helper.features.clan_reporting",
    "elbow_helper.agent",
    "elbow_helper.infrastructure.discord.command_registry",
)
OPTIONAL_EXTENSIONS: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class ExtensionFailure:
    """An extension that could not be loaded during startup."""

    name: str
    error: commands.ExtensionError


@dataclass(frozen=True, slots=True)
class ExtensionLoadReport:
    """Result of loading the explicitly classified startup extensions."""

    loaded: tuple[str, ...]
    required_failures: tuple[ExtensionFailure, ...]
    optional_failures: tuple[ExtensionFailure, ...]
    elapsed_seconds: float

    @property
    def degraded(self) -> bool:
        return bool(self.optional_failures)


class RequiredExtensionLoadError(RuntimeError):
    """Raised when the bot cannot load every required extension."""

    def __init__(self, report: ExtensionLoadReport):
        self.report = report
        names = ", ".join(failure.name for failure in report.required_failures)
        super().__init__(f"Required extensions failed to load: {names}")


async def sync_guild_commands(
    tree: app_commands.CommandTree,
    guild_id: int,
    *,
    attempts: int = COMMAND_SYNC_ATTEMPTS,
) -> tuple[app_commands.AppCommand, ...]:
    """Synchronize the required guild command interface before connecting."""

    guild = discord.Object(id=guild_id)
    for attempt in range(1, attempts + 1):
        try:
            synced = await tree.sync(guild=guild)
            return tuple(synced)
        except discord.HTTPException as error:
            if attempt >= attempts:
                LOGGER.exception(
                    "Slash command sync failed after %s attempts",
                    attempts,
                )
                raise
            delay = COMMAND_SYNC_BACKOFF_SECONDS * (2 ** (attempt - 1))
            LOGGER.warning(
                "Slash command sync attempt %s/%s failed; retrying in %.1fs: %s",
                attempt,
                attempts,
                delay,
                error,
            )
            await asyncio.sleep(delay)

    raise RuntimeError("Slash command synchronization exhausted without a result")


async def load_extensions(
    bot: commands.Bot,
    *,
    required: tuple[str, ...] = REQUIRED_EXTENSIONS,
    optional: tuple[str, ...] = OPTIONAL_EXTENSIONS,
) -> ExtensionLoadReport:
    """Load classified extensions and reject an incomplete required startup."""

    started_at = time.perf_counter()
    loaded: list[str] = []
    required_failures: list[ExtensionFailure] = []
    optional_failures: list[ExtensionFailure] = []

    for extension in required:
        try:
            await bot.load_extension(extension)
            loaded.append(extension)
        except commands.ExtensionError as error:
            required_failures.append(ExtensionFailure(extension, error))
            LOGGER.exception("Required extension failed: %s", extension)

    for extension in optional:
        try:
            await bot.load_extension(extension)
            loaded.append(extension)
        except commands.ExtensionError as error:
            optional_failures.append(ExtensionFailure(extension, error))
            LOGGER.exception("Optional extension failed: %s", extension)

    report = ExtensionLoadReport(
        loaded=tuple(loaded),
        required_failures=tuple(required_failures),
        optional_failures=tuple(optional_failures),
        elapsed_seconds=time.perf_counter() - started_at,
    )
    if report.required_failures:
        raise RequiredExtensionLoadError(report)
    return report


def build_intents() -> discord.Intents:
    """Build the Discord gateway intents required by the current features."""

    intents = discord.Intents.default()
    intents.messages = True
    intents.message_content = True
    intents.guilds = True
    intents.members = True
    intents.reactions = True
    return intents


def _read_avatar_update(paths: ApplicationPaths) -> tuple[float, bytes] | None:
    if not paths.avatar_file.exists():
        LOGGER.warning("Avatar file not found at %s; skipping avatar update", paths.avatar_file)
        return None

    current_mtime = paths.avatar_file.stat().st_mtime
    if paths.avatar_state_file.exists():
        try:
            last_mtime = float(read_document(paths.avatar_state_file)["avatar_uploaded_mtime"])
        except ValueError:
            last_mtime = 0.0
        if current_mtime <= last_mtime:
            return None
    return current_mtime, paths.avatar_file.read_bytes()


def _save_avatar_upload(paths: ApplicationPaths, current_mtime: float) -> None:
    write_document(paths.avatar_state_file, {"avatar_uploaded_mtime": current_mtime})


async def update_bot_avatar(bot: commands.Bot, paths: ApplicationPaths) -> None:
    """Upload a changed local avatar, keeping file I/O off the event loop."""

    try:
        if bot.user is None:
            LOGGER.warning("Bot user is unavailable; skipping avatar update")
            return

        update = await asyncio.to_thread(_read_avatar_update, paths)
        if update is None:
            return
        current_mtime, avatar = update
        await bot.user.edit(avatar=avatar)
        await asyncio.to_thread(_save_avatar_upload, paths, current_mtime)
    except (OSError, ValueError, discord.HTTPException) as error:
        LOGGER.exception("Error setting bot avatar: %s", error)


class ElbowHelperBot(commands.Bot):
    """Discord bot with explicit ownership of its startup lifecycle."""

    def __init__(
        self,
        *,
        paths: ApplicationPaths,
        guild_id: int,
        clash_client: ClashClient,
        text_generator: TextGenerator,
        agent_model: AgentModel,
        google_publisher: GoogleSheetsPublisher,
        workbook_writer: WorkbookWriter,
        publishing: PublishingQueue | None = None,
        required_extensions: tuple[str, ...] = REQUIRED_EXTENSIONS,
        optional_extensions: tuple[str, ...] = OPTIONAL_EXTENSIONS,
    ):
        super().__init__(command_prefix="!", intents=build_intents())
        self.paths = paths
        self.guild_id = guild_id
        self.clash_client = clash_client
        self.text_generator = text_generator
        self.agent_model = agent_model
        self.google_publisher = google_publisher
        self.workbook_writer = workbook_writer
        self.publishing = publishing if publishing is not None else PublishingQueue()
        self.local_exports = LocalExportStore(paths.data_root / "exports")
        self.required_extensions = required_extensions
        self.optional_extensions = optional_extensions
        self.boot_complete = asyncio.Event()
        self.extension_report: ExtensionLoadReport | None = None
        self.synced_command_count: int | None = None
        self._boot_started_at = 0.0
        self.family_collectors = None
        self.link_service = None

    async def on_message(self, message: discord.Message) -> None:
        """Every command is a slash command, so leave "!" messages to other bots."""

    async def close(self) -> None:
        # Stop feature producers before flushing, while the HTTP client is open.
        for name in tuple(self.cogs):
            await self.remove_cog(name)
        if self.link_service is not None:
            await self.link_service.close()
        await self.publishing.close()
        await super().close()

    async def setup_hook(self) -> None:
        self._boot_started_at = time.perf_counter()
        prepare_storage = getattr(self, "prepare_storage", None)
        if prepare_storage is not None:
            await asyncio.to_thread(prepare_storage)
        workflow_events = getattr(self, "workflow_events", None)
        if workflow_events is not None:
            await workflow_events.initialize()
        self.extension_report = await load_extensions(
            self,
            required=self.required_extensions,
            optional=self.optional_extensions,
        )
        if getattr(self, "family_collectors", None) is not None:
            await self.add_cog(self.family_collectors)
        synced = await sync_guild_commands(self.tree, self.guild_id)
        self.synced_command_count = len(synced)

    async def on_ready(self) -> None:
        if self.boot_complete.is_set():
            return

        report = self.extension_report
        if report is None:
            raise RuntimeError("Discord connected before extension startup completed.")
        if self.synced_command_count is None:
            raise RuntimeError("Discord connected before slash commands synchronized.")

        boot_lines = [
            (
                "Extensions loaded: "
                f"{len(report.loaded)} ok, {len(report.optional_failures)} optional failed "
                f"({report.elapsed_seconds:.2f}s)"
            ),
            f"Connected as: {self.user}",
        ]

        boot_elapsed_seconds = time.perf_counter() - self._boot_started_at
        boot_lines.append(f"Slash commands synced: {self.synced_command_count}")
        boot_lines.append(f"Ready. Boot time: {boot_elapsed_seconds:.2f}s")
        log_box(LOGGER, boot_lines)
        # Claim this ready event before yielding. Visual updates must not block collectors or backups.
        self.boot_complete.set()
        await update_bot_avatar(self, self.paths)
        await self.change_presence(
            activity=discord.CustomActivity(name="Tag me if you need something")
        )
