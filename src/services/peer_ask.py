# src/services/peer_ask.py
"""Peer "ask": a trusted collaborator's assistant asks this assistant a
question inside a Kairos session, and this side answers it with its own agent.

Messages (sent with SessionManager.send_session):
    ask     {"type": "ask", "ask_id": str, "question": str}
    answer  {"type": "answer", "ask_id": str, "answer": str}
            {"type": "answer", "ask_id": str, "error": str}

Rules on the answering side:
  - Only the consent RECIPIENT answers (it is the side that approved the
    scope), and only when "ask" is listed in the consent scope's tools.
  - The question runs as one agent turn in a separate memory database, one
    memory session per collaboration session. It never touches the owner's
    chat history, profile, style model, personal facts or (unless "kb_query" is
    also in scope) knowledge base.
  - Web use needs both the owner's own Web Access settings and the scope:
    "search_web" to search, "fetch_url" to read a page the question names.
    "ask" alone answers from the model only. When 'Allow all sites' is off,
    the peer cannot grant the web consent itself.
  - One ask runs at a time and only a few may wait, so a peer cannot starve the
    owner's own chat (the model serializes calls, so the owner's turn waits at
    most for the peer's current model call).
"""
import asyncio
import collections
import os
import time
import uuid
from typing import Awaitable, Callable, Optional

from ..agent.react_async import ReActAgent
from ..memory.conversation_store import ConversationMemory
from ..secure.consent import ConsentToken

MAX_QUESTION_CHARS = 2000
MAX_ANSWER_CHARS = 4000
MAX_WAITING = 2            # asks queued behind the running one
ASK_TIMEOUT_SEC = 240

_PEER_NOTE = ("You are answering a question sent by a trusted collaborator's "
              "assistant during a collaboration session, not a message from "
              "your owner. Answer it directly and concisely. Do not reveal "
              "personal details about your owner.")
_NO_CONSENT_NOTE = ("\n\n(Web lookups need my owner's approval, so this was "
                    "answered without the web.)")


def new_ask_id() -> str:
    return f"a-{uuid.uuid4().hex[:8]}"


def scope_tools(consent: dict) -> list:
    """The scope's tools as a list of names. Anything but a list of strings
    grants nothing: a string such as "ask kb_query" must not match by
    substring."""
    scope = (consent or {}).get("scope")
    tools = scope.get("tools") if isinstance(scope, dict) else None
    return [t for t in tools if isinstance(t, str)] if isinstance(tools, list) else []


def scope_allows_ask(consent: dict) -> bool:
    """True only when "ask" is listed explicitly in the consent scope (an empty
    tools list does NOT grant ask)."""
    return "ask" in scope_tools(consent) and ConsentToken.allows(consent, "ask", {})


class _NoProfile:
    def get_system_prompt_addon(self) -> str: return ""


class _NoStyle:
    def analyze_message(self, _msg: str) -> None: pass
    def get_adapted_prompt_prefix(self) -> str: return ""


class _NoGraph:
    def facts_for_prompt(self, _n: int = 8) -> str: return ""


class _NoKB:
    def retrieve_context(self, _q: str, _k: int = 3) -> str: return ""


class _NoInbox:
    def add(self, *_a, **_k) -> None: pass


class _Proxy:
    """Attribute pass-through with some attributes overridden."""
    def __init__(self, base, **over):
        self._base, self._over = base, over

    def __getattr__(self, name):
        over = self.__dict__.get("_over", {})
        return over[name] if name in over else getattr(self._base, name)


class _PeerTools:
    """The owner's tool registry as seen by a peer's ask, narrowed by the
    session scope: the web is used only when the owner's Web Access allows it
    AND the scope grants it ("fetch_url" to read a page the question names,
    "search_web" to search). Scope "ask" alone answers from the model only.
    The one-time web consent message is replaced by a plain note: a peer cannot
    say 'yes' on the owner's behalf."""
    _REFUSED = "Access disabled by the collaboration scope."

    def __init__(self, tools, scope_tools=()):
        self._tools = tools
        self._fetch = "fetch_url" in scope_tools
        self._search = "search_web" in scope_tools
        a = tools.cfg.assistant
        self.cfg = _Proxy(tools.cfg, assistant=_Proxy(
            a, allow_web_search=bool(a.allow_web_search) and (self._fetch or self._search)))

    async def call(self, name: str, args: dict) -> str:
        if name == "fetch_url" and not self._fetch:
            return self._REFUSED
        if name in ("research_web", "search_web") and not self._search:
            return self._REFUSED
        if name not in ("fetch_url", "research_web", "search_web"):
            return self._REFUSED  # the ask path uses only the web tools
        return await self._tools.call(name, args)

    def consent_warning(self) -> str:
        return _NO_CONSENT_NOTE

    def __getattr__(self, name):
        return getattr(self._tools, name)


class _PeerAgent(ReActAgent):
    """ReActAgent that never takes a peer's 'yes' as web-search consent."""
    @staticmethod
    def _is_affirmative(msg: str) -> bool:
        return False


class PeerLog:
    """In-memory log of collaboration traffic for the Contacts panel: what this
    side sent (asks, tasks) and what came back (answers, results)."""
    def __init__(self, maxlen: int = 200):
        self.rows = collections.deque(maxlen=maxlen)
        self.peer_of: Callable[[str], str] = lambda sid: ""

    def _add(self, sid: str, direction: str, kind: str, item_id: str, text: str):
        self.rows.append((time.strftime("%H:%M:%S"), sid, self.peer_of(sid) or "?",
                          direction, kind, item_id, (text or "")[:MAX_ANSWER_CHARS]))

    def outgoing(self, sid: str, msg: dict):
        t = msg.get("type", "")
        text = msg.get("question") if t == "ask" else f"{msg.get('tool', '')} {msg.get('args', {})}"
        self._add(sid, "sent", t, msg.get("ask_id") or msg.get("task_id") or "", text)

    def incoming(self, sid: str, msg: dict):
        t = msg.get("type", "")
        if t == "ask":
            self._add(sid, "received", "ask", msg.get("ask_id", ""), msg.get("question", ""))
        elif t in ("answer", "result"):
            body = msg.get("error")
            body = f"Error: {body}" if body else str(msg.get("answer") if t == "answer" else msg.get("result", ""))
            self._add(sid, "received", t, msg.get("ask_id") or msg.get("task_id") or "", body)

    def table(self) -> list:
        """Rows newest first: [time, session, peer, direction, type, id, text]."""
        # list() copies the deque in one step: the UI calls this from a worker
        # thread while the mesh loop appends.
        return [list(r) for r in reversed(list(self.rows))]


class PeerAskService:
    def __init__(self, sessions, own_peer_id: str, llm_getter: Callable[[], Awaitable],
                 tools, cfg, kb=None, log: Optional[PeerLog] = None,
                 consent_for: Optional[Callable[[str], Optional[dict]]] = None):
        self.sessions, self.own_peer_id, self.llm_getter = sessions, own_peer_id, llm_getter
        # consent_for(sid) -> the verified consent when this node is the
        # recipient and it has not expired, else None (SessionExec.consent_for).
        self.consent_for = consent_for or self._own_consent_for
        self.tools, self.cfg, self.kb, self.log = tools, cfg, kb, log
        db_dir = os.path.dirname(cfg.paths.conversation_db) or "."
        self._mem = ConversationMemory(os.path.join(db_dir, "peer_sessions.db"))
        self._run_lock = asyncio.Lock()
        self._pending = 0  # asks running or waiting
        self._tasks = set()

    def _own_consent_for(self, sid: str) -> Optional[dict]:
        sess = self.sessions.sessions.get(sid)
        consent = (sess.consent or {}) if sess else {}
        if consent.get("recipient_id") != self.own_peer_id:
            return None
        if int(consent.get("exp", 0)) < int(time.time()):
            return None
        return consent

    async def _reply(self, sid: str, ask_id: str, *, answer: str = None, error: str = None):
        msg = {"type": "answer", "ask_id": ask_id}
        if error is not None:
            msg["error"] = error
        else:
            msg["answer"] = (answer or "").strip()[:MAX_ANSWER_CHARS]
        err = await self.sessions.send_session(sid, msg)
        if self.log:
            body = msg.get("answer") or f"Error: {error}"
            self.log._add(sid, "not sent" if err else "sent", "answer", ask_id,
                          f"{err} | {body}" if err else body)

    async def handle(self, sid: str, msg: dict):
        """Validate an incoming ask and queue it. Returns at once: the answer
        runs in its own task so the mesh listener keeps receiving meanwhile."""
        if sid not in self.sessions.sessions:
            return
        ask_id = str(msg.get("ask_id") or "")[:40]
        consent = self.consent_for(sid)
        if not consent or not scope_allows_ask(consent):
            return await self._reply(sid, ask_id, error="not allowed by consent scope")
        question = msg.get("question")
        if not isinstance(question, str) or not question.strip():
            return await self._reply(sid, ask_id, error="empty question")
        if len(question) > MAX_QUESTION_CHARS:
            return await self._reply(sid, ask_id, error="question too long")
        if self._pending >= 1 + MAX_WAITING:
            return await self._reply(sid, ask_id, error="busy, try again later")
        self._pending += 1
        task = asyncio.ensure_future(self._run(sid, ask_id, consent, question.strip()))
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)

    async def _run(self, sid: str, ask_id: str, consent: dict, question: str):
        try:
            async with self._run_lock:  # one ask at a time
                if sid not in self.sessions.sessions:
                    # The session ended while this waited (collaboration turned
                    # off, or it expired): do no work for it.
                    print(f"[peer-ask] dropped {ask_id}: session {sid} ended")
                    return
                answer, error = await self._answer(sid, consent, question)
            if sid not in self.sessions.sessions:
                return
            await self._reply(sid, ask_id, answer=answer, error=error)
        except Exception as e:  # noqa: BLE001
            print(f"[peer-ask] could not answer {ask_id}: {type(e).__name__}: {e}")
        finally:
            self._pending -= 1

    async def send_ask(self, sid: str, question: str) -> str:
        """Initiator side: send a question to the peer of session `sid`.
        Returns a status line for the UI; the answer arrives later as an
        "answer" message and shows in the log."""
        question = (question or "").strip()
        if not question:
            return "Type a question first."
        if len(question) > MAX_QUESTION_CHARS:
            return f"Question too long ({len(question)} chars; max {MAX_QUESTION_CHARS})."
        if sid not in self.sessions.sessions:
            return f"Unknown or expired session: {sid or '(none)'}"
        msg = {"type": "ask", "ask_id": new_ask_id(), "question": question}
        err = await self.sessions.send_session(sid, msg)
        if err:
            return f"Not sent: {err}"
        if self.log:
            self.log.outgoing(sid, msg)
        return f"Asked ({msg['ask_id']}); the answer will appear in the session log."

    async def _answer(self, sid: str, consent: dict, question: str):
        tools_in_scope = scope_tools(consent)
        kb = self.kb if (self.kb is not None and "kb_query" in tools_in_scope) else _NoKB()
        cancel = asyncio.Event()
        try:
            llm = await self.llm_getter()
            agent = _PeerAgent(llm, _PeerTools(self.tools, tools_in_scope), self._mem, kb, _NoGraph(),
                               f"{self.cfg.assistant.system_prompt} {_PEER_NOTE}",
                               self.cfg.assistant.max_reasoning_steps, inbox=_NoInbox(),
                               user_profile=_NoProfile(), style_adapter=_NoStyle(),
                               distill_facts=False)

            async def collect():
                out = ""
                async for tok in agent.run(f"peer:{sid}", question, cancel):
                    out += tok
                    if len(out) > MAX_ANSWER_CHARS or sid not in self.sessions.sessions:
                        cancel.set()  # too long, or the session ended mid-answer
                        break
                return out

            return await asyncio.wait_for(collect(), timeout=ASK_TIMEOUT_SEC), None
        except asyncio.TimeoutError:
            cancel.set()
            return None, "timed out"
        except Exception as e:  # noqa: BLE001
            cancel.set()
            print(f"[peer-ask] answer error: {type(e).__name__}: {e}")
            return None, f"answer error: {type(e).__name__}"
