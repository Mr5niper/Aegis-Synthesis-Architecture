# src/proactive/sentinel.py
import asyncio
from typing import Optional
from datetime import datetime
try: import pyperclip
except Exception: pyperclip = None
try: import pygetwindow as gw
except Exception: gw = None
from ..core.event_bus import EventBus
from ..core.policy import PolicyManager
from ..core.model_manager import ModelManager

class Sentinel:
    def __init__(self, manager: ModelManager, bus: EventBus, policy: PolicyManager, poll_sec: int = 3):
        # Holds the ModelManager, NOT a fixed llm. With lazy one-at-a-time model
        # loading, the resident model can change (or be temporarily unloaded), so
        # we fetch the active model from the manager right before each call. That
        # also means a model swap is safe: the manager serializes swap vs. use.
        self.manager, self.bus, self.policy, self.poll_sec = manager, bus, policy, poll_sec
        self._last_clip, self._last_title = "", ""
        self._last_err = ""

    def _get_context(self) -> tuple[str, str]:
        clip = pyperclip.paste() if pyperclip else ""
        title = (w.title if (w := gw.getActiveWindow()) else "") if gw else ""
        return clip or "", title or ""

    async def _suggest(self, clip: str, title: str) -> Optional[str]:
        prompt = (f"System: You are a proactive assistant. Based on the clipboard and window title, suggest one highly relevant action in a single sentence. "
                  f"Examples: 'Summarize the copied text.' or 'Search docs for: pandas read_csv'.\n\nClipboard: {clip[:500]}\nActive Window: {title[:200]}\n\nSuggestion:")
        try:
            llm = await self.manager.get_active()
            return (await llm.generate_async(prompt, 64, 0.4)).strip()
        except Exception: return None

    async def run(self):
        await self.bus.publish("suggestions", {"text":"Sentinel online.", "source":"sentinel"})
        loop = asyncio.get_running_loop()
        while True:
            await asyncio.sleep(self.poll_sec)
            # One failed check (e.g. the clipboard is locked by another app)
            # must not end the task for the rest of the session.
            try:
                await self._check(loop)
                self._last_err = ""
            except Exception as e:  # noqa: BLE001 (CancelledError still stops it)
                err = f"{type(e).__name__}: {e}"
                if err != self._last_err:  # log once per distinct error, not every poll
                    print(f"[sentinel] check failed, will retry: {err}")
                self._last_err = err

    async def _check(self, loop):
        if not self.policy.proactive_enabled or self.policy.in_quiet_hours(datetime.now().hour):
            return
        # Clipboard / window reads are blocking OS calls: keep them off the
        # GUI server's event loop.
        clip, title = await loop.run_in_executor(None, self._get_context)
        if not ((clip and clip != self._last_clip) or (title and title != self._last_title)):
            return  # nothing new: do not spend the suggestion budget
        if not self.policy.throttle_ok():
            return  # budget spent; the change is still new at the next poll
        self._last_clip, self._last_title = clip or self._last_clip, title or self._last_title
        if sug := await self._suggest(clip, title):
            await self.bus.publish("suggestions", {"text":sug, "source":"sentinel"})