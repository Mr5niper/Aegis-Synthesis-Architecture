# src/learning/style_adapter.py
from collections import Counter
import json
import os
import re
import tempfile
import threading
from pathlib import Path

# Keep only the most recent messages' measurements, so the style follows how
# the user writes now and the file stays small.
MAX_SAMPLES = 200

# Emoji: pictographs, emoticons, transport/map, supplemental symbols, flags
# (regional indicators), dingbats and misc symbols.
_EMOJI_RE = re.compile(
    "[\U0001F300-\U0001FAFF\U0001F1E6-\U0001F1FF\u2600-\u27BF\u2B50\u2B55]"
)


def has_emoji(text: str) -> bool:
    return bool(_EMOJI_RE.search(text or ""))


def _defaults() -> dict:
    return {
        "avg_message_length": [],
        "question_types": Counter(),
        "formality_score": [],
        "emoji_usage": 0,
        "code_requests": 0,
        "total_messages": 0
    }


class StyleAdapter:
    """Learn and adapt to user's communication style.

    enabled=False (the "Style learning" setting off) records nothing and adds
    nothing to the prompt; what was learned is kept until reset()."""

    def __init__(self, storage_path: str = "data/user_data/style_patterns.json", enabled: bool = True):
        self.storage_path = Path(storage_path)
        self.storage_path.parent.mkdir(parents=True, exist_ok=True)
        self.enabled = bool(enabled)
        self._lock = threading.Lock()
        self.user_patterns = self._load_patterns()

    def _load_patterns(self):
        """Load previously learned patterns"""
        if self.storage_path.exists():
            try:
                with open(self.storage_path, encoding="utf-8") as f:
                    data = json.load(f)
                out = _defaults()
                out.update(data)
                # Convert Counter back from dict
                out["question_types"] = Counter(data.get("question_types", {}))
                for k in ("avg_message_length", "formality_score"):
                    out[k] = list(out.get(k) or [])[-MAX_SAMPLES:]
                return out
            except Exception as e:  # noqa: BLE001
                print(f"[style] could not read {self.storage_path} ({type(e).__name__}); starting fresh")

        return _defaults()

    def save_patterns(self):
        """Persist learned patterns (atomic: write a temp file, then replace).
        Under the lock, so an older snapshot can never land after a newer one
        or after reset() (the file is small; this takes about a millisecond)."""
        with self._lock:
            self._save_locked()

    def _save_locked(self):
        data = dict(self.user_patterns)
        # Convert Counter to dict for JSON serialization
        data["question_types"] = dict(data["question_types"])
        data["avg_message_length"] = list(data["avg_message_length"])
        data["formality_score"] = list(data["formality_score"])
        fd, tmp = tempfile.mkstemp(dir=str(self.storage_path.parent), prefix=".style-", suffix=".tmp")
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                json.dump(data, f, indent=2)
            os.replace(tmp, self.storage_path)
        except Exception:
            try:
                os.unlink(tmp)
            except OSError:
                pass
            raise

    def reset(self):
        """Forget everything learned (memory and file)."""
        with self._lock:
            self.user_patterns = _defaults()
            try:
                self.storage_path.unlink()
            except FileNotFoundError:
                pass

    def stats(self) -> dict:
        """Small summary for the settings panel."""
        with self._lock:
            return {"messages": self.user_patterns["total_messages"],
                    "samples": len(self.user_patterns["avg_message_length"])}

    def analyze_message(self, text: str):
        """Extract patterns from user message"""
        if not self.enabled:
            return
        text = text or ""
        with self._lock:
            p = self.user_patterns
            p["total_messages"] += 1

            if len(text.split()) > 0:
                p["avg_message_length"].append(len(text.split()))
                del p["avg_message_length"][:-MAX_SAMPLES]

            text_lower = text.lower()
            if "how" in text_lower:
                p["question_types"]["how"] += 1
            if "why" in text_lower:
                p["question_types"]["why"] += 1
            if "what" in text_lower:
                p["question_types"]["what"] += 1

            formal_words = ["please", "could you", "would you", "kindly"]
            formality = sum(1 for w in formal_words if w in text_lower)
            p["formality_score"].append(formality)
            del p["formality_score"][:-MAX_SAMPLES]

            if has_emoji(text):
                p["emoji_usage"] += 1

            if "```" in text or "code" in text_lower or "function" in text_lower:
                p["code_requests"] += 1

        try:
            self.save_patterns()
        except Exception as e:  # noqa: BLE001
            print(f"[style] save failed: {type(e).__name__}: {e}")

    def get_adapted_prompt_prefix(self) -> str:
        """Generate system prompt modifications based on learned style"""
        if not self.enabled:
            return ""
        with self._lock:
            p = self.user_patterns
            if p["total_messages"] < 5 or not p["avg_message_length"]:
                return ""
            lengths = list(p["avg_message_length"])
            formality_scores = list(p["formality_score"]) or [0]
            code_ratio = p["code_requests"] / p["total_messages"]

        adaptations = []

        # Length preference
        avg_len = sum(lengths) / len(lengths)
        if avg_len < 10:
            adaptations.append("User prefers brief messages. Be concise.")
        elif avg_len > 30:
            adaptations.append("User writes detailed messages. Provide thorough responses.")

        # Formality
        avg_formality = sum(formality_scores) / len(formality_scores)
        if avg_formality > 0.5:
            adaptations.append("User is formal. Maintain professional tone.")
        else:
            adaptations.append("User is casual. Use conversational tone.")

        # Code interest
        if code_ratio > 0.3:
            adaptations.append("User frequently requests code. Prioritize code examples.")

        return " ".join(adaptations)
