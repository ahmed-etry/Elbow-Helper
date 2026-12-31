"""Shared transcript, close and reopen operations for registered tickets."""

from __future__ import annotations

from contextlib import nullcontext
import logging

import chat_exporter
import discord

from elbow_helper.configuration.style import DEFAULT_EMBED_COLOR_HEX
from elbow_helper.infrastructure.discord.application_emojis import loading_status
from elbow_helper.infrastructure.discord.embeds import build_status_embed
from elbow_helper.infrastructure.discord.transcripts import post_transcript

LOGGER = logging.getLogger(__name__)
UNAVAILABLE = "That isn't available any more. Open the list again."


async def _partial(report, issue):
    if report is not None:
        await report(issue)
    return {"status": "partial", "issue": issue}


def _current_controls(info, controls_id):
    return (not info.get("_closing") and info.get("_status") == "closed"
            and info.get("_controls_id", controls_id) == controls_id)


class TicketClosureMixin:
    def _can_use_controls(self, actor, channel, info, hibernation):
        if not info:
            return False
        if info.get("source", "reactivation") == "reactivation":
            return hibernation is not None and hibernation.can_manage_reactivation_ticket(actor)
        return hibernation is None and self.can_manage_registered_ticket(actor, channel, info)

    async def delete_registered_ticket(self, interaction, *, hibernation=None):
        channel = interaction.channel
        async with self.ticket_state.channel_lock(channel.id):
            info = self.ticket_state.registration(channel.id)
            if not self._can_use_controls(interaction.user, channel, info, hibernation):
                await interaction.response.send_message("You don't have permission to use these controls.", ephemeral=True)
                return
            if not _current_controls(info, interaction.message.id):
                await interaction.response.send_message(UNAVAILABLE, ephemeral=True)
                return
            await interaction.response.send_message(
                embed=build_status_embed(
                    await loading_status(interaction.client, "Deleting this ticket"), discord.Color.red(),
                ),
            )
            await self.ticket_state.delete_channel(channel, actor_id=interaction.user.id)

    async def reopen_registered_ticket(self, guild, channel, actor, *, via, hibernation=None, controls_id=None):
        async with self.ticket_state.channel_lock(channel.id):
            info = self.ticket_state.registration(channel.id)
            if via == "agent":
                actor = guild.get_member(actor.id)
            if actor is None or not self._can_use_controls(actor, channel, info, hibernation) or info.get("_closing"):
                return None, False
            if controls_id is not None and not _current_controls(info, controls_id):
                return None, False
            if hibernation is not None:
                owner = await hibernation.reactivation_reopen_state(guild, channel)
            else:
                owner = self.support_reopen_state(guild, channel)
            if owner is None:
                LOGGER.warning("Could not resolve ticket owner for channel %s during reopen.", channel.id)
                return None, False
            closed = info.get("_status") == "closed"
            option = info.get("kind") if closed and info.get("source") in {"panel", "examination", "recruitment"} else None
            async with self._option_lock(owner.id, option) if option else nullcontext():
                if option and (channel.category is None or await self._existing_ticket(channel.category, owner, option)):
                    return owner, False
                overwrite = channel.overwrites_for(owner)
                if closed:
                    # A lost Discord response can still mean the owner has access.
                    await self.ticket_state.cancel_deletion(channel.id)
                elif overwrite.send_messages is not False:
                    return owner, False
                overwrite.send_messages = True
                kind = "Hibernation" if hibernation else "Support"
                try:
                    await channel.set_permissions(owner, overwrite=overwrite, reason=f"{kind} ticket reopened by {actor}")
                except discord.HTTPException:
                    LOGGER.warning("Could not unlock ticket %s for owner %s", channel.id, owner.id)
                    return owner, False
                changed = await self.ticket_state.transition(channel.id, "open", actor_id=actor.id, via=via)
                return owner, changed or not closed

    async def close_support_ticket(self, prepared: dict[str, object], report) -> dict[str, object]:
        async with self.ticket_state.channel_lock(prepared["channel"].id):
            actor = prepared["actor"]
            if prepared.get("via") == "agent":
                actor = prepared["guild"].get_member(actor.id)
            current = self.prepare_support_close(prepared["guild"], prepared["channel"], actor)
            if current["issue"] or current["source"] == "reactivation":
                return await _partial(report, current["issue"] or UNAVAILABLE)
            current["via"] = prepared.get("via", "command")
            return await self.close_registered_ticket(current, report)

    async def close_registered_ticket(self, current, report):
        """Close a validated ticket while its caller holds the channel lock."""
        channel = current["channel"]
        info = current["ticket_info"]
        if info.get("_closing") and info.get("_transcript"):
            return await self._finish_close(current, report, info["_transcript"])
        owner = current["owner"]
        if owner is None:
            owner_id = current.get("owner_id", info.get("owner"))
            if not isinstance(owner_id, int):
                return await _partial(report, UNAVAILABLE)
            try:
                owner = await current["guild"].fetch_member(owner_id)
            except discord.NotFound:
                owner = None
            except discord.HTTPException:
                return await _partial(report, UNAVAILABLE)
            current["owner"] = owner
        if not info.get("_closing"):
            pair = channel.overwrites_for(owner).pair() if owner else None
            closing = {"owner": owner.id if owner else None,
                       "allow": pair[0].value if pair else None,
                       "deny": pair[1].value if pair else None,
                       "actor": current["actor"].id, "via": current["via"]}
            if not await self.ticket_state.set_closing(channel.id, closing):
                return await _partial(report, UNAVAILABLE)
        try:
            if owner is not None:
                locked = channel.overwrites_for(owner)
                locked.send_messages = False
                kind = "Hibernation" if current["source"] == "reactivation" else "Support"
                try:
                    await channel.set_permissions(
                        owner, overwrite=locked, reason=f"{kind} ticket closed by {current['actor']}",
                    )
                except discord.HTTPException:
                    return await _partial(report, UNAVAILABLE)
            return await self._save_and_close(current, report)
        finally:
            info = self.ticket_state.registration(channel.id)
            if info and info.get("_closing") and not info.get("_transcript"):
                await self._restore_interrupted_close(channel, info["_closing"])

    async def _restore_interrupted_close(self, channel, closing):
        if closing.get("owner") is not None:
            overwrite = discord.PermissionOverwrite.from_pair(
                discord.Permissions(closing["allow"]), discord.Permissions(closing["deny"]),
            )
            try:
                owner = channel.guild.get_member(closing["owner"]) or await channel.guild.fetch_member(closing["owner"])
                await channel.set_permissions(owner, overwrite=overwrite, reason="Support ticket close did not finish")
            except discord.NotFound:
                pass
            except discord.HTTPException:
                LOGGER.exception("Could not restore access to support ticket %s", channel.id)
                return
        await self.ticket_state.set_closing(channel.id, None)

    async def recover_ticket_closures(self):
        for key, info in tuple(self.ticket_state.state.items()):
            closing = info.get("_closing")
            if not closing:
                continue
            channel = self.bot.get_channel(int(key))
            if not isinstance(channel, discord.TextChannel):
                continue
            async with self.ticket_state.channel_lock(channel.id):
                info = self.ticket_state.registration(channel.id)
                if not info or not info.get("_closing"):
                    continue
                if not info.get("_transcript"):
                    await self._restore_interrupted_close(channel, info["_closing"])
                    continue
                closing = info["_closing"]
                actor = channel.guild.get_member(closing["actor"]) or discord.Object(id=closing["actor"])
                prepared = {"guild": channel.guild, "channel": channel, "actor": actor,
                            "via": closing["via"], "source": info.get("source", "reactivation")}
                await self._finish_close(prepared, None, info["_transcript"])

    async def _save_and_close(self, prepared, report):
        guild, channel = prepared["guild"], prepared["channel"]
        reactivation = prepared["source"] == "reactivation"
        recruitment = prepared["source"] == "recruitment"
        status = None

        async def failed(issue):
            if status is not None:
                try:
                    await status.edit(embed=build_status_embed("Transcript Couldn't Be Saved", discord.Color.red()))
                except discord.HTTPException:
                    LOGGER.warning("Could not update transcript status message for ticket %s", channel.id)
            return await _partial(report, issue)

        try:
            status = await channel.send(embed=build_status_embed("Saving Transcript", discord.Color.gold()))
            options = {"military_time": True, "bot": self.bot} if reactivation or recruitment else {}
            try:
                transcript = await chat_exporter.export(
                    channel, limit=None, tz_info="UTC", raise_exceptions=True, **options,
                )
            except Exception:
                LOGGER.exception("Transcript export failed for ticket %s", channel.id)
                transcript = None
            data = transcript.encode() if transcript else b""
            if not data or len(data) > guild.filesize_limit:
                LOGGER.warning("Cannot upload transcript for #%s (%s bytes)", channel.name, len(data))
                return await failed("I couldn't generate the transcript. Try again in a moment." if reactivation else
                                    "I couldn't generate the transcript for this ticket. Try again in a moment.")

            log_channel_id = prepared["log_channel_id"]
            log_channel = guild.get_channel(log_channel_id)
            if log_channel is None:
                return await failed("The transcript log channel hasn't been set up.")
            info = prepared["ticket_info"]
            owner = prepared["owner"]
            ticket_type = {
                "examination": "Promotion Ticket",
                "reactivation": "Reactivation Ticket",
                "recruitment": "Recruitment Ticket",
            }.get(prepared["source"], "Support Ticket")
            link_id = {
                "reactivation": "hibernation_transcript_link",
                "recruitment": "recruitment_transcript_link",
            }.get(prepared["source"], "support_transcript_link")
            owner_id = owner.id if owner else info.get("owner")
            log_message_id = await post_transcript(
                channel, log_channel, data, owner=owner, owner_label=f"<@{owner_id}>" if owner_id else channel.topic,
                ticket_type=ticket_type, link_id=link_id, panel=info.get("panel"),
            )
            if log_message_id is None:
                return await failed("I couldn't save the transcript. Try again in a moment.")
            if not await self.ticket_state.save_transcript(channel.id, log_channel_id, log_message_id, status_id=status.id):
                return await failed(UNAVAILABLE)
        except (discord.HTTPException, OSError, RuntimeError, TypeError, ValueError):
            LOGGER.exception("Failed saving transcript for ticket %s", channel.id)
            if reactivation and status is None:
                return await failed("I couldn't post the ticket close update. Try again in a moment.")
            return await failed("I couldn't save the transcript. Try again in a moment.")
        info = self.ticket_state.registration(channel.id)
        if not info or not info.get("_transcript"):
            return await _partial(report, UNAVAILABLE)
        saved = info["_transcript"]
        return await self._finish_close(prepared, report, saved)

    @staticmethod
    def _controls_title(source):
        return "Recruitment Ticket Controls" if source == "recruitment" else "Support Ticket Controls"

    async def _finish_close(self, prepared, report, saved):
        channel, actor = prepared["channel"], prepared["actor"]
        log_channel_id = saved["channel"]
        transcript_saved_text = f"Transcript saved to <#{log_channel_id}>"
        try:
            if prepared["source"] == "reactivation":
                hibernation = self.bot.get_cog("Hibernate")
                if hibernation is None:
                    return await _partial(report, UNAVAILABLE)
                view = hibernation._build_close_ticket_confirm_view()
                title = "Reactivation Ticket Controls"
            else:
                view = self.build_confirm_view()
                title = self._controls_title(prepared["source"])
            description = f"```\n{title}\n```"
            delete_at = saved.get("delete_at")
            if delete_at is not None:
                description += (f"\nThis ticket will be automatically deleted <t:{delete_at}:R> "
                                "if you don’t delete it yourself. Reopen it to cancel.")
            embeds = [
                build_status_embed(f"Ticket Closed by <@{actor.id}>", discord.Color.gold()),
                build_status_embed(transcript_saved_text, discord.Color.green()),
                discord.Embed(description=description, color=discord.Color(DEFAULT_EMBED_COLOR_HEX)),
            ]
            # Reuse the saving message on restart, even if Discord already applied the edit.
            status_id = saved.get("status_id")
            if status_id is not None:
                status = channel.get_partial_message(status_id)
                try:
                    controls = await status.edit(embeds=embeds, view=view)
                except discord.NotFound:
                    controls = await channel.send(embeds=embeds, view=view)
            else:
                # Older interrupted closes did not store their status message ID.
                controls = await channel.send(embeds=embeds, view=view)
            if not await self.ticket_state.transition(
                channel.id, "closed", actor_id=actor.id, via=prepared["via"], controls_id=controls.id,
            ):
                return await _partial(report, UNAVAILABLE)
        except (discord.HTTPException, RuntimeError, TypeError, ValueError):
            LOGGER.exception("Failed finishing close for ticket %s", channel.id)
            if report is not None:
                await report(f"{transcript_saved_text}\n"
                             f"https://discord.com/channels/{prepared['guild'].id}/{log_channel_id}/{saved['message']}")
            return await _partial(report, UNAVAILABLE)
        return {"status": "complete", "log_channel_id": log_channel_id,
                "log_message_id": saved["message"], "transcript_uploaded": True}
