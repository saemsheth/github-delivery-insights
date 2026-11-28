"""Recent reports, kept so that asking the same thing again need not read GitHub.

With `DATABASE_URL` set they are kept in Postgres, and survive a restart. Without it only the
latest one is held in memory. A report is found by what was asked for: the repository and the
dates. No AI answer, token or key is ever kept.
"""

import asyncio
import json
import logging
import time
from datetime import datetime

import psycopg
from pydantic import ValidationError

from app.services.snapshot import DeliveryReport

logger = logging.getLogger(__name__)

# After this long a report is no longer reused.
KEEP_SECONDS = 3600
# The oldest rows make room for new ones, so the table stays small.
MAX_ROWS = 100
# A database that does not answer must not hold up a request for long.
CONNECT_SECONDS = 3

# "owner/repo", then `from` and `to` in UTC as asked: None where the caller gave none, so that
# "the last 7 days" asked twice is the same request.
Key = tuple[str, datetime | None, datetime | None]

# `json`, not `jsonb`: the order of keys is kept, and some lists of counts rely on it.
_CREATE = """
CREATE TABLE IF NOT EXISTS report_cache (
    cache_key text PRIMARY KEY,
    report json NOT NULL,
    saved_at timestamptz NOT NULL DEFAULT now()
)
"""
_READ = """
SELECT report::text FROM report_cache
WHERE cache_key = %s AND saved_at > now() - make_interval(secs => %s)
"""
_WRITE = """
INSERT INTO report_cache (cache_key, report) VALUES (%s, %s)
ON CONFLICT (cache_key) DO UPDATE SET report = excluded.report, saved_at = now()
"""
_DELETE_OLD = "DELETE FROM report_cache WHERE saved_at <= now() - make_interval(secs => %s)"
_DELETE_EXTRA = """
DELETE FROM report_cache WHERE cache_key NOT IN
(SELECT cache_key FROM report_cache ORDER BY saved_at DESC LIMIT %s)
"""


# Holds one report in memory: the latest one made.
class MemoryStore:
    def __init__(self) -> None:
        self._held: tuple[Key, float, DeliveryReport] | None = None

    # Keep this report in place of whatever was held.
    async def save(self, key: Key, report: DeliveryReport) -> None:
        self._held = (key, time.monotonic(), report)

    # The held report, if it answers this request and its time is not up; otherwise None.
    async def get(self, key: Key) -> DeliveryReport | None:
        if self._held is None:
            return None
        held_key, saved_at, report = self._held
        if held_key != key or time.monotonic() - saved_at >= KEEP_SECONDS:
            return None
        return report


# Keeps reports in Postgres. If the database fails, requests still work: the latest report is
# also held in memory, and the failure is logged.
class PostgresStore:
    # shortcut: a new connection for each read and write, which suits one user. Use a pool when
    # many requests arrive at once.
    def __init__(self, url: str, window_days: int) -> None:
        self._url = url
        # Part of every row's key: a report read over another window is a different report.
        self._window_days = window_days
        self._ready = False
        self._memory = MemoryStore()

    # Save to memory first, so a database failure loses nothing for this run.
    async def save(self, key: Key, report: DeliveryReport) -> None:
        await self._memory.save(key, report)
        try:
            await asyncio.to_thread(self._write, self._text(key), report.model_dump_json())
        except psycopg.Error as error:
            self._failed("save", error)

    # The saved report if it is recent enough; from memory if the database cannot be read.
    async def get(self, key: Key) -> DeliveryReport | None:
        try:
            saved = await asyncio.to_thread(self._read, self._text(key))
        except psycopg.Error as error:
            self._failed("read", error)
            return await self._memory.get(key)
        if saved is None:
            # Saving may have failed while reading works, so memory can still have it.
            return await self._memory.get(key)
        try:
            return DeliveryReport.model_validate_json(saved)
        except ValidationError:
            # Saved by a version with another shape of report: read GitHub again.
            logger.warning("saved report no longer fits and is ignored")
            return None

    # The row's key as text.
    def _text(self, key: Key) -> str:
        name, start, end = key
        dates = [value.isoformat() if value else None for value in (start, end)]
        return json.dumps([name, *dates, self._window_days])

    # Open a connection, creating the table the first time.
    def _connect(self) -> psycopg.Connection:
        if not self._ready:
            with psycopg.connect(self._url, connect_timeout=CONNECT_SECONDS) as connection:
                connection.execute(_CREATE)
            self._ready = True
        return psycopg.connect(self._url, connect_timeout=CONNECT_SECONDS)

    # One row's report as text, or None. Values are always passed separately from the SQL.
    def _read(self, key: str) -> str | None:
        with self._connect() as connection:
            row = connection.execute(_READ, (key, KEEP_SECONDS)).fetchone()
        return str(row[0]) if row else None

    # Write one report and clear out old and surplus rows, all or nothing.
    def _write(self, key: str, report: str) -> None:
        with self._connect() as connection:
            connection.execute(_WRITE, (key, report))
            connection.execute(_DELETE_OLD, (KEEP_SECONDS,))
            connection.execute(_DELETE_EXTRA, (MAX_ROWS,))

    # Only the kind of error is logged: its text could repeat the address or password.
    def _failed(self, action: str, error: psycopg.Error) -> None:
        self._ready = False  # the table may be gone, so check again next time
        logger.warning(
            "report database unavailable, using memory",
            extra={"action": action, "error": type(error).__name__},
        )


ReportStore = MemoryStore | PostgresStore


# Postgres when an address is configured, otherwise memory.
def make_store(database_url: str | None, window_days: int) -> ReportStore:
    return PostgresStore(database_url, window_days) if database_url else MemoryStore()
