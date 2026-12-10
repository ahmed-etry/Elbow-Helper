"""Thread feature runtime state and persistence."""

from __future__ import annotations

import asyncio
import json
import logging
import sqlite3
from datetime import datetime
from datetime import timezone as dt_timezone

from elbow_helper.configuration.clans import CLAN_CODES_BY_NAME, CLAN_NAMES
from elbow_helper.infrastructure.persistence.documents import read_document as read_json, document_exists
from elbow_helper.infrastructure.persistence.documents import write_document as write_json_atomic

from ..config import CLAN_NAME_TO_CODE
from ..views import CC_STATUS_OPTIONS


LOGGER = logging.getLogger(__name__)


class CwlThreadStateMixin:
    @staticmethod
    def _utc_now() -> datetime:
        return datetime.now(dt_timezone.utc)


    def _utc_now_iso(self) -> str:
        return self._utc_now().isoformat()


    def init_thread_feature(self, *, load=True) -> None:
        self._thread_data_save_lock = asyncio.Lock()
        self.data = {"threads": {}, "settings": {}}
        if load:
            self.load_data()


    def load_data(self) -> None:
        """Load CWL thread data from file."""
        try:
            if document_exists(self.data_file):
                self.data = read_json(self.data_file)
            else:
                self.data = {
                    "threads": {},
                    "settings": {},
                }
                self.save_data()
            if not isinstance(self.data, dict):
                self.data = {}
            if not isinstance(self.data.get("threads"), dict):
                self.data["threads"] = {}
            if not isinstance(self.data.get("settings"), dict):
                self.data["settings"] = {}
            threads = self.data["threads"]
            invalid = {
                key for key, entry in threads.items()
                if not str(key).isdigit() or int(key) <= 0 or not isinstance(entry, dict)
                or entry.get("clan_name") not in CLAN_CODES_BY_NAME
            }
            migrated = self._migrate_cc_statuses(threads, invalid)
            for key in invalid:
                del threads[key]
            if migrated or invalid:
                self.save_data()
        except (OSError, json.JSONDecodeError, TypeError) as e:
            LOGGER.exception("Failed to load CWL thread data: %s", e)
            self.data = {"threads": {}, "settings": {}}


    def _migrate_cc_statuses(self, threads: dict, stale_thread_ids: set[str]) -> bool:
        if not isinstance(self.data.get("cc_statuses"), dict):
            self.data["cc_statuses"] = {}
        by_clan = self.data["cc_statuses"]
        changed = False
        entries = [(key, entry) for key, entry in threads.items() if isinstance(entry, dict)]
        entries.sort(key=lambda item: (
            item[0] not in stale_thread_ids, bool(item[1].get("season")), str(item[1].get("sticky_last_updated") or ""),
        ), reverse=True)
        for _, thread_data in entries:
            clan_code = CLAN_NAME_TO_CODE.get(thread_data.get("clan_name"))
            if clan_code is None:
                continue
            records = thread_data.pop("cc_statuses", None)
            if isinstance(records, dict):
                for war_tag, record in records.items():
                    if not isinstance(record, dict):
                        continue
                    status = str(record.get("status") or "").casefold()
                    if status in CC_STATUS_OPTIONS:
                        by_clan.setdefault(clan_code, {}).setdefault(war_tag, {**record, "status": status})
            changed = changed or records is not None
        return changed


    def save_data(self, data: dict | None = None) -> bool:
        """Save the CWL threads document."""
        try:
            write_json_atomic(self.data_file, self.data if data is None else data, indent=2, ensure_ascii=False)
        except (OSError, TypeError, sqlite3.Error) as e:
            LOGGER.exception("Failed to save CWL thread data: %s", e)
            return False
        return True


    def _monthly_thread_entry(self, clan_code: str, season: str) -> tuple[str, dict] | None:
        clan_name = CLAN_NAMES[clan_code]
        return next(((thread_id, entry) for thread_id, entry in self.data["threads"].items()
                     if entry.get("season") == season and entry.get("clan_name") == clan_name), None)

    async def _save_thread_entry(self, thread_id: str, entry: dict | None) -> bool:
        async with self._thread_data_save_lock:
            threads = dict(self.data["threads"])
            if entry is None:
                threads.pop(thread_id, None)
            else:
                threads[thread_id] = entry
            if not await asyncio.to_thread(self.save_data, {**self.data, "threads": threads}):
                return False
            self.data["threads"] = threads
            return True


    async def _save_cwl_cc_record(self, clan_code: str, war_tag: str, record: dict) -> bool:
        async with self._thread_data_save_lock:
            by_clan = self.data.get("cc_statuses", {})
            records = {**by_clan.get(clan_code, {}), war_tag: record}
            updated = {**by_clan, clan_code: records}
            if not await asyncio.to_thread(self.save_data, {**self.data, "cc_statuses": updated}):
                return False
            self.data["cc_statuses"] = updated
            return True
