"""Application assembly and process entry point."""

from __future__ import annotations

import asyncio
from functools import partial

from elbow_helper.storage_move import prepare_storage

import discord
from discord import app_commands

from elbow_helper.infrastructure.discord.interactions import deny
from elbow_helper.infrastructure.discord.interactions import fail
from elbow_helper.infrastructure.discord.interactions import log_interaction_error
from elbow_helper.infrastructure.discord.interactions import warn
from elbow_helper.infrastructure.discord.usage import log_command_usage
from elbow_helper.infrastructure.discord.usage import on_app_command_completion
from elbow_helper.infrastructure.discord.usage import on_interaction
from elbow_helper.infrastructure.discord.publishing import PublishingQueue
from elbow_helper.infrastructure.discord.renames import ChannelRenames
from elbow_helper.configuration.guild import GUILD_ID
from elbow_helper.configuration.clans import CLANS
from elbow_helper.configuration.files import (
    EVENTS_DATABASE, FAMILY_DATABASE,
)
from elbow_helper.data.collectors import FamilyCollectors
from elbow_helper.data.store import FamilyStore
from elbow_helper.data.links.service import LinkService
from elbow_helper.data.events import EventsStore
from elbow_helper.data.reads import (
    ActivityReads, CwlReads, PeopleReads, MembershipReads, RaidReads, RankedReads, StayReads, WarReads,
)

from .core.errors import install_asyncio_exception_handler
from .core.backups import DatabaseBackupJob
from .core.lifecycle import ElbowHelperBot
from .core.logging import configure_logging
from .core.paths import ApplicationPaths
from .core.settings import load_runtime_settings
from .infrastructure.ai import AIClient
from .infrastructure.ai import DeepSeekTextClient
from .infrastructure.clash import ClashClient
from .infrastructure.exports import GoogleSheetsPublisher
from .infrastructure.exports import WorkbookWriter


def _format_cooldown_message(retry_after: float) -> str:
    seconds = max(1, round(retry_after))
    if seconds == 1:
        return "That command is on cooldown. Try again in 1 second."
    return f"That command is on cooldown. Try again in {seconds} seconds."


async def handle_app_command_error(
    interaction: discord.Interaction,
    error: app_commands.AppCommandError,
) -> None:
    """Apply the shared user response and diagnostic policy for slash commands."""

    command_name = interaction.command.qualified_name if interaction.command else "unknown"
    root_error = getattr(error, "original", error)
    denied = isinstance(error, app_commands.CheckFailure) or isinstance(root_error, app_commands.CheckFailure)
    log_command_usage(interaction, "denied" if denied else "failed")

    if denied:
        await deny(interaction)
        return

    if isinstance(error, app_commands.TransformerError) or isinstance(
        root_error,
        app_commands.TransformerError,
    ):
        await warn(interaction, "That input wasn't recognized. Check the command options and try again.")
        return

    if isinstance(error, app_commands.CommandOnCooldown) or isinstance(
        root_error,
        app_commands.CommandOnCooldown,
    ):
        cooldown_error = (
            error if isinstance(error, app_commands.CommandOnCooldown) else root_error
        )
        await warn(interaction, _format_cooldown_message(cooldown_error.retry_after))
        return

    log_interaction_error(interaction, root_error, source=f"app_command.{command_name}")
    await fail(interaction)


def create_bot(
    paths: ApplicationPaths,
    clash_client: ClashClient,
    ai_client: AIClient,
    google_publisher: GoogleSheetsPublisher,
    workbook_writer: WorkbookWriter,
) -> ElbowHelperBot:
    """Construct the Discord bot without loading settings or starting network I/O."""

    bot = ElbowHelperBot(
        paths=paths,
        guild_id=GUILD_ID,
        clash_client=clash_client,
        text_generator=ai_client,
        agent_model=ai_client,
        google_publisher=google_publisher,
        workbook_writer=workbook_writer,
        publishing=PublishingQueue(),
    )
    bot.prepare_storage = partial(prepare_storage, paths.data_root)
    bot.tree.error(handle_app_command_error)
    store = FamilyStore(paths.data_root / FAMILY_DATABASE)
    bot.workflow_events = EventsStore(paths.data_root / EVENTS_DATABASE)
    bot.channel_renames = ChannelRenames(bot, bot.workflow_events)
    bot.add_listener(bot.channel_renames.on_ready, "on_ready")
    bot.link_service = LinkService(store)

    bot.people_reads = PeopleReads(store, link_service=bot.link_service)
    bot.membership_reads = MembershipReads(store)
    bot.war_reads = WarReads(store)
    bot.cwl_reads = CwlReads(store)
    bot.ranked_reads = RankedReads(store)
    bot.activity_reads = ActivityReads(store)
    bot.raid_reads = RaidReads(store)
    bot.stay_reads = StayReads(store)
    bot.family_collectors = FamilyCollectors(
        bot, store, clash_client, CLANS.values(),
    )

    bot.add_listener(on_app_command_completion)
    bot.add_listener(on_interaction)
    return bot


async def _send_ai_credit_dm(bot: ElbowHelperBot, out_of_credit: bool) -> None:
    agent = bot.get_cog("AgentCog")
    owner = agent.application_owner if agent is not None else None
    if owner is None:
        raise RuntimeError("Application owner identity is unavailable")
    recipient = bot.get_user(owner.member_id)
    if recipient is None:
        recipient = await bot.fetch_user(owner.member_id)
    message = (
        "DeepSeek is out of credit, so I can't answer anyone until it's topped up."
        if out_of_credit
        else "DeepSeek is working again."
    )
    await recipient.send(message, allowed_mentions=discord.AllowedMentions.none())


async def main() -> None:
    """Load process configuration, assemble the application, and run the bot."""

    paths = ApplicationPaths.discover()
    settings = load_runtime_settings(paths)
    await asyncio.to_thread(prepare_storage, paths.data_root)
    await asyncio.to_thread(configure_logging, paths)
    install_asyncio_exception_handler(asyncio.get_running_loop())

    google_publisher = GoogleSheetsPublisher(
        client_id=settings.google_oauth_client_id,
        client_secret=settings.google_oauth_client_secret,
        refresh_token=settings.google_oauth_refresh_token,
        folder_id=settings.google_drive_folder_id,
    )
    workbook_writer = WorkbookWriter()
    ai_client = DeepSeekTextClient(
        settings.deepseek_api_key,
        notify_credit_change=lambda out_of_credit: _send_ai_credit_dm(bot, out_of_credit),
    )
    async with (
        ai_client,
        ClashClient(settings.coc_api_key) as clash_client,
    ):
        bot = create_bot(
            paths,
            clash_client,
            ai_client,
            google_publisher,
            workbook_writer,
        )
        async with bot, DatabaseBackupJob(paths.data_root, ready=bot.boot_complete):
            await bot.start(settings.require_discord_token())


def run() -> None:
    """Run the asynchronous application from a synchronous process entry point."""

    asyncio.run(main())
