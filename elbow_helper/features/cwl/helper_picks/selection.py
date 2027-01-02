"""Save helper choices and apply clan roles."""

import asyncio
from collections import Counter
from dataclasses import replace
from datetime import timedelta
import logging

import discord

from elbow_helper.configuration.clans import CLAN_CWL_HELPER_ROLE_IDS
from elbow_helper.configuration.roles import HELPER_CWL_BASE_ROLE_ID
from elbow_helper.domain.cwl_season import scheduled_start
from elbow_helper.infrastructure.discord.interactions import DEFAULT_FAILURE_MESSAGE
from elbow_helper.infrastructure.discord.war_emojis import cwl_league_emoji_name

from ..config import CWL_CLAN_NAMES
from .art import BOARD_ORDER
from .views import _emoji, may_move_helpers, text_view


LOGGER = logging.getLogger(__name__)


def _pick_order(members, state):
    if "pick_order" in state:
        return state["pick_order"]
    order = {}
    for member_id, assignments in members.items():
        for code in assignments:
            order.setdefault(code, []).append(member_id)
    return order


class CwlHelperSelectionMixin:
    async def _current_helper_picks(self, guild, season):
        state = self._helper_state(season)
        members = state.get('members', {})
        # A saved pick can outlive its Discord account. A partial member
        # cache alone doesn't establish that someone left.
        present = {}
        for uid, picks in members.items():
            if guild.get_member(int(uid)) is None:
                if guild.chunked:
                    continue
                try:
                    await guild.fetch_member(int(uid))
                except discord.NotFound:
                    continue
            present[uid] = picks
        # If both Discord accounts are still here after a transfer, the
        # current link decides which pick owns the tag. Names aren't unique.
        counts = Counter(tag for picks in present.values() for tag, _ in picks.values())
        shared = tuple(tag for tag, count in counts.items() if count > 1)
        if shared:
            links = await asyncio.to_thread(self.account_links.get_links_by_tags, shared)
            for uid, picks in present.items():
                present[uid] = {code: pick for code, pick in picks.items()
                                if not links.get(pick[0]) or str(links[pick[0]]['discord_user_id']) == uid}
        order = {code: [uid for uid in ids if code in present.get(uid, {})]
                 for code, ids in _pick_order(members, state).items()}
        return {**state, 'members': present, 'pick_order': order}

    def _may_edit_helper_picks(self, actor, season, member_id, *, allow_move=True):
        if self._latest_helper_signup() != season or not self._helper_state(season).get('roles_reset'):
            return False
        if allow_move and may_move_helpers(actor):
            return True
        return (self._open_helper_season() == season and actor.id == member_id
                and bool(actor.get_role(HELPER_CWL_BASE_ROLE_ID)))

    async def _remove_inactive_helper_roles(self, guild, season):
        state = self._helper_state(season)
        complete = True
        for member_id in state['sat_out']:
            if str(member_id) in state['members']:
                continue
            try:
                member = await guild.fetch_member(member_id)
            except discord.NotFound:
                continue
            except discord.HTTPException:
                LOGGER.exception('Could not read inactive CWL helper %s', member_id)
                complete = False
                continue
            if role := member.get_role(HELPER_CWL_BASE_ROLE_ID):
                try:
                    await member.remove_roles(role, reason=f'CWL helpers for {scheduled_start(season):%B}')
                except discord.HTTPException:
                    LOGGER.exception('Could not remove Helper CWL from member %s', member_id)
                    complete = False
        return complete

    async def _reset_helper_clans(self, guild, season):
        state = self._helper_state(season)
        role_ids = set(CLAN_CWL_HELPER_ROLE_IDS.values())
        if not state:
            members = []
            try:
                async for member in guild.fetch_members(limit=None):
                    members.append(member)
            except discord.HTTPException:
                LOGGER.exception('Could not list all members for CWL helper role reset')
                return False
            if guild.member_count is not None and len(members) < guild.member_count:
                LOGGER.warning('Incomplete member list for CWL helper role reset in %s', guild.id)
                return False
            eligible = sorted(member.id for member in members if member.get_role(HELPER_CWL_BASE_ROLE_ID))
            two_seasons = set(eligible)
            past_month = scheduled_start(season)
            for _ in range(2):
                past_month = (past_month.replace(day=1) - timedelta(days=1)).replace(day=1)
                past = self._season_state['seasons'].get(past_month.strftime('%Y-%m'), {})
                previous = past.get('helper_picks', {})
                two_seasons.intersection_update(previous.get('eligible', ()) if 'started' in past else ())
                two_seasons.difference_update(map(int, previous.get('members', {})))
            state = {
                'members': {}, 'eligible': eligible, 'sat_out': sorted(two_seasons),
                'reset_members': {str(member.id): sorted(role_ids.intersection(role.id for role in member.roles))
                                  for member in members if any(role.id in role_ids for role in member.roles)},
            }
            await self._update_helper_state(season, **state)
        remaining = {}
        for member_id, roles in state['reset_members'].items():
            try:
                member = await guild.fetch_member(int(member_id))
                remove = [role for role_id in roles if (role := member.get_role(role_id)) is not None]
                if remove:
                    await member.remove_roles(*remove, reason=f'CWL helpers for {scheduled_start(season):%B}')
            except discord.NotFound:
                pass
            except discord.HTTPException:
                LOGGER.exception('Could not clear CWL helper roles from member %s', member_id)
                remaining[member_id] = roles
        def finish_reset(seasons):
            picks = seasons[season]['helper_picks']
            pending = picks['reset_members']
            remaining_ids = pending.keys() & remaining.keys()
            if remaining_ids:
                picks['reset_members'] = {member_id: pending[member_id] for member_id in remaining_ids}
            else:
                del picks['reset_members']
                picks['roles_reset'] = True
            return True

        await self._edit_season_state(finish_reset)
        return self._helper_state(season).get('roles_reset', False)

    def _helper_clan_name(self, code):
        return discord.utils.escape_mentions(discord.utils.escape_markdown(CWL_CLAN_NAMES[code]))

    def _helper_clan_options(self):
        # Keep the approved board and menu order for the current CWL clans.
        codes = dict.fromkeys((*BOARD_ORDER, *CWL_CLAN_NAMES))
        return [discord.SelectOption(label=CWL_CLAN_NAMES[code], value=code, emoji=_emoji(
            self._helper_emojis.current, cwl_league_emoji_name(self._helper_looks.get(code, (None, None))[0]),
        )) for code in codes if code in CWL_CLAN_NAMES and code in CLAN_CWL_HELPER_ROLE_IDS]

    async def _linked_helper_accounts(self, member_id):
        accounts = await asyncio.to_thread(self._helper_accounts.for_member, member_id)
        missing = [account for account in accounts if not account.townhall]
        if missing:
            profiles = await asyncio.gather(*(self.profiles.player(account.player_tag) for account in missing))
            updated = {}
            for account, profile in zip(missing, profiles):
                if profile.ok:
                    updated[account.player_tag] = replace(
                        account, player_name=profile.payload.get('name') or account.player_name,
                        townhall=profile.payload.get('townHallLevel') or 0,
                    )
            accounts = [updated.get(account.player_tag, account) for account in accounts]
        return sorted(accounts, key=lambda account: (-account.townhall, account.player_name.casefold(), account.player_tag))

    async def _save_helper_picks(self, interaction, flow):
        async with self._helper_picks_lock:
            success = await self._commit_helper_picks(interaction, flow)
        if not success:
            text = DEFAULT_FAILURE_MESSAGE
        elif not flow.picks:
            text = flow._say("You're not helping any clan this CWL.", "{name} isn't helping any clan this CWL.")
        else:
            parts = [f'{self._helper_clan_name(code)} as '
                     f'{discord.utils.escape_mentions(discord.utils.escape_markdown(name))}'
                     for code, (_, name) in flow.picks.items()]
            listing = parts[0] if len(parts) == 1 else f'{", ".join(parts[:-1])} and {parts[-1]}'
            tick = self._helper_emojis.current.get('GreenTick')
            who = "You're helping" if flow.subject is None else f'{flow.subject} is helping'
            text = f"{tick or ''} {who} {listing}.".lstrip()
        await interaction.edit_original_response(view=text_view(text), allowed_mentions=discord.AllowedMentions.none())

    async def _commit_helper_picks(self, interaction, flow):
        actor = interaction.user
        if not self._may_edit_helper_picks(actor, flow.season, flow.member_id, allow_move=flow.allow_move):
            return False
        can_move = flow.allow_move and may_move_helpers(actor)
        member_id = str(flow.member_id)
        if flow.picks:
            accounts = await asyncio.to_thread(self._helper_accounts.for_member, flow.member_id)
            linked = {account.player_tag: account.player_name for account in accounts}
            if (len({tag for tag, _ in flow.picks.values()}) != len(flow.picks)
                    or any(code not in CLAN_CWL_HELPER_ROLE_IDS or tag not in linked
                           for code, (tag, _) in flow.picks.items())):
                return False
            if any((draft := self._bonus_draft(code, flow.season)) and draft.get('post_id')
                   for code in flow.picks.keys() - flow.original.keys()):
                return False
            flow.picks = {code: (tag, linked[tag] if linked[tag] != tag else name)
                          for code, (tag, name) in flow.picks.items()}
        def queue(seasons):
            entry = seasons[flow.season]
            state = entry.get('helper_picks', {})
            if (any(key > flow.season and 'signup_opened' in entry for key, entry in seasons.items())
                    or ('started' in entry and not can_move)
                    or not state.get('roles_reset') or state.get('pending')
                    or state['members'].get(member_id, {}) != flow.original):
                return False
            state['pending'] = {'member': member_id, 'picks': {code: list(pick) for code, pick in flow.picks.items()}}
            return True

        if not await self._edit_season_state(queue):
            return False
        try:
            return await self._apply_helper_roles(flow.season, interaction.guild)
        finally:
            self._season_check_requested.set()

    async def _undo_helper_roles(self, season, member, changed, reason):
        for code, role, added in reversed(changed):
            try:
                async with self._helper_role_locks[code]:
                    if added:
                        await member.remove_roles(role, reason=reason)
                    elif not ((draft := self._bonus_draft(code, season)) and draft.get('post_id')):
                        await member.add_roles(role, reason=reason)
            except discord.HTTPException:
                LOGGER.exception('Could not undo CWL helper role %s for member %s', role.id, member.id)

    async def _apply_helper_roles(self, season, guild):
        state = self._helper_state(season)
        pending = state['pending']
        member_id, desired = pending['member'], pending['picks']
        current = dict(state['members'].get(member_id, {}))

        def clear_pending(seasons):
            picks = seasons[season]['helper_picks']
            if picks.get('pending') != pending:
                return False
            del picks['pending']
            return True

        try:
            member = await guild.fetch_member(int(member_id))
        except discord.NotFound:
            await self._edit_season_state(clear_pending)
            return False
        except discord.HTTPException:
            LOGGER.exception('Could not read member %s for CWL helper picks', member_id)
            await self._edit_season_state(clear_pending)
            return False
        changed = []

        async def give_up():
            await self._undo_helper_roles(season, member, changed, reason)
            await self._edit_season_state(clear_pending)
            return False

        reason = f'CWL helpers for {scheduled_start(season):%B}'
        for code in sorted(current.keys() | desired.keys(), key=lambda key: (key not in desired, key)):
            role_id = CLAN_CWL_HELPER_ROLE_IDS.get(code)
            role = guild.get_role(role_id) if role_id else None
            try:
                if code in desired:
                    draft = self._bonus_draft(code, season)
                    if draft and draft.get('post_id'):
                        continue
                    if role is None:
                        return await give_up()
                    async with self._helper_role_locks[code]:
                        draft = self._bonus_draft(code, season)
                        if not (draft and draft.get('post_id')) and not member.get_role(role.id):
                            await member.add_roles(role, reason=reason)
                            changed.append((code, role, True))
                elif role is not None and member.get_role(role.id):
                    await member.remove_roles(role, reason=reason)
                    changed.append((code, role, False))
            except discord.HTTPException:
                LOGGER.exception('Could not change CWL helper role %s for member %s', role_id, member_id)
                return await give_up()

        def commit(seasons):
            entry = seasons[season]
            picks = entry['helper_picks']
            if picks.get('pending') != pending:
                return False
            members = picks['members']
            order = _pick_order(members, picks)
            previous = members.get(member_id, {})
            for code in previous.keys() - desired.keys():
                order[code].remove(member_id)
            for code in desired.keys() - previous.keys():
                order.setdefault(code, []).append(member_id)
                if 'started' in entry:
                    late = picks.setdefault('late_helpers', {}).setdefault(code, [])
                    if int(member_id) not in late:
                        late.append(int(member_id))
            if desired:
                members[member_id] = desired
            else:
                members.pop(member_id, None)
            picks['pick_order'] = order
            del picks['pending']
            return True

        return await self._edit_season_state(commit)
