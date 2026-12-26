# Discord application setup

## Gateway intents

Enable:

- Server Members Intent
- Message Content Intent

## Invite and permissions

Invite the bot with the `bot` and `applications.commands` scopes. Its role
must sit above the members and roles it manages.

Across its features, the bot needs permission to:

- view channels and message history;
- send, edit, manage, and embed messages;
- attach files and add reactions;
- manage roles and nicknames;
- create and manage channels or threads;
- manage the server, to see which invite each member used;
- view the audit log, for departure reports;
- kick members, for removing overdue applicants;
- time out members, create polls and manage events, when someone asks the agent to.

Make sure channel permissions do not block the bot in any channel it uses.
