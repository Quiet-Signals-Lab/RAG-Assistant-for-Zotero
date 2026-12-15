"""Answers the model gave for Connections' clerk jobs, kept in the profile so a rebuild
reuses them. Derived data: a damaged or locked file never breaks a step or a search."""
import json
import logging
import os
import sqlite3
from datetime import datetime, timezone
from typing import Any, Optional

from backend.clerk import cache_key

logger = logging.getLogger(__name__)


class AnswerCache:
    """One short-lived connection per call (as GraphStore does), so the builder's thread
    and request threads never share one."""

    def __init__(self, path: str):
        self.path = path
        try:
            self._create()
        except sqlite3.OperationalError as e:  # locked or unopenable: say so, keep the file
            logger.warning("Kept answers unavailable (%s): %s", path, e)
        except sqlite3.DatabaseError as e:  # not a database: move it aside and start empty
            logger.warning("Kept answers file damaged (%s), moving it aside: %s", path, e)
            try:
                os.replace(path, path + ".bad")
                self._create()
            except (OSError, sqlite3.Error) as e2:
                logger.warning("Could not restart kept answers: %s", e2)

    def _create(self) -> None:
        conn = sqlite3.connect(self.path)
        try:
            conn.execute("PRAGMA journal_mode=WAL")
            conn.execute("CREATE TABLE IF NOT EXISTS answers (key TEXT PRIMARY KEY, value TEXT NOT NULL, at TEXT NOT NULL)")
            conn.commit()
        finally:
            conn.close()

    def get(self, job_name: str, model: str, data: dict) -> Optional[Any]:
        try:
            conn = sqlite3.connect(self.path)
            try:
                row = conn.execute("SELECT value FROM answers WHERE key = ?", (cache_key(job_name, model, data),)).fetchone()
            finally:
                conn.close()
            return json.loads(row[0]) if row else None
        except (sqlite3.Error, ValueError) as e:
            logger.warning("Could not read a kept answer: %s", e)
            return None

    def put(self, job_name: str, model: str, data: dict, value: Any) -> None:
        try:
            conn = sqlite3.connect(self.path)
            try:
                conn.execute(
                    "INSERT OR REPLACE INTO answers (key, value, at) VALUES (?, ?, ?)",
                    (cache_key(job_name, model, data), json.dumps(value), datetime.now(timezone.utc).isoformat()),
                )
                conn.commit()
            finally:
                conn.close()
        except (sqlite3.Error, TypeError, ValueError) as e:
            logger.warning("Could not keep an answer: %s", e)
