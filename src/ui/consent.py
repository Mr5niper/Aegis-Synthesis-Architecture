# src/ui/consent.py
import asyncio
import time
from typing import Dict, List, Optional

class ConsentBroker:
    """Pending collaboration requests waiting for the user's Approve/Decline.

    create() is called by the consent callback (on the app's event loop) and
    returns a future that resolve() completes. Each request also keeps the
    details the UI shows (peer, alias, fingerprint, scope, deadline)."""

    def __init__(self):
        self._pending: Dict[str, asyncio.Future] = {}
        self._info: Dict[str, dict] = {}

    def create(self, request_id: str, info: Optional[dict] = None,
               timeout_sec: float = 120) -> asyncio.Future:
        fut = asyncio.get_event_loop().create_future()
        self._pending[request_id] = fut
        meta = dict(info or {})
        meta.setdefault("created", time.time())
        meta["deadline"] = meta["created"] + float(timeout_sec)
        meta["req_id"] = request_id
        self._info[request_id] = meta
        return fut

    def resolve(self, request_id: str, decision: bool) -> bool:
        """Complete a pending request. Returns False if it is unknown or
        already finished (approved, declined or timed out)."""
        self._info.pop(request_id, None)
        fut = self._pending.pop(request_id, None)
        if not fut or fut.done():
            return False
        loop = fut.get_loop()
        try:
            running = asyncio.get_running_loop()
        except RuntimeError:
            running = None
        if running is loop:
            fut.set_result(decision)
        else:
            # Called from another thread (a sync UI handler): complete the
            # future on the loop that owns it.
            loop.call_soon_threadsafe(lambda: fut.done() or fut.set_result(decision))
        return True

    def discard(self, request_id: str):
        """Forget a request (it timed out or was cancelled)."""
        self._info.pop(request_id, None)
        self._pending.pop(request_id, None)

    def list_pending(self) -> List[dict]:
        """Details of requests still waiting, oldest first. Expired ones are
        dropped."""
        now = time.time()
        # Snapshot first: create() runs on the mesh loop and resolve() on UI
        # worker threads while the refresh timer calls this from another thread.
        items = list(self._info.items())
        for rid, m in items:
            if m["deadline"] <= now:
                self.discard(rid)
        return sorted((dict(m) for _rid, m in items if m["deadline"] > now), key=lambda m: m["created"])
