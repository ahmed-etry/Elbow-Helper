# Rosters, CWL, and transfers

## Rosters

1. `/roster create` sets the name, clan, signup role, and account limit.
2. `/roster edit` changes the name, clan, signup role, Town Hall minimum, or
   account limit.
3. `/roster timing` sets one opening and closing window. `/roster schedule`
   creates a monthly schedule.
4. Run `/roster post` in the channel where the roster should appear.
5. `/roster list` shows every roster's status, limits, and timing.
6. `/roster export` creates a spreadsheet with the selected roster's current
   signups.

Members join the roster with linked Clash accounts.
[Lead Plus](../../reference/commands-and-permissions.md#access-groups) can
manage individual signups through the roster controls. A Town Hall minimum
applies to new signups and does not remove accounts already on the roster.

`/roster clone` copies a roster's settings without its signups. `/roster delete`
permanently removes the roster and its signup history after confirmation.

## Timing

`/roster timing` sets a one-time window. Enter full opening and closing dates
and times, then choose the timezone used for both.

`/roster schedule` repeats every month. Choose day `1`–`28`, `last` for the
final day, `last-1` for the day before, or `last-2` for two days before.

Monthly schedules keep the same UTC time. If local clocks later change for
daylight saving, the roster's local opening and closing times can shift.

## CWL

- `/roster announcement` previews and posts the clan-family roster and transfer
  deadlines.
- `/cwl roster` builds a workbook to help assign CWL signups to clans.
- `/cwl bonus` builds a workbook to help assign CWL bonus medals.

Before and during CWL, the bot also:

- posts a board where CWL helpers pick the clans they'll help;
- opens each clan's discussion room four days before CWL, pings helpers at
  opening or when added later, and posts lineup changes and missed attacks there;
- posts a brief and a war board in each clan's CWL channel. The board shows the
  current war, the next one, and the clan's place in its group. **CWL Stats**
  shows each round and every player's stars, and **Scout** shows the next
  opponent;
- drafts each clan's bonuses after its last war, for helpers to check and post.

## Transfers

Members use `/transfer request` to ask a family clan to let them in. The bot posts
in that clan's chat, pings that clan's elders or CWL helpers, and takes each
account off once it's in or after 12 hours.
`/transfer cancel` takes a request back. `/transfer reminder` notifies members who
still need to move to their assigned CWL clan.
