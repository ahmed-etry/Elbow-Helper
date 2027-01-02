"""Monthly CWL helper picks and their Discord roles."""

import asyncio
from datetime import datetime, timezone
from io import BytesIO
import logging

import discord
from discord.ext import commands

from elbow_helper.configuration.roles import HELPER_CWL_BASE_ROLE_ID, LEAD_CWL_ROLE_ID
from elbow_helper.configuration.style import DEFAULT_EMBED_COLOR_HEX
from elbow_helper.domain.cwl_season import SECOND, helper_threads_open_at, scheduled_start
from elbow_helper.features.rosters.services.accounts import RosterAccountDirectory
from elbow_helper.infrastructure.discord.application_emojis import get_application_emoji_provider
from elbow_helper.infrastructure.discord.war_emojis import cwl_league_emoji_name

from ..config import CWL_CLAN_TAGS, CWL_HQ_CHANNEL_ID
from .art import HelperBoard, board_key
from .selection import CwlHelperSelectionMixin, _pick_order
from .views import HelperPostView


LOGGER = logging.getLogger(__name__)
EMOJIS = ('war_sword', 'war_shield', 'Clock', 'RedCross', 'GreenTick', 'letsgoooooo')
BANNER = 'banner.png'
BOARD = 'helpers-board.png'
GAP = '\n\u200b'


def _board_picks(members, state):
    return {code: tuple(members[member_id][code][1] for member_id in ids)
            for code, ids in _pick_order(members, state).items() if ids}


def _started_content(season):
    return f'{scheduled_start(season):%B} CWL has started! Here is who is helping each clan'


def _pick_description(season, rooms_open):
    description = "Pick the clans you'll help this CWL. You get their helper roles right away. "
    if rooms_open:
        return description + "You'll be pinged in each clan's discussion room when you pick it." + GAP
    opening = discord.utils.format_dt(helper_threads_open_at(season), "f")
    return description + f"You'll be pinged when the discussion rooms open on {opening}." + GAP


def _embeds(season, emojis, sat_out, started, rooms_open=False):
    month = scheduled_start(season)
    banner = discord.Embed(color=DEFAULT_EMBED_COLOR_HEX).set_image(url=f'attachment://{BANNER}')
    post = discord.Embed(
        title=f'{month:%B} CWL Helpers', color=DEFAULT_EMBED_COLOR_HEX,
    ).set_image(url=f'attachment://{BOARD}')
    if started is not None:
        post.description = 'These are the helpers for each clan this CWL.' + GAP
        post.add_field(name='Changing picks', inline=False, value=(
            f'{emojis.get("war_shield") or ""} <@&{LEAD_CWL_ROLE_ID}> can still move helpers '
            f'with Manage Helpers{GAP}'
        ).lstrip())
        actual_start = datetime.fromtimestamp(started / SECOND, timezone.utc)
        post.add_field(name='CWL started', inline=False,
                       value=f'{emojis.get("Clock") or ""} {discord.utils.format_dt(actual_start, "R")}'.lstrip())
        return [banner, post]

    post.description = _pick_description(season, rooms_open)
    post.add_field(name='Changing picks', inline=False,
                   value=f'{emojis.get("war_sword") or ""} Press Pick My Clans again before CWL starts{GAP}'.lstrip())
    post.add_field(name='Picks are a preference', inline=False, value=(
        f'{emojis.get("war_shield") or ""} <@&{LEAD_CWL_ROLE_ID}> may work out a move with you '
        f'where help is needed most{GAP}'
    ).lstrip())
    post.add_field(name='CWL starts', inline=False,
                   value=f'{emojis.get("Clock") or ""} {discord.utils.format_dt(month, "R")}{GAP}'.lstrip())
    if sat_out:
        warning = f'Pick a clan before CWL starts to keep <@&{HELPER_CWL_BASE_ROLE_ID}>.'
        lines, group = [], []
        prefix = emojis.get('RedCross') or ''
        for member_id in sat_out:
            name = f'<@{member_id}>'
            if len(', '.join([*group, name])) > 900:
                lines.append(', '.join(group))
                group = []
            group.append(name)
        lines.append(', '.join(group))
        for index, line in enumerate(lines):
            suffix = f'. {warning}{GAP}' if index == len(lines) - 1 else ''
            post.add_field(name='Sat out two seasons', value=f'{prefix} {line}{suffix}'.lstrip(), inline=False)
    return [banner, post]


class CwlHelperPicksMixin(CwlHelperSelectionMixin):
    def _init_helper_picks(self):
        self._helper_picks_lock = asyncio.Lock()
        self._helper_role_locks = {code: asyncio.Lock() for code in CWL_CLAN_TAGS}
        self._helper_board = HelperBoard(self.bot.paths.data_root, self.bot.http.get_from_cdn)
        self._helper_accounts = RosterAccountDirectory(self.account_links)
        self._helper_emojis = get_application_emoji_provider(self.bot)
        self._helper_looks = {}
        self._helper_message = None
        self._helper_view = HelperPostView(self)
        self.bot.add_view(self._helper_view)

    @commands.Cog.listener('on_ready')
    async def _check_helper_post_on_ready(self):
        self._helper_message = None
        self._season_check_requested.set()

    @commands.Cog.listener('on_raw_message_delete')
    async def _helper_post_deleted(self, payload):
        self._forget_deleted_helper_post(payload.channel_id, {payload.message_id})

    @commands.Cog.listener('on_raw_bulk_message_delete')
    async def _helper_posts_deleted(self, payload):
        self._forget_deleted_helper_post(payload.channel_id, payload.message_ids)

    def _forget_deleted_helper_post(self, channel_id, ids):
        season = self._latest_helper_signup()
        if channel_id != CWL_HQ_CHANNEL_ID or season is None:
            return
        if (self._helper_state(season).get('message_id') in ids
                or getattr(self._helper_message, 'id', None) in ids):
            self._helper_message = None
            self._season_check_requested.set()

    def _helper_state(self, season):
        return self._season_state['seasons'][season].get('helper_picks', {})

    def _latest_helper_signup(self):
        return max((key for key, entry in self._season_state['seasons'].items() if 'signup_opened' in entry),
                   default=None)

    def _open_helper_season(self):
        season = self._latest_helper_signup()
        if season is None or 'started' in self._season_state['seasons'][season]:
            return None
        return season

    async def _update_helper_state(self, season, **fields):
        def edit(seasons):
            seasons[season].setdefault('helper_picks', {}).update(fields)
            return True
        await self._edit_season_state(edit)

    @commands.Cog.listener("on_cwl_signup_opened")
    @commands.Cog.listener("on_cwl_started")
    @commands.Cog.listener("on_cwl_seasons_checked")
    async def _refresh_helper_picks(self, *_moment):
        if self._helper_picks_lock.locked():
            return
        async with self._helper_picks_lock:
            await self._sync_helper_post()

    async def _sync_helper_post(self):
        season = self._latest_helper_signup()
        if season is None:
            return
        state = self._helper_state(season)
        channel = await self._season_channel(CWL_HQ_CHANNEL_ID)
        if channel is None:
            return
        previous_pins_complete = await self._retry_previous_helper_pins(channel, season)
        if not state and not await self._close_previous_helper_post(channel, season):
            return
        if not state.get('roles_reset'):
            if not await self._reset_helper_clans(channel.guild, season):
                return
            state = self._helper_state(season)
        if state.get('pending'):
            await self._apply_helper_roles(season, channel.guild)
            state = self._helper_state(season)

        started = self._season_state['seasons'][season].get('started')
        is_open = started is None
        started_content = _started_content(season) if not is_open else None
        if not is_open and not state.get('pending'):
            await self._deliver_season_action(season, 'inactive_helper_roles', self._remove_inactive_helper_roles,
                                              channel.guild, season)
        appearances = await self.cwl_groups.reads.clan_appearances(CWL_CLAN_TAGS.values())
        self._helper_looks = {code: appearances[tag] for code, tag in CWL_CLAN_TAGS.items()}
        message = await self._find_helper_post(channel, season, state)
        self._helper_message = message
        state = await self._current_helper_picks(channel.guild, season)
        members = state['members']
        sat_out = tuple(member_id for member_id in state['sat_out'] if str(member_id) not in members) if is_open else ()
        picks = _board_picks(members, state)
        key = board_key(self._helper_looks, picks)
        board_changed = message is None or key != state.get('board_key')
        controls_changed = False
        if message is not None:
            buttons = {button.custom_id: (button.label, button.disabled)
                       for row in message.components for button in row.children}
            expected = {button.custom_id: (button.label, button.disabled)
                        for button in HelperPostView(self, is_open=is_open).children}
            controls_changed = state.get('message_id') != message.id or buttons != expected
        content_changed = message is not None and not is_open and message.content != started_content
        rooms_open = is_open and self._utc_now() >= helper_threads_open_at(season)
        timing_changed = is_open and message is not None and (
            len(message.embeds) < 2 or message.embeds[1].description != _pick_description(season, rooms_open)
        )
        if (not board_changed and not controls_changed and not content_changed and not timing_changed
                and state.get('showing_sat_out') == list(sat_out)
                and state.get('open') == is_open):
            if previous_pins_complete:
                await self._sync_helper_pin(season, message)
            return

        league_emojis = {name for league, _ in self._helper_looks.values() if (name := cwl_league_emoji_name(league))}
        emojis = await self._helper_emojis.get(required_names=(*EMOJIS, *sorted(league_emojis)))
        embeds = _embeds(season, emojis, sat_out, started, rooms_open)
        view = HelperPostView(self, emojis, is_open=is_open)
        if message is None:
            message = await self._post_helper_board(
                channel, season, state, embeds, view, emojis, key, picks, started_content,
            )
        else:
            fields = {'embeds': embeds, 'allowed_mentions': discord.AllowedMentions.none()}
            if controls_changed:
                fields['view'] = view
            if content_changed:
                fields['content'] = started_content
            if board_changed:
                banner, png = await asyncio.gather(self._helper_board.banner(),
                                                   self._helper_board.render(key, self._helper_looks, picks))
                fields['attachments'] = [discord.File(BytesIO(banner), filename=BANNER),
                                         discord.File(BytesIO(png), filename=BOARD)]
            result = await self.bot.publishing.edit_message(message, **fields)
            if not result:
                if isinstance(result.error, discord.NotFound):
                    self._helper_message = None
                    self._season_check_requested.set()
                return
            message = result.value
        self._helper_message = message
        def remember_post(seasons):
            entry = seasons[season]
            picks = entry['helper_picks']
            picks.update(message_id=message.id, board_key=key, open=is_open)
            if picks.get('pinned_message_id') != message.id:
                picks['pin_pending'] = True
            if all(member_id in picks['sat_out'] for member_id in sat_out):
                picks['showing_sat_out'] = list(sat_out)
            else:
                picks.pop('showing_sat_out', None)
            return True

        await self._edit_season_state(remember_post)
        if previous_pins_complete:
            await self._sync_helper_pin(season, message)

    async def _retry_previous_helper_pins(self, channel, season):
        for key in sorted(self._season_state['seasons']):
            state = self._helper_state(key)
            if key >= season or not state.get('pin_pending'):
                continue
            try:
                message = await channel.fetch_message(state['message_id'])
            except discord.NotFound:
                await self._update_helper_state(key, pin_pending=False)
            except discord.HTTPException:
                LOGGER.exception('Could not fetch CWL helper post %s for pinning', state['message_id'])
            else:
                await self._sync_helper_pin(key, message)
            if self._helper_state(key).get('pin_pending'):
                # Discord orders pins by pin time.
                return False
        return True

    async def _sync_helper_pin(self, season, message):
        state = self._helper_state(season)
        if state.get('pinned_message_id') == message.id:
            return
        if not state.get('pin_pending'):
            await self._update_helper_state(season, pin_pending=True)
        needs_pin = not message.pinned
        found_notice = False
        try:
            if needs_pin:
                await message.pin()
            async for notice in message.channel.history(limit=None, after=message):
                if (notice.type == discord.MessageType.pins_add and notice.author.id == self.bot.user.id
                        and notice.reference is not None and notice.reference.message_id == message.id):
                    found_notice = True
                    try:
                        await notice.delete()
                    except discord.NotFound:
                        pass
        except discord.HTTPException:
            LOGGER.exception('Could not finish pinning CWL helper post %s', message.id)
            return
        # A new notice may reach channel history after the pin request returns.
        if needs_pin and not found_notice:
            return
        await self._update_helper_state(season, pinned_message_id=message.id, pin_pending=False)

    async def _close_previous_helper_post(self, channel, season):
        previous = max((key for key, entry in self._season_state['seasons'].items()
                        if key < season and entry.get('helper_picks', {}).get('message_id')), default=None)
        if previous is None:
            return True
        state = self._helper_state(previous)
        if not state.get('retired'):
            fields = {'view': None}
            if state.get('open'):
                fields['content'] = ''
            result = await self.bot.publishing.edit_message(
                channel.get_partial_message(state['message_id']), **fields,
            )
            if result or isinstance(result.error, discord.NotFound):
                await self._update_helper_state(previous, open=False, retired=True)
            else:
                return False
        return True

    async def _find_helper_post(self, channel, season, state):
        message_id = state.get('message_id')
        if message_id is not None:
            if self._helper_message is not None and self._helper_message.id == message_id:
                return self._helper_message
            try:
                return await channel.fetch_message(message_id)
            except discord.NotFound:
                pass
        # A send can reach Discord before the message ID reaches the season record.
        opened_at = self._season_state['seasons'][season]['signup_opened']
        after = (discord.utils.snowflake_time(message_id) if message_id else
                 datetime.fromtimestamp(opened_at / SECOND, timezone.utc))
        title = f'{scheduled_start(season):%B} CWL Helpers'
        started_content = _started_content(season)
        async for message in channel.history(limit=None, after=after):
            if (message.author.id == self.bot.user.id and len(message.embeds) == 2
                    and message.embeds[1].title == title
                    and (message.content in ('', started_content)
                         or message.content.startswith(f'<@&{HELPER_CWL_BASE_ROLE_ID}> '))):
                return message
        return None

    async def _post_helper_board(self, channel, season, state, embeds, view, emojis, key, picks, started_content):
        banner, png = await asyncio.gather(self._helper_board.banner(),
                                           self._helper_board.render(key, self._helper_looks, picks))
        replaced = state.get('message_id')
        content = started_content
        if started_content is None:
            month = scheduled_start(season)
            content = (f'<@&{HELPER_CWL_BASE_ROLE_ID}> {month:%B} CWL is around the corner! '
                       f'Picks are open, grab your clans {emojis.get("letsgoooooo") or ""}').rstrip()
        mentions = discord.AllowedMentions.none()
        if not replaced and started_content is None:
            mentions = discord.AllowedMentions(
                everyone=False, users=False, replied_user=False, roles=[discord.Object(HELPER_CWL_BASE_ROLE_ID)],
            )
        return await channel.send(
            content, embeds=embeds, view=view, allowed_mentions=mentions,
            nonce=f'cwl-h-{replaced or season}', files=[discord.File(BytesIO(banner), filename=BANNER),
                                                       discord.File(BytesIO(png), filename=BOARD)],
        )
