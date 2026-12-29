# src/learning/feedback_store.py
"""Ratings and corrections the user gives in the chat, used at answer time.

Each entry keeps the question, the answer that was rated, the user's
correction (if any) and an embedding of the question made with the same
sentence-transformers model the knowledge base already loaded (no second
model). Before answering, ReActAgent asks find_similar() for past corrections,
one good-rated example and bad-rated answers on similar questions, and puts
them in the system message (see prompt_block).

Thread-safe: Gradio calls it from worker threads and the agent from an
executor. One sqlite connection, every call under a lock.
"""
import json
import sqlite3
import threading
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable, Optional

import numpy as np

from ..utils.db import configure_sqlite

KINDS = ("good", "bad", "correction")

# Prompt sizes, in characters (about 4 characters per token). The whole block
# is also capped by the caller to a share of the context window, and it sits
# at the end of the system message, so the context fitter trims it first.
_Q_CHARS, _WRONG_CHARS, _FIX_CHARS, _GOOD_CHARS, _BAD_CHARS = 300, 500, 800, 600, 400


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _cap(text: str, n: int) -> str:
    text = " ".join((text or "").split())
    return text if len(text) <= n else text[: n - 3].rstrip() + "..."


class FeedbackStore:
    def __init__(self, db_path: str, embedder, legacy_jsonl: Optional[str] = None,
                 export_dir: Optional[str] = None):
        """embedder: the loaded SentenceTransformer (kb.model), or any object
        with encode(list[str], normalize_embeddings=True)."""
        Path(db_path).parent.mkdir(parents=True, exist_ok=True)
        self.db_path = db_path
        self.export_dir = export_dir  # default: <data>/training beside the db folder
        self.embedder = embedder
        self._lock = threading.Lock()
        self.conn = sqlite3.connect(db_path, check_same_thread=False)
        configure_sqlite(self.conn)
        with self._lock:
            c = self.conn.cursor()
            c.execute("CREATE TABLE IF NOT EXISTS feedback("
                      "id INTEGER PRIMARY KEY, kind TEXT NOT NULL, question TEXT NOT NULL, "
                      "answer TEXT NOT NULL DEFAULT '', correction TEXT NOT NULL DEFAULT '', "
                      "session_id TEXT NOT NULL DEFAULT '', ts TEXT NOT NULL, embedding BLOB)")
            c.execute("CREATE INDEX IF NOT EXISTS idx_feedback_kind ON feedback(kind)")
            c.execute("CREATE TABLE IF NOT EXISTS meta(key TEXT PRIMARY KEY, value TEXT)")
            self.conn.commit()
        self._cache = None  # (ids, kinds, matrix) of rows with an embedding
        if legacy_jsonl:
            try:
                n = self.import_jsonl_once(legacy_jsonl)
                if n:
                    print(f"[feedback] imported {n} corrections from {legacy_jsonl}")
            except Exception as e:
                print(f"[feedback] could not import {legacy_jsonl}: {type(e).__name__}: {e}")

    # --- embeddings ---------------------------------------------------------
    def _embed(self, texts: list) -> np.ndarray:
        vecs = self.embedder.encode(list(texts), normalize_embeddings=True)
        return np.asarray(vecs, dtype=np.float32).reshape(len(texts), -1)

    def _matrix(self):
        """(ids, kinds, matrix); built once, rebuilt after any write. Lock held."""
        if self._cache is None:
            rows = self.conn.execute(
                "SELECT id, kind, embedding FROM feedback WHERE embedding IS NOT NULL").fetchall()
            if rows:
                ids = [r[0] for r in rows]
                kinds = [r[1] for r in rows]
                mat = np.vstack([np.frombuffer(r[2], dtype=np.float32) for r in rows])
            else:
                ids, kinds, mat = [], [], np.zeros((0, 0), dtype=np.float32)
            self._cache = (ids, kinds, mat)
        return self._cache

    # --- writes -------------------------------------------------------------
    def add(self, kind: str, question: str, answer: str, correction: str = "",
            session_id: str = "") -> int:
        """Store a rating. Rating the same answer again (same session, question
        and answer) replaces the earlier rating. Returns the row id."""
        if kind not in KINDS:
            raise ValueError(f"kind must be one of {KINDS}")
        question = (question or "").strip()
        answer = (answer or "").strip()
        correction = (correction or "").strip()
        if not question:
            raise ValueError("There is no question to rate.")
        if kind == "correction" and not correction:
            raise ValueError("A correction needs the correct answer.")
        emb = self._embed([question])[0].tobytes()  # outside the lock: slowest step
        with self._lock:
            c = self.conn.cursor()
            c.execute("DELETE FROM feedback WHERE session_id=? AND question=? AND answer=?",
                      (session_id or "", question, answer))
            c.execute("INSERT INTO feedback(kind, question, answer, correction, session_id, ts, embedding) "
                      "VALUES (?,?,?,?,?,?,?)",
                      (kind, question, answer, correction, session_id or "", _now(), emb))
            self.conn.commit()
            self._cache = None
            return c.lastrowid

    def delete(self, entry_id: int) -> bool:
        with self._lock:
            n = self.conn.execute("DELETE FROM feedback WHERE id=?", (int(entry_id),)).rowcount
            self.conn.commit()
            self._cache = None
            return n > 0

    def delete_correction(self, entry_id: int) -> bool:
        """Delete a correction only (good/bad rows are left alone)."""
        with self._lock:
            n = self.conn.execute("DELETE FROM feedback WHERE id=? AND kind='correction'",
                                  (int(entry_id),)).rowcount
            self.conn.commit()
            self._cache = None
            return n > 0

    def clear(self, kind: Optional[str] = None) -> int:
        with self._lock:
            if kind:
                n = self.conn.execute("DELETE FROM feedback WHERE kind=?", (kind,)).rowcount
            else:
                n = self.conn.execute("DELETE FROM feedback").rowcount
            self.conn.commit()
            self._cache = None
            return n

    # --- reads --------------------------------------------------------------
    def counts(self) -> dict:
        with self._lock:
            rows = dict(self.conn.execute("SELECT kind, COUNT(*) FROM feedback GROUP BY kind").fetchall())
        return {"good": rows.get("good", 0), "bad": rows.get("bad", 0),
                "corrections": rows.get("correction", 0)}

    def list_entries(self, kind: Optional[str] = None, limit: int = 200) -> list:
        """Newest first."""
        q = "SELECT id, kind, question, answer, correction, session_id, ts FROM feedback"
        args = []
        if kind:
            q += " WHERE kind=?"
            args.append(kind)
        q += " ORDER BY id DESC LIMIT ?"
        args.append(int(limit))
        with self._lock:
            rows = self.conn.execute(q, args).fetchall()
        keys = ("id", "kind", "question", "answer", "correction", "session_id", "ts")
        return [dict(zip(keys, r)) for r in rows]

    def list_corrections(self, limit: int = 200) -> list:
        return self.list_entries("correction", limit)

    def find_similar(self, question: str, min_similarity: float = 0.75,
                     max_corrections: int = 2, max_good: int = 1, max_bad: int = 1) -> dict:
        """Past feedback on questions similar to this one (cosine on the
        question embeddings, at or above min_similarity), best first:
        {"corrections": [...], "good": [...], "bad": [...]}; each entry is a
        list_entries dict plus "score"."""
        out = {"corrections": [], "good": [], "bad": []}
        question = (question or "").strip()
        if not question:
            return out
        with self._lock:
            ids, kinds, mat = self._matrix()
        if not ids:
            return out
        q = self._embed([question])[0]
        if mat.shape[1] != q.shape[0]:  # embedding model changed: no match
            return out
        sims = mat @ q
        order = np.argsort(-sims)
        limits = {"correction": max_corrections, "good": max_good, "bad": max_bad}
        picked = {"correction": [], "good": [], "bad": []}
        for i in order:
            s = float(sims[i])
            if s < min_similarity:
                break
            k = kinds[i]
            if len(picked[k]) < limits.get(k, 0):
                picked[k].append((ids[i], s))
        wanted = [i for v in picked.values() for i, _ in v]
        if not wanted:
            return out
        with self._lock:
            rows = self.conn.execute(
                f"SELECT id, kind, question, answer, correction, session_id, ts FROM feedback "
                f"WHERE id IN ({','.join('?' * len(wanted))})", wanted).fetchall()
        keys = ("id", "kind", "question", "answer", "correction", "session_id", "ts")
        by_id = {r[0]: dict(zip(keys, r)) for r in rows}
        for k, name in (("correction", "corrections"), ("good", "good"), ("bad", "bad")):
            for i, s in picked[k]:
                if i in by_id:
                    out[name].append({**by_id[i], "score": round(s, 3)})
        # A bad rating of the same answer a correction already covers adds nothing.
        wrong = {c["answer"] for c in out["corrections"]}
        out["bad"] = [b for b in out["bad"] if b["answer"] not in wrong]
        return out

    @staticmethod
    def prompt_block(found: dict, max_chars: int = 2400) -> str:
        """System-message text for find_similar()'s result ('' if nothing).
        Corrections first, then a bad answer to avoid, then a style example;
        whole entries are dropped from the end to stay within max_chars."""
        parts = []
        for c in found.get("corrections", []):
            parts.append(
                "The user previously corrected you on a similar question. Follow the correction.\n"
                f"Question: {_cap(c['question'], _Q_CHARS)}\n"
                f"Your wrong answer: {_cap(c['answer'], _WRONG_CHARS) or '(not recorded)'}\n"
                f"The correct answer: {_cap(c['correction'], _FIX_CHARS)}")
        for b in found.get("bad", []):
            parts.append(
                "A previous answer the user rated bad, on a similar question. Do not repeat it.\n"
                f"Question: {_cap(b['question'], _Q_CHARS)}\n"
                f"Answer rated bad: {_cap(b['answer'], _BAD_CHARS)}")
        for g in found.get("good", []):
            parts.append(
                "An earlier answer the user rated good, on a similar question. Use it as a "
                "guide to the style and level of detail they like (not as facts for this question).\n"
                f"Question: {_cap(g['question'], _Q_CHARS)}\n"
                f"Answer rated good: {_cap(g['answer'], _GOOD_CHARS)}")
        out = []
        size = 0
        for p in parts:
            if size + len(p) + 2 > max_chars:
                break
            out.append(p)
            size += len(p) + 2
        return "\n\n".join(out)

    # --- import / export ----------------------------------------------------
    def import_jsonl_once(self, path: str) -> int:
        """Import the old data/training/corrections.jsonl once (meta flag).
        The file is left in place. Returns the number imported."""
        with self._lock:
            done = self.conn.execute("SELECT value FROM meta WHERE key='legacy_jsonl_imported'").fetchone()
        if done or not Path(path).exists():
            return 0
        items = []
        raw = Path(path).read_bytes()
        try:
            text = raw.decode("utf-8-sig")
        except UnicodeDecodeError:
            text = raw.decode("cp1252", errors="replace")
        for line in text.splitlines():
            line = line.strip()
            if not line:
                continue
            try:
                e = json.loads(line)
            except ValueError:
                continue
            q = str(e.get("instruction") or "").strip()
            fix = str(e.get("output") or "").strip()
            if q and fix:
                items.append((q, str(e.get("wrong_output") or "").strip(), fix,
                              str(e.get("timestamp") or _now())))
        embs = self._embed([q for q, *_ in items]) if items else []
        with self._lock:
            c = self.conn.cursor()
            for (q, wrong, fix, ts), emb in zip(items, embs):
                c.execute("INSERT INTO feedback(kind, question, answer, correction, session_id, ts, embedding) "
                          "VALUES ('correction',?,?,?,'',?,?)", (q, wrong, fix, ts, emb.tobytes()))
            c.execute("INSERT OR REPLACE INTO meta(key, value) VALUES ('legacy_jsonl_imported', ?)", (_now(),))
            self.conn.commit()
            self._cache = None
        return len(items)

    def export_training_set(self, path: Optional[str] = None) -> tuple:
        """Write the corrections as JSONL {"instruction", "output"} (for anyone
        who wants to fine-tune elsewhere). Returns (path, count)."""
        folder = self.export_dir or str(Path(self.db_path).parent.parent / "training")
        path = path or str(Path(folder) / "corrections_export.jsonl")
        Path(path).parent.mkdir(parents=True, exist_ok=True)
        rows = self.list_corrections(limit=1_000_000)
        with open(path, "w", encoding="utf-8") as f:
            for r in reversed(rows):  # oldest first
                f.write(json.dumps({"instruction": r["question"], "output": r["correction"]},
                                   ensure_ascii=False) + "\n")
        return path, len(rows)
