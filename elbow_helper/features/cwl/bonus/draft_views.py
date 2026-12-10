"""Private picks and confirmation for a CWL bonus draft."""

import discord

from elbow_helper.configuration.clans import CLAN_CWL_HELPER_ROLE_IDS
from elbow_helper.configuration.guild import GUILD_ID
from elbow_helper.configuration.roles import LEAD_CWL_ROLE_ID
from elbow_helper.infrastructure.discord.interactions import DEFAULT_FAILURE_MESSAGE, fail
from elbow_helper.infrastructure.discord.pagination import NEXT_PAGE_LABEL, PREV_PAGE_LABEL
from elbow_helper.infrastructure.discord.views import BaseErrorModal, BaseTimeoutView

from ..helper_picks.views import _emoji
from .draft import account_name, confirm_text, star_score


PAGE_SIZE = 25


async def _may_use(interaction, code):
    helper_role = CLAN_CWL_HELPER_ROLE_IDS[code]
    member = interaction.user
    if (interaction.guild_id == GUILD_ID and isinstance(member, discord.Member)
            and (member.get_role(helper_role) or member.get_role(LEAD_CWL_ROLE_ID))):
        return True
    await interaction.response.send_message(
        f"Only <@&{helper_role}> and <@&{LEAD_CWL_ROLE_ID}> can use this draft.",
        ephemeral=True, allowed_mentions=discord.AllowedMentions.none(),
    )
    return False


class BonusDraftView(BaseTimeoutView):
    def __init__(self, cog, code, catalog=None, *, can_post=True):
        super().__init__(timeout=None)
        self.cog, self.code = cog, code
        for action, label, style, name, callback in (
            ("post", "Post Bonuses", discord.ButtonStyle.success, "cwl_medal", self.post),
            ("picks", "Change Picks", discord.ButtonStyle.secondary, "refresh", self.change_picks),
        ):
            button = discord.ui.Button(label=label, style=style, emoji=_emoji(catalog, name) if catalog else None,
                                       custom_id=f"cwl:bonus_draft:{action}:{code.lower()}",
                                       disabled=action == "post" and not can_post)
            button.callback = callback
            self.add_item(button)

    async def interaction_check(self, interaction):
        return await _may_use(interaction, self.code)

    async def change_picks(self, interaction):
        draft = self.cog.bonus_draft_for_message(self.code, interaction.message)
        if not draft or draft.get("post_id") or draft.get("pending_post"):
            return await fail(interaction)
        await interaction.response.send_message(view=BonusPicksView(self.cog, self.code, draft), ephemeral=True)

    async def post(self, interaction):
        draft = self.cog.bonus_draft_for_message(self.code, interaction.message)
        if not draft or draft.get("post_id") or not draft["picks"]:
            return await fail(interaction)
        await interaction.response.defer(ephemeral=True, thinking=True)
        post = await self.cog.bonus_post_preview(self.code, draft)
        view = BonusConfirmView(self.cog, self.code, draft["season"], draft["picks"], post,
                                pending=bool(draft.get("pending_post")))
        await interaction.edit_original_response(content=view.content, view=view,
                                                 allowed_mentions=discord.AllowedMentions.none())


class BonusPicksView(BaseTimeoutView):
    def __init__(self, cog, code, draft):
        super().__init__(timeout=300)
        self.cog, self.code, self.season = cog, code, draft["season"]
        self.accounts, self.count = draft["accounts"], draft["count"]
        self.before, self.picks = draft["picks"], set(draft["picks"])
        self.page = 0
        self.select = discord.ui.Select(min_values=0)
        self.select.callback = self.choose
        self.add_item(self.select)
        self.previous.label = PREV_PAGE_LABEL
        self.next.label = NEXT_PAGE_LABEL
        if len(self.accounts) <= PAGE_SIZE:
            self.remove_item(self.previous)
            self.remove_item(self.next)
        self.refresh()

    async def interaction_check(self, interaction):
        return await _may_use(interaction, self.code)

    def page_accounts(self):
        return self.accounts[self.page * PAGE_SIZE:(self.page + 1) * PAGE_SIZE]

    def refresh(self):
        self.select.options = [discord.SelectOption(
            label=account_name(account), value=account["tag"],
            default=account["tag"] in self.picks, description=star_score(account).replace("`", ""),
        ) for account in self.page_accounts()]
        self.select.max_values = min(self.count, len(self.select.options))
        self.previous.disabled = self.page == 0
        self.next.disabled = (self.page + 1) * PAGE_SIZE >= len(self.accounts)
        self.save.disabled = not self.picks or len(self.picks) > self.count

    async def choose(self, interaction):
        self.picks.difference_update(account["tag"] for account in self.page_accounts())
        self.picks.update(self.select.values)
        self.refresh()
        await interaction.response.edit_message(view=self)

    @discord.ui.button(style=discord.ButtonStyle.secondary, row=1)
    async def previous(self, interaction, button):
        self.page -= 1
        self.refresh()
        await interaction.response.edit_message(view=self)

    @discord.ui.button(style=discord.ButtonStyle.secondary, row=1)
    async def next(self, interaction, button):
        self.page += 1
        self.refresh()
        await interaction.response.edit_message(view=self)

    @discord.ui.button(label="Save Changes", style=discord.ButtonStyle.success, row=1)
    async def save(self, interaction, button):
        await interaction.response.defer()
        if await self.cog.change_bonus_picks(self.code, self.season, self.before, set(self.picks)):
            self.stop()
            await interaction.delete_original_response()
        else:
            await interaction.edit_original_response(content=DEFAULT_FAILURE_MESSAGE, view=None)


class BonusConfirmView(BaseTimeoutView):
    def __init__(self, cog, code, season, picks, post, *, pending=False, note=""):
        super().__init__(timeout=300)
        self.cog, self.code, self.season, self.picks = cog, code, season, picks
        self.post, self.note = post, note
        self.confirm.emoji = _emoji(cog.cwl_cc_emojis.current, "GreenTick")
        self.note_limit = 2000 - len(confirm_text(code, season, post)) - 7
        self.add_note.disabled = pending or self.note_limit < 1

    @property
    def post_content(self):
        if not self.note:
            return self.post
        body, _, role = self.post.rpartition("\n\n")
        return f"{body}\n\n{self.note}\n\n{role}"

    @property
    def content(self):
        return confirm_text(self.code, self.season, self.post_content)

    async def interaction_check(self, interaction):
        return await _may_use(interaction, self.code)

    @discord.ui.button(label="Confirm", style=discord.ButtonStyle.success)
    async def confirm(self, interaction, button):
        await interaction.response.defer()
        if await self.cog.post_cwl_bonuses(self.code, self.season, self.picks, self.post_content):
            self.stop()
            await interaction.delete_original_response()
        else:
            await interaction.edit_original_response(content=DEFAULT_FAILURE_MESSAGE, view=None)

    @discord.ui.button(label="Add a Note", style=discord.ButtonStyle.secondary, emoji="📝")
    async def add_note(self, interaction, button):
        await interaction.response.send_modal(BonusNoteModal(self))


class BonusNoteModal(BaseErrorModal):
    def __init__(self, preview):
        super().__init__(title="Add a Note", timeout=300)
        self.preview = preview
        self.note = discord.ui.TextInput(label="Note", default=preview.note, required=False,
                                         max_length=preview.note_limit)
        self.add_item(self.note)

    async def on_submit(self, interaction):
        old = self.preview
        if not await _may_use(interaction, old.code):
            return
        note = self.note.value.strip()
        view = BonusConfirmView(old.cog, old.code, old.season, old.picks, old.post, note=note)
        if len(view.content) > 2000:
            return await fail(interaction)
        await interaction.response.edit_message(content=view.content, view=view,
                                                allowed_mentions=discord.AllowedMentions.none())
        old.stop()
