"""Long CWL text templates."""

from __future__ import annotations

SIGNUP_STATEMENT = """# CWL signups are open {audience}!
## Sign up above to receive {joining} and we'll make sure to find you a spot! <:giga:1207390487284027502>

If you're planning to play on multiple accounts, make sure to sign up each one.

You'll be assigned to a clan that best suits your base development and attacking ability. <:stonks:1209861452492709938>
*You may need to move to a different clan for CWL.*

**Note:** Once you've signed up, you'll gain access to {transfers} (cwl-transfers), where we'll announce your CWL placements once the rosters are ready.

## Interested in becoming a CWL helper?
We're always looking for members willing to lend a hand during CWL. As a helper, you'll be responsible for:

- Making sure everyone uses their attacks.
- Filling defensive Clan Castles.
- Offering attacking advice when needed.
- Managing daily rotations when necessary.
- Distributing bonus medals at the end of CWL.

Your efforts can also earn you reserved bonus medals. <:gigaPhone:1357320527248756817>

To apply, head over to {portal} and select **🏅 Helper CWL**.

## Extra Wars <:letsgoooooo:1209861534080311386>
Want to earn some extra **loot and ores** during CWL? We also run regular wars alongside CWL, which you can participate in whether you're playing CWL or not.

Head over to {extra_wars} for details and signups.

**CWL signups close {deadline}.**"""

FIRST_REMINDER = """# {audience} Signups close {deadline}! <:giga:1207390487284027502>

If you're planning to participate in CWL this month, make sure to sign up above.

Interested in helping out during CWL? Head over to {portal} and select **🏅 Helper CWL**. <:hogGiga:1217147177063809054>"""

SECOND_REMINDER_TEMPLATE = """# {audience} Last chance to sign up! <:careful:1328076913041739887>
## CWL signups close {deadline}.

If you're planning to participate this month, please make sure you've signed up all the accounts you intend to play with.

We'll start putting the rosters together once signups close, and **we can't guarantee a spot for late signups.** <:pray:1209861423963045928>"""

ROSTER_SINGLE_DEADLINE_SECTION = """## When do I need to move?
Move as early as you can so your CWL clan is ready.
# ❗ All CWL spins are scheduled for {deadline}
*This time is shown in your local timezone.*

If you have not transferred by then, you may miss your assigned clan's CWL spin. There will be no deadline extension. <:careful:1328076913041739887>
"""

ROSTER_DELAYED_DEADLINE_SECTION = """## When do I need to move?
Move as early as you can so your CWL clan is ready.
# ❗ The main CWL spin is scheduled for {deadline}
*This time is shown in your local timezone.*

For <@&1142803352971923546>, <@&1290635745903513632>, <@&1224076742562549870>, <@&1324005097352462336>, and <@&1356441270427324516>: if the clan is still waiting on transfers at the main deadline, its CWL spin will move to {delayed_deadline}.
There will be no further extension. <:painGiant:1357359283918082069>

Members in <@&1142795583959089243> and <@&1356447585954566339> who miss the main deadline will miss CWL. <:careful:1328076913041739887>
"""

ROSTER_TEMPLATE = """# <@&1209095400301133824> Rosters are posted! <:giga:1207390487284027502>
{intro_text}

# How to transfer faster and easier?
Use the command 
> /transfer request
And choose the short clan tag for your destination! 
**Do note**: After running `/transfer request`, you still need to send an in-game join request.  
That command only notifies elders to help speed up transfers.

Now where is your destination? <:maybe:1209121676093165578> 
Read on <:painMP:1389616272630878358> 👇 

## Where to find your transfer destination?

**a)** Use **Where Am I Playing?** under [**CWL Rosters and Transfers**]({hub_message_url}). It shows where you’re playing and whether any of your accounts still need to move.

Want to check every roster? Use **See All Rosters** there. The clan name and tag at the top of each roster link directly to that clan.

**b)** You can also check your roles under **Where I war** on your Discord profile. A role such as **CWL in BE4** means you’re playing in BE4.

{deadline_section}
## What happens next?
Your CWL role also gives you access to the #war-discussion and #clan-cwl channels for your assigned clan during CWL.

There will be additional reminders sent out for those who are yet to transfer. Please note that sometimes clans can be full due to uneven transfers, so don't be afraid to ping your clans CWL helpers if needed, namely one of these <:pray:1209861423963045928> 
<@&1251809893690638396>  <@&1251810411314020423>  <@&1356447591952552077>  <@&1290637470093934644>  <@&1278824489316122765>  <@&1251810035554582578>  <@&1356441275309494464>  

**Note:** You can join normal wars in **{war_clan_name}** alongside CWL!

Sign up and find all the details in <#1215398437504294932>.

### Let's get CWL rolling smoothly everyone <:letsgoooooo:1209861534080311386> <:hehe:1310735618367684751> <a:judoGigaLook:1310355325332754552>
"""

CWL_BRIEF_WAR_PLAN = """# Welcome to {month} CWL {cwl_role} <:giga:1207390487284027502>
This channel has what you need during CWL.

## War board
The **[war board]({board_url})** shows today's war, the next one, and where we stand against the other clans in our group.
- **Update CCs**: press it to update the Clan Castle status.
- **CWL Stats**: press it to see each round's result and every player's stars.
- **Scout**: press it for some info about the people against us next round.

## War plan <:maybe:1209121676093165578>
The war plan is similar to ordinary war plan during the month, but for CWL there are simplifications to it.
Read **Rules about attacking in CWL** right below.

To keep execution sharp this month, follow this roadmap:

1) Use your attack!
The lines between promoting, staying, and demoting can get pretty thin. Not using an attack (which takes around 5 minutes) lets down the full roster and will land you on the bench.

2) Don't 1 Star!
Every attack needs a plan to secure at least 2 stars. 1-star attacks are what lose wars. Let the other team make the mistakes.

3) Ask questions and seek advice!
If you have a question or want advice, use /plan in <#1313939778994962523> to share the base and your plan for it.

4) Use your potions!
CWL is the main competitive event for our clan. If you are signed up and are not maxed or nearly maxed offensively, you should be using potions.

5) Try your best, and have fun.
We want to win, but this is still a game. Don't get too stressed out. That said, CWL performance is one factor (among many) in placement, promotions, elder status, etc., so always do your best.

Not following these rules, when CWL Leadership gets notified, will get you swapped out (until you explain yourself) of CWL.
Just keep good teamwork and sportsmanship and there should be no issues <:giga:1207390487284027502>"""

CWL_BRIEF_DETAILS = """{rotations}## Need help?
CWL is very much a team effort, so we have a team which will help everything run smoothly <:pray:1209861423963045928>
- {lead_role} runs CWL for the whole family: planning ahead, morale and direction.
{helpers}
{assistance}
Not sure which clan your account is playing CWL in? Press **Where Am I Playing?** in {transfers}.

### Let's get CWL rolling smoothly everyone <:letsgoooooo:1209861534080311386> <:hehe:1310735618367684751> <a:judoGigaLook:1310355325332754552>"""

CWL_BRIEF_ROTATIONS = """## Rotations
Notice how there are more players on the **{roster}** than there are spots. That means there will be daily rotations, and our helpers decide them. Anyone who doesn't attack goes to the bench. Beyond that, helpers weigh each day's results against keeping our strongest lineup in. We aim to get everyone at least 8 stars, so you get the maximum CWL medals.

"""

CWL_BRIEF_HELPERS = """- {helper_line}. They're your bridge to the CWL team:
  - keep you on track with your attacks
  - fill our war Clan Castles
  - give attacking advice if you need it
  - hand out the bonuses when CWL ends
"""

CWL_BRIEF_ASSISTANCE = "Turn to our helpers or ask in {discussion} if you need assistance <:maybe:1209121676093165578> <:stonks:1209861452492709938>"
CWL_BRIEF_NO_HELPERS = "Ask in {discussion} if you need assistance <:maybe:1209121676093165578> <:stonks:1209861452492709938>"
