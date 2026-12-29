import asyncio, time
from typing import Callable, Awaitable, Optional
from ..mesh.session import SessionManager
from ..secure.consent import ConsentToken, DEFAULT_MAX_K
from ..tools.registry_async import AsyncToolRegistry
from ..memory.vector_store import LiteVectorStore
from ..core.config import AppConfig

def _whole_number(v):
    """An int for an exact whole number (3, "3", 3.0), else None (refused)."""
    if isinstance(v, bool):
        return None
    if isinstance(v, int):
        return v
    if isinstance(v, float) and v.is_integer():
        return int(v)
    if isinstance(v, str) and v.strip().lstrip("-").isdigit():
        return int(v.strip())
    return None

class SessionExec:
    """Runs a peer's requests inside an approved session, within the scope the
    owner approved. Only the consent RECIPIENT executes (the initiator never
    approved anything), every request is checked against the stored consent
    with ConsentToken.allows, and an expired consent runs nothing.

    task:   {"type":"task","task_id":str,"tool":str,"args":{}}
    result: {"type":"result","task_id":same,"tool":same,"result":str}
            or {...,"error":str}"""

    # Tools a peer may ever run, whatever the scope says.
    _PEER_TOOLS = ("kb_query", "fetch_url", "search_web")
    # Peer tasks run one at a time with at most _MAX_WAITING queued behind
    # it; more get "busy, try again later" (a peer cannot fire hundreds of
    # fetches/searches from the owner's IP).
    _MAX_WAITING = 2

    def __init__(self, sessions: SessionManager):
        self.sessions = sessions
        self.kb: Optional[LiteVectorStore] = None
        self.cfg: Optional[AppConfig] = None
        self.sessions.on_session_message = self._handle
        self._run_lock = asyncio.Lock()
        self._queued = 0  # tasks admitted (running or waiting)
        self.log = None          # PeerLog (services/peer_ask.py), shown in the Contacts panel
        self.ask_service = None  # PeerAskService: answers "ask" messages

    def register_kb(self, kb: LiteVectorStore): self.kb = kb
    def register_config(self, cfg: AppConfig): self.cfg = cfg

    def consent_for(self, session_id: str) -> Optional[dict]:
        """The session's verified consent, only when this node is its
        recipient (the side whose owner approved it) and it has not expired;
        else None."""
        sess = self.sessions.sessions.get(session_id)
        consent = getattr(sess, "consent", None) or {}
        if consent.get("recipient_id") != self.sessions.p2p.peer_id:
            return None
        try:
            if int(consent.get("exp", 0)) < int(time.time()):
                return None
        except (TypeError, ValueError):
            return None
        return consent

    async def _handle(self, session_id: str, msg: dict):
        if self.log: self.log.incoming(session_id, msg)
        if msg.get("type") == "ask" and self.ask_service:
            return await self.ask_service.handle(session_id, msg)
        if msg.get("type") != "task": return
        tool, args = msg.get("tool",""), msg.get("args",{})
        if not isinstance(args, dict): args = {}
        reply = {"type": "result", "task_id": msg.get("task_id", ""), "tool": tool}

        async def _send(**kw):
            err = await self.sessions.send_session(session_id, {**reply, **kw})
            if err: print(f"[mesh] could not send result for {session_id}: {err}")

        consent = self.consent_for(session_id)
        if consent is None:
            sess = self.sessions.sessions.get(session_id)
            if sess and (sess.consent or {}).get("recipient_id") == self.sessions.p2p.peer_id:
                return await _send(error="consent expired")
            return  # we are the initiator: a peer cannot run tools on our side
        # Defensively restrict allowed tools from peers
        if tool not in self._PEER_TOOLS:
            return await _send(error="tool not allowed")
        if "k" in args:
            args = {**args, "k": _whole_number(args["k"])}  # "3" -> 3; 3.5, -1, junk -> refused below
        if not ConsentToken.allows(consent, tool, args):
            return await _send(error="not allowed by consent scope")
        lim = (consent.get("scope") or {}).get("args") or {}
        if "k" not in args:
            # The tool's default k may exceed the limit: use the limit.
            args = {**args, "k": lim.get("max_k", DEFAULT_MAX_K)}
        # Create a temporary, restricted tool registry for this execution
        if not (self.kb and self.cfg):
            return await _send(error="not available")
        if self._queued > self._MAX_WAITING:  # one running + _MAX_WAITING waiting
            return await _send(error="busy, try again later")
        self._queued += 1
        try:
            async with self._run_lock:
                reg = AsyncToolRegistry(self.kb, self.cfg, peer_client=None)
                try:
                    res = await reg.call(tool, args)
                except Exception as e:  # noqa: BLE001
                    return await _send(error=f"{type(e).__name__}")
        finally:
            self._queued -= 1
        await _send(result=res)
