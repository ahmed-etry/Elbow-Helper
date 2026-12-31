"""Permanent visible chat archive, separate from expiring working snapshots."""

import asyncio
from dataclasses import asdict
from datetime import datetime, timedelta, timezone
import json
import logging
from pathlib import Path
import sqlite3

from elbow_helper.infrastructure.persistence import sqlite_transaction
from elbow_helper.agent.persistence.schema import agent_connection, initialize_agent
from .feedback import RequestRecordMixin, store_diagnostics

LOGGER = logging.getLogger(__name__)
DEBUG_RETENTION_DAYS = 30


def _feedback_hint_schema(connection):
    # Leave the singleton absent until use so upgrades can merge old agent stores.
    connection.execute("""CREATE TABLE feedback_hint_counter (
        id INTEGER PRIMARY KEY CHECK (id = 1), answers INTEGER NOT NULL
    )""")


def _debug_schema(connection: sqlite3.Connection) -> None:
    connection.execute("""CREATE TABLE operator_debug_records (
        record_id INTEGER PRIMARY KEY, request_message_id INTEGER,
        guild_id INTEGER NOT NULL, channel_id INTEGER NOT NULL,
        root_message_id INTEGER, member_id INTEGER NOT NULL,
        created_at TEXT NOT NULL, record_json TEXT NOT NULL
    )""")
    connection.execute("CREATE INDEX operator_debug_expiry ON operator_debug_records(created_at)")
    connection.execute("CREATE INDEX operator_debug_request ON operator_debug_records(request_message_id)")


def _schema(connection: sqlite3.Connection) -> None:
    connection.execute("""CREATE TABLE requests (
        message_id INTEGER PRIMARY KEY, guild_id INTEGER NOT NULL,
        channel_id INTEGER NOT NULL, root_message_id INTEGER NOT NULL,
        member_id INTEGER NOT NULL, created_at TEXT NOT NULL,
        content TEXT NOT NULL, replied_to_message_id INTEGER
    )""")
    connection.execute("""CREATE TABLE replies (
        message_id INTEGER PRIMARY KEY, request_message_id INTEGER NOT NULL
        REFERENCES requests(message_id), content TEXT NOT NULL,
        created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
    )""")
    connection.execute("CREATE INDEX transcript_conversation ON requests(guild_id, channel_id, root_message_id, message_id)")
    connection.execute("CREATE INDEX transcript_replies ON replies(request_message_id, message_id)")


class TranscriptArchive(RequestRecordMixin):
    def __init__(self, path: Path):
        self.path = path
        self._write_tasks: set[asyncio.Task] = set()
        self._write_lock = asyncio.Lock()
        with self.connect() as connection:
            initialize_agent(connection)

    def enqueue_debug(self, context, record) -> None:
        """Schedule best-effort diagnostics without waiting on SQLite or serialization."""
        self.enqueue_write(
            self.record_debug, record=record,
            request_message_id=getattr(context.source_message, "id", None),
            guild_id=context.guild.id, channel_id=context.source_message.channel.id,
            root_message_id=context.conversation_root_id, member_id=context.member.id,
        )

    async def write_member_usage(self, context, record) -> None:
        """Commit spend before the member's next request can check the allowance."""
        private = context.private_pass
        async with self._write_lock:
            await archive_write(
                self.record_debug, record=record,
                request_message_id=None if private else getattr(context.source_message, "id", None),
                guild_id=context.guild.id, channel_id=context.source_message.channel.id,
                root_message_id=None if private else context.conversation_root_id,
                member_id=context.member.id, usage_only=private,
            )

    def enqueue_debug_prune(self) -> None:
        self.enqueue_write(self.prune_debug)

    def enqueue_write(self, operation, **values) -> None:
        """Preserve request/reply order without putting archive I/O on delivery's path."""
        async def write():
            try:
                async with self._write_lock:
                    await archive_write(operation, **values)
            except Exception:
                LOGGER.exception("Agent transcript archive write failed")

        task = asyncio.create_task(write())
        self._write_tasks.add(task)
        task.add_done_callback(self._write_tasks.discard)

    async def drain(self) -> None:
        """Settle queued writes for operator exports and orderly shutdown."""
        while self._write_tasks:
            await asyncio.gather(*self._write_tasks)

    def record_debug(self, *, record, request_message_id, guild_id, channel_id,
                     root_message_id, member_id, usage_only=False) -> None:
        now = datetime.now(timezone.utc)
        values = ({"usage": record.usage, "usage_started_at": record.usage_started_at}
                  if usage_only else asdict(record))
        encoded = json.dumps(values, ensure_ascii=False, default=str)
        with self.connect() as connection, sqlite_transaction(connection, immediate=True):
            connection.execute("""INSERT INTO operator_debug_records (
                request_message_id, guild_id, channel_id, root_message_id,
                member_id, created_at, record_json) VALUES (?, ?, ?, ?, ?, ?, ?)""",
                (request_message_id, guild_id, channel_id, root_message_id,
                 member_id, now.isoformat(), encoded))
            if request_message_id is not None:
                store_diagnostics(connection, request_message_id, json.loads(encoded))
            self._prune_debug(connection, now)

    def request_metadata(self, guild_id, message_ids):
        """Discord reply links and limit refusals for already selected messages."""
        placeholders = ",".join("?" for _ in message_ids)
        with self.connect() as connection:
            rows = connection.execute(f"""SELECT q.message_id, q.replied_to_message_id,
                    json_extract(d.summary_json, '$.status')='member_limit'
                FROM requests q
                LEFT JOIN request_diagnostics d ON d.request_message_id=q.message_id
                WHERE q.guild_id=? AND q.message_id IN ({placeholders})
                """, (guild_id, *message_ids)).fetchall()
        return ({message: parent for message, parent, _ in rows if parent is not None},
                {message for message, _, refused in rows if refused})

    def member_usage(self, guild_id, member_id, since, until):
        return self._usage(guild_id, since, until, member_id=member_id)

    def guild_usage(self, guild_id, since, until):
        """Every member's non-exempt usage in the guild, for the shared daily allowance."""
        return self._usage(guild_id, since, until)

    def _usage(self, guild_id, since, until, *, member_id=None):
        member_filter = "" if member_id is None else "AND d.member_id = ?"
        member_params = () if member_id is None else (member_id,)
        with self.connect() as connection:
            rows = connection.execute(f"""WITH usage AS (
                SELECT COALESCE(json_extract(d.record_json, '$.usage_started_at'),
                                q.created_at, d.created_at) AS ran_at,
                       json_extract(d.record_json, '$.usage') AS tokens
                FROM operator_debug_records d
                LEFT JOIN requests q ON q.message_id = d.request_message_id
                WHERE d.guild_id = ? {member_filter} AND d.created_at > ?
                  AND COALESCE(json_extract(d.record_json, '$.usage_exempt'), 0) = 0
            )
            SELECT ran_at, tokens FROM usage
            WHERE tokens IS NOT NULL AND ran_at > ? AND ran_at <= ? ORDER BY ran_at
            """, (guild_id, *member_params, since.isoformat(), since.isoformat(), until.isoformat())).fetchall()
        return [(at, json.loads(usage)) for at, usage in rows]

    @staticmethod
    def _prune_debug(connection, now):
        cutoff = (now - timedelta(days=DEBUG_RETENTION_DAYS)).isoformat()
        connection.execute("DELETE FROM operator_debug_records WHERE created_at < ?", (cutoff,))

    def prune_debug(self) -> None:
        with self.connect() as connection, sqlite_transaction(connection, immediate=True):
            self._prune_debug(connection, datetime.now(timezone.utc))

    def connect(self):
        return agent_connection(self.path, synchronous="FULL", busy_timeout_ms=5000)

    def next_feedback_answer(self):
        """Atomically advance the shared cadence across concurrent replies and restarts."""
        with self.connect() as connection, sqlite_transaction(connection, immediate=True):
            connection.execute("""INSERT INTO feedback_hint_counter (id, answers) VALUES (1, 1)
                ON CONFLICT(id) DO UPDATE SET answers=answers+1""")
            return connection.execute("SELECT answers FROM feedback_hint_counter WHERE id=1").fetchone()[0]

    def record_request(self, *, message_id: int, guild_id: int, channel_id: int,
                       root_message_id: int, member_id: int, created_at: str,
                       content: str, replied_to_message_id: int | None,
                       attachment_names: tuple[str, ...] = ()) -> None:
        values = (message_id, guild_id, channel_id, root_message_id, member_id,
                  created_at, content, replied_to_message_id,
                  json.dumps(list(attachment_names), ensure_ascii=False))
        with self.connect() as connection, sqlite_transaction(connection, immediate=True):
            row = connection.execute("SELECT * FROM requests WHERE message_id=?", (message_id,)).fetchone()
            if row is not None:
                if tuple(row) != values:
                    raise ValueError("Archived request identity conflicts with existing content")
                return
            connection.execute("INSERT INTO requests VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)", values)

    def record_reply(self, *, message_id: int, request_message_id: int, content: str,
                     attachment_names: tuple[str, ...] = (), is_answer: bool = True) -> None:
        values = (request_message_id, content, json.dumps(list(attachment_names), ensure_ascii=False), int(is_answer))
        with self.connect() as connection, sqlite_transaction(connection, immediate=True):
            row = connection.execute("SELECT request_message_id, content, attachment_names_json, is_answer FROM replies WHERE message_id=?", (message_id,)).fetchone()
            if row is not None:
                if tuple(row) != values:
                    raise ValueError("Archived reply identity conflicts with existing content")
                return
            connection.execute("INSERT INTO replies(message_id, request_message_id, content, attachment_names_json, is_answer) VALUES (?, ?, ?, ?, ?)",
                               (message_id, *values))

    def replace_reply(
        self, *, message_id: int, request_message_id: int,
        previous_content: str, content: str, attachment_names: tuple[str, ...] | None = None,
    ) -> None:
        """Archive an edited notice only when its original identity still matches."""
        with self.connect() as connection, sqlite_transaction(connection, immediate=True):
            row = connection.execute(
                "SELECT request_message_id, content FROM replies WHERE message_id=?", (message_id,),
            ).fetchone()
            if row is None:
                connection.execute(
                    "INSERT INTO replies(message_id, request_message_id, content, is_answer) VALUES (?, ?, ?, 1)",
                    (message_id, request_message_id, content),
                )
            elif tuple(row) == (request_message_id, content):
                pass
            elif tuple(row) == (request_message_id, previous_content):
                connection.execute("UPDATE replies SET content=? WHERE message_id=?", (content, message_id))
            else:
                raise ValueError("Archived reply identity conflicts with the edited notice")
            if attachment_names is not None:
                connection.execute("UPDATE replies SET attachment_names_json=? WHERE message_id=?",
                                   (json.dumps(list(attachment_names), ensure_ascii=False), message_id))

    def read_page(self, *, guild_id: int, channel_id: int, root_message_id: int,
                  after_message_id: int = 0, limit: int = 50) -> tuple[dict, ...]:
        """Operator-side structured export; never an unrestricted agent tool."""
        if type(limit) is not int or not 1 <= limit <= 100:
            raise ValueError("Transcript page limit must be between 1 and 100")
        with self.connect() as connection, sqlite_transaction(connection):
            requests = connection.execute("""SELECT * FROM requests
                WHERE guild_id=? AND channel_id=? AND root_message_id=? AND message_id>?
                ORDER BY message_id LIMIT ?""", (guild_id, channel_id, root_message_id, after_message_id, limit)).fetchall()
            result = []
            for request in requests:
                item = dict(request)
                item["replies"] = [dict(row) for row in connection.execute(
                    "SELECT message_id, content, created_at FROM replies WHERE request_message_id=? ORDER BY message_id",
                    (request["message_id"],))]
                result.append(item)
        return tuple(result)


ALLOWANCE_REFUSED = {"agent_request_status": "refused_daily_allowance"}


async def request_metadata(context, message_ids):
    archive = getattr(context, "transcript_archive", None)
    if archive is None:
        return {}, set()
    identifiers = tuple(dict.fromkeys(identifier for identifier in message_ids if identifier is not None))
    if not identifiers:
        return {}, set()
    try:
        return await asyncio.to_thread(archive.request_metadata, context.guild.id, identifiers)
    except (OSError, sqlite3.Error):
        LOGGER.exception("Agent request metadata could not be read")
        return {}, set()


async def allowance_refusals(context, message_ids):
    _, refused = await request_metadata(context, message_ids)
    return refused


async def archive_write(operation, **values):
    """Do not abandon a started SQLite write during handler cancellation."""
    task = asyncio.create_task(asyncio.to_thread(operation, **values))
    try:
        return await asyncio.shield(task)
    except asyncio.CancelledError:
        await task
        raise
