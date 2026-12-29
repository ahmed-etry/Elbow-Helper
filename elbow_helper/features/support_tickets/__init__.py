from elbow_helper.infrastructure.discord.views import TranscriptLinkPromptView

from .ai import SupportWelcomeService
from .applications.views import ApplicationNoticeButton, IntroView, OpenApplicationButton
from .cog import SupportActions
from .panels import PANELS, RecruitmentCloseView, panel_message
from .queries import SupportTicketQueries

__all__ = ["SupportTicketQueries", "setup"]


async def setup(bot):
    cog = SupportActions(bot, SupportWelcomeService(bot.text_generator))
    await bot.add_cog(cog)
    bot.add_view(cog.build_close_view())
    bot.add_view(cog.build_confirm_view())
    bot.add_view(RecruitmentCloseView(cog))
    for channel_id in PANELS:
        bot.add_view(panel_message(cog, channel_id)["view"])
    bot.add_view(IntroView(cog))
    bot.add_dynamic_items(OpenApplicationButton)
    bot.add_dynamic_items(ApplicationNoticeButton)
    bot.add_view(TranscriptLinkPromptView("support_transcript_link"))
