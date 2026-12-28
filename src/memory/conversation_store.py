import sqlite3
from datetime import datetime, timedelta
from pathlib import Path
from ..utils.db import configure_sqlite

class ConversationMemory:
    def __init__(self, db_path: str):
        Path(Path(db_path).parent).mkdir(parents=True, exist_ok=True)
        self.conn = sqlite3.connect(db_path, check_same_thread=False)
        configure_sqlite(self.conn)
        c = self.conn.cursor()
        c.execute("CREATE TABLE IF NOT EXISTS conversations(id INTEGER PRIMARY KEY, session_id TEXT, ts TEXT, user TEXT, assistant TEXT, context TEXT)")
        # Rolling per-session summary of turns that no longer fit the model's
        # context. last_row_id = newest conversations.id folded into it.
        c.execute("CREATE TABLE IF NOT EXISTS conversation_summaries(session_id TEXT PRIMARY KEY, summary TEXT, last_row_id INTEGER, updated TEXT, facts_last_row_id INTEGER DEFAULT 0)")
        # Facts the USER stated (name, people, numbers, decisions...), pinned
        # outside the summary. One row per (session, key); a correction with
        # the same key replaces the old value.
        try:  # a conversation_summaries table from an interim build lacks this column
            c.execute("ALTER TABLE conversation_summaries ADD COLUMN facts_last_row_id INTEGER DEFAULT 0")
        except sqlite3.OperationalError:
            pass  # already present
        c.execute("CREATE TABLE IF NOT EXISTS user_facts(session_id TEXT, fkey TEXT, value TEXT, updated TEXT, PRIMARY KEY(session_id, fkey))")
        self.conn.commit()

    def add_message(self, session_id: str, user: str, assistant: str, context: str):
        c = self.conn.cursor()
        c.execute("INSERT INTO conversations(session_id,ts,user,assistant,context) VALUES(?,?,?,?,?)",
                  (session_id, datetime.utcnow().isoformat(), user, assistant, context))
        self.conn.commit()

    def get_recent_context(self, session_id: str, n: int = 6) -> str:
        c = self.conn.cursor()
        c.execute("SELECT user, assistant FROM conversations WHERE session_id=? ORDER BY id DESC LIMIT ?", (session_id, n))
        pairs = reversed(c.fetchall())
        return "\n\n".join([f"User: {u}\nAssistant: {a}" for u, a in pairs])

    def get_last_context(self, session_id: str, within: int = 3) -> str:
        """The most recent non-empty `context` (fetched page / research text)
        saved with one of the last `within` turns of this session, or "" if
        none. Lets a follow-up about the same page be answered from what was
        already retrieved, even after a turn or two about something else, until
        a newer fetch replaces it."""
        c = self.conn.cursor()
        c.execute("SELECT context FROM conversations WHERE session_id=? ORDER BY id DESC LIMIT ?",
                  (session_id, max(1, int(within))))
        for (ctx,) in c.fetchall():
            if ctx and ctx.strip():
                return ctx
        return ""

    def get_turn_rows(self, session_id: str, n: int = 40) -> list:
        """The last n turns as (id, user, assistant) tuples, oldest first."""
        c = self.conn.cursor()
        c.execute("SELECT id, user, assistant FROM conversations WHERE session_id=? ORDER BY id DESC LIMIT ?",
                  (session_id, n))
        return list(reversed(c.fetchall()))

    def get_rows_between(self, session_id: str, after_id: int, before_id: int) -> list:
        """(id, user, assistant) for turns with after_id < id < before_id, oldest first."""
        c = self.conn.cursor()
        c.execute("SELECT id, user, assistant FROM conversations WHERE session_id=? AND id>? AND id<? ORDER BY id",
                  (session_id, int(after_id), int(before_id)))
        return c.fetchall()

    def get_summary(self, session_id: str) -> tuple:
        """(summary, last_row_id) for the session, or ("", 0) if none yet."""
        c = self.conn.cursor()
        c.execute("SELECT summary, last_row_id FROM conversation_summaries WHERE session_id=?", (session_id,))
        row = c.fetchone()
        return ((row[0] or ""), int(row[1] or 0)) if row else ("", 0)

    def get_facts(self, session_id: str) -> list:
        """[(key, value)] pinned user facts, oldest first."""
        c = self.conn.cursor()
        c.execute("SELECT fkey, value FROM user_facts WHERE session_id=? ORDER BY updated, rowid", (session_id,))
        return c.fetchall()

    def upsert_facts(self, session_id: str, pairs: list, cap: int = 15):
        """Insert or replace (key, value) facts in order (a later pair wins),
        then keep only the `cap` most recently updated."""
        c = self.conn.cursor()
        base = datetime.utcnow()
        for i, (k, v) in enumerate(pairs):
            ts = (base + timedelta(microseconds=i)).isoformat()
            c.execute("INSERT OR REPLACE INTO user_facts(session_id, fkey, value, updated) VALUES(?,?,?,?)",
                      (session_id, k, v, ts))
        c.execute("DELETE FROM user_facts WHERE session_id=? AND fkey NOT IN "
                  "(SELECT fkey FROM user_facts WHERE session_id=? ORDER BY updated DESC LIMIT ?)",
                  (session_id, session_id, int(cap)))
        self.conn.commit()

    def set_summary(self, session_id: str, summary: str, last_row_id: int):
        c = self.conn.cursor()
        c.execute("INSERT INTO conversation_summaries(session_id, summary, last_row_id, updated) VALUES(?,?,?,?) "
                  "ON CONFLICT(session_id) DO UPDATE SET summary=excluded.summary, "
                  "last_row_id=excluded.last_row_id, updated=excluded.updated",
                  (session_id, summary, int(last_row_id), datetime.utcnow().isoformat()))
        self.conn.commit()

    def get_facts_mark(self, session_id: str) -> int:
        """Newest conversations.id already scanned for pinned facts (0 if none)."""
        c = self.conn.cursor()
        c.execute("SELECT facts_last_row_id FROM conversation_summaries WHERE session_id=?", (session_id,))
        row = c.fetchone()
        return int(row[0] or 0) if row else 0

    def set_facts_mark(self, session_id: str, last_row_id: int):
        c = self.conn.cursor()
        c.execute("INSERT INTO conversation_summaries(session_id, summary, last_row_id, updated, facts_last_row_id) "
                  "VALUES(?,'',0,?,?) ON CONFLICT(session_id) DO UPDATE SET "
                  "facts_last_row_id=excluded.facts_last_row_id, updated=excluded.updated",
                  (session_id, datetime.utcnow().isoformat(), int(last_row_id)))
        self.conn.commit()

    def get_recent_turns(self, session_id: str, n: int = 6) -> list:
        """Same recent window as get_recent_context, but as chat-style turns:
        [{'role':'user','content':...},{'role':'assistant','content':...}, ...],
        oldest first. The reply model reads THIS (so prior turns -- including the
        assistant's own earlier answers, which hold whatever was looked up -- are
        seen as real dialogue it can refer back to), while the search-decision
        classifier reads get_recent_context. Both come from the same rows and the
        same n, so the decider and the conversation stay in sync. Empty fields are
        skipped so a malformed row cannot inject a blank turn."""
        c = self.conn.cursor()
        c.execute("SELECT user, assistant FROM conversations WHERE session_id=? ORDER BY id DESC LIMIT ?", (session_id, n))
        rows = list(reversed(c.fetchall()))
        turns = []
        for u, a in rows:
            if u:
                turns.append({"role": "user", "content": u})
            if a:
                turns.append({"role": "assistant", "content": a})
        return turns