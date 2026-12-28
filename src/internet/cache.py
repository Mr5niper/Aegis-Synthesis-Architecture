import sqlite3
from datetime import datetime, timedelta
from pathlib import Path
from ..utils.db import configure_sqlite


def is_error_text(text) -> bool:
    """True for empty text or a fetch status ('[Blocked', '[Error', 'Error:').
    Such results are never cached (or ingested into the KB)."""
    t = (text or "").lstrip()
    return (not t) or t.startswith("[Blocked") or t.startswith("[Error") or t.startswith("Error:")

class WebCache:
    def __init__(self, db_path: str, ttl_minutes: int = 720):
        Path(Path(db_path).parent).mkdir(parents=True, exist_ok=True)
        self.conn = sqlite3.connect(db_path, check_same_thread=False)
        configure_sqlite(self.conn)
        self.ttl = timedelta(minutes=ttl_minutes)
        c = self.conn.cursor()
        c.execute("CREATE TABLE IF NOT EXISTS web_cache(url TEXT PRIMARY KEY, fetched_at TEXT, text TEXT)")
        self.conn.commit()

    def get(self, url: str, ttl_minutes: int | None = None) -> str | None:
        """Cached text for url, or None if missing or older than the TTL.
        ttl_minutes overrides the default TTL for this lookup (research_web
        uses a shorter one so search-driven answers stay fresh)."""
        ttl = self.ttl if ttl_minutes is None else timedelta(minutes=ttl_minutes)
        c = self.conn.cursor()
        c.execute("SELECT fetched_at, text FROM web_cache WHERE url = ?", (url,))
        row = c.fetchone()
        if row and datetime.utcnow() - datetime.fromisoformat(row[0]) <= ttl:
            return None if is_error_text(row[1]) else row[1]
        return None

    def put(self, url: str, text: str):
        if is_error_text(text):
            return  # never cache a blocked/error result
        c = self.conn.cursor()
        c.execute(
            "INSERT OR REPLACE INTO web_cache(url, fetched_at, text) VALUES (?,?,?)",
            (url, datetime.utcnow().isoformat(), text)
        )
        self.conn.commit()