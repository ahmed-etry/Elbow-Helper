# Elbow Helper

Elbow Helper is a Discord bot built for Brown Elbow, a
[Clash of Clans](https://supercell.com/en/games/clashofclans/) community. It
takes on much of the daily work of running the clans, from recruitment and clan
wars to activity tracking, events and rewards. Its AI assistant works across all
of it. Ask in plain words, and it can find answers, build reports, use the bot's
features and manage the Discord server.

It started with one small task. Recruitment was one of my main responsibilities
in the server, and there weren't enough of us to keep up with all the
repetitive work. Even moving an applicant to the next stage meant renaming
their Discord channel by hand.

I looked into whether that could be automated. It could, so I kept turning
ideas into working features, testing and refining them through daily use.

## What it brings together

- recruitment tickets, applicant conversations, account linking, trials, and
  membership;
- member achievements, coins, raffle tickets, events, and rewards;
- rosters with their own schedules, posts, roles, and exports;
- Clan War League (CWL) planning, clan transfers, briefs, war boards, rankings,
  and bonus medal sheets;
- regular war boards, summaries, attack planning, role updates, and follow-up
  messages;
- clan and account activity history, health reports, and workbooks;
- hibernation and returns, promotion examinations, leadership and internship
  applications, support tickets, role connections;
- an AI assistant that answers questions, builds spreadsheets and charts, uses the
  bot's features, manages the server, sets reminders, and handles tasks on a
  schedule.

## Code layout

`elbow_helper/app.py` starts the bot. Inside `elbow_helper/`, `features/` holds
each Discord feature and `agent/` holds the agent. `data/` saves and reads the
family database, `domain/` has rules several features share, `configuration/`
lists the server's clans, roles and channels, `core/` starts things up, and
`infrastructure/` talks to Discord and the Clash API.

The `data/` folder at the top of the repository holds the bot's saved data and
is kept out of Git.

## Documentation

- [Using the bot](docs/users/getting-started.md)
- [Commands and access](docs/reference/commands-and-permissions.md)
- [Running the bot](docs/operators/deployment.md)
- [Architecture](docs/developers/architecture.md)
- [All documentation](docs/README.md)

Discord `/help` is the source for current command options, examples, and
restrictions.

## Running the bot

Elbow Helper runs on Python 3.12.

```bash
uv sync --locked
```

Copy `.env.example` to `.env`, fill the deployment credentials, and review the
[community configuration](docs/operators/configuration.md). Then start the bot:

```bash
uv run python -m elbow_helper
```

For host setup and updates, see [Deployment](docs/operators/deployment.md).

## Attribution

Some features include code adapted from
[ClashPerk](https://github.com/clashperk/clashperk), and others are inspired by
it. See [third-party notices](THIRD_PARTY_NOTICES.md) for licenses.

Built with [Claude Code](https://claude.com/product/claude-code) and
[Codex](https://openai.com/codex/).

This material is unofficial and is not endorsed by Supercell. See
[Supercell's Fan Content Policy](https://supercell.com/en/fan-content-policy/).

## License

Elbow Helper is licensed under the [MIT License](LICENSE).
