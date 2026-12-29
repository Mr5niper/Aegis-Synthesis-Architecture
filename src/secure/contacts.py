import sqlite3
from pathlib import Path
from typing import List, Tuple, Optional

class ContactManager:
    def __init__(self, db_path: str):
        Path(Path(db_path).parent).mkdir(parents=True, exist_ok=True)
        self.conn = sqlite3.connect(db_path, check_same_thread=False)
        c = self.conn.cursor()
        c.execute("CREATE TABLE IF NOT EXISTS contacts(alias TEXT PRIMARY KEY, peer_id TEXT UNIQUE, verify_key_b64 TEXT, status TEXT DEFAULT 'pending')")
        self.conn.commit()

    def add_pending(self, alias: str, peer_id: str, vk_b64: str):
        """Add a contact as pending, or update an existing one (by peer_id).
        Updating keeps a trusted contact trusted unless its verify key changes;
        a changed key always goes back to pending so it must be re-confirmed.
        Raises ValueError if the alias already names a different peer."""
        c = self.conn.cursor()
        c.execute("SELECT peer_id FROM contacts WHERE alias=?", (alias,))
        row = c.fetchone()
        if row and row[0] != peer_id:
            raise ValueError(f"alias '{alias}' is already used by {row[0]}")
        c.execute("SELECT verify_key_b64 FROM contacts WHERE peer_id=?", (peer_id,))
        row = c.fetchone()
        if row is None:
            c.execute("INSERT INTO contacts (alias, peer_id, verify_key_b64, status) VALUES (?, ?, ?, 'pending')",
                      (alias, peer_id, vk_b64))
        elif row[0] != vk_b64:
            c.execute("UPDATE contacts SET alias=?, verify_key_b64=?, status='pending' WHERE peer_id=?",
                      (alias, vk_b64, peer_id))
        else:
            c.execute("UPDATE contacts SET alias=? WHERE peer_id=?", (alias, peer_id))
        self.conn.commit()

    def trust_contact(self, peer_id: str):
        c = self.conn.cursor()
        c.execute("UPDATE contacts SET status='trusted' WHERE peer_id=?", (peer_id,)); self.conn.commit()

    def get_trusted_peers(self) -> List[Tuple[str, str, str]]:
        c = self.conn.cursor()
        c.execute("SELECT alias, peer_id, verify_key_b64 FROM contacts WHERE status='trusted'")
        return c.fetchall()

    def get_verify_key(self, peer_id: str) -> Optional[str]:
        c = self.conn.cursor()
        c.execute("SELECT verify_key_b64 FROM contacts WHERE status='trusted' AND peer_id=?", (peer_id,))
        return (row[0] if (row := c.fetchone()) else None)

    def list_contacts(self) -> List[Tuple[str, str, str, str]]:
        """All contacts, trusted and pending: (alias, peer_id, verify_key_b64, status)."""
        c = self.conn.cursor()
        c.execute("SELECT alias, peer_id, verify_key_b64, status FROM contacts ORDER BY status DESC, alias")
        return c.fetchall()

    def get_contact(self, peer_id: str) -> Optional[Tuple[str, str, str, str]]:
        """(alias, peer_id, verify_key_b64, status) for peer_id, or None."""
        c = self.conn.cursor()
        c.execute("SELECT alias, peer_id, verify_key_b64, status FROM contacts WHERE peer_id=?", (peer_id,))
        return c.fetchone()