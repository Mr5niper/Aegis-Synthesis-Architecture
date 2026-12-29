import json, asyncio
import os
from typing import Dict, Any, List, Callable, Optional
from ..internet.search import WebSearch
from ..internet.fetch import fetch_text, extract_relevant, check_url, BROWSER_USER_AGENT
from ..internet.cache import WebCache, is_error_text
from ..memory.vector_store import LiteVectorStore
from ..core.config import AppConfig
import ast, operator as op
# Note: CodeSandbox import is moved inside __init__ to support conditional registration

def _safe_eval(expr: str) -> float | int:
    allowed_ops = {
        ast.Add: op.add, ast.Sub: op.sub, ast.Mult: op.mul, ast.Div: op.truediv,
        ast.Mod: op.mod, ast.Pow: op.pow, ast.USub: op.neg, ast.UAdd: op.pos,
        ast.FloorDiv: op.floordiv,
    }
    def _eval(node):
        if isinstance(node, ast.Num): return node.n
        if isinstance(node, ast.UnaryOp) and type(node.op) in allowed_ops:
            return allowed_ops[type(node.op)](_eval(node.operand))
        if isinstance(node, ast.BinOp) and type(node.op) in allowed_ops:
            return allowed_ops[type(node.op)](_eval(node.left), _eval(node.right))
        raise ValueError("disallowed expression")
    return _eval(ast.parse(expr, mode="eval").body)

def _clamp_k(value, default: int) -> int:
    """k for a tool call, as an int from 1 to 20 (a negative k would slice
    nearly the whole knowledge base; junk falls back to the default)."""
    try:
        k = int(value)
    except (TypeError, ValueError, OverflowError):
        k = default
    return max(1, min(k, 20))

class AsyncToolRegistry:
    def __init__(self, kb: LiteVectorStore, cfg: AppConfig, peer_client: Optional[object] = None):
        self.kb, self.cfg, self.peer_client = kb, cfg, peer_client
        self.cache = WebCache(cfg.paths.web_cache_db, cfg.assistant.web_cache_ttl_min)
        self.searcher = WebSearch()
        self.tools: Dict[str, Callable[[Dict[str, Any]], asyncio.Future]] = {
            "now": self._now,
            "calc": self._calc,
            "none": self._none,
            # Web tools are always registered; each checks the allow_web_search
            # master switch live at call time (see _web_enabled), so toggling web
            # access on/off in the UI takes effect immediately without rebuilding
            # the registry. When the switch is off they return the disabled
            # message (and the agent does not call them at all anyway).
            "search_web": self._search_web,
            "research_web": self._research_web,
            "fetch_url": self._fetch_url,
            "kb_add": self._kb_add,
            "kb_query": self._kb_query,
            "ingest_url": self._ingest_url,
        }

        # Conditionally add code_exec
        if cfg.assistant.allow_code_exec and os.getenv("AEGIS_ENABLE_CODE_EXEC", "") == "1":
            from .sandbox import CodeSandbox
            self.sandbox = CodeSandbox()
            self.tools["code_exec"] = self._code_exec
        else:
            self.tools["code_exec"] = self._blocked_code_exec

    def list_tools(self) -> List[str]:
        return list(self.tools.keys())

    # Tool names that reach out to the internet. Used by the agent to decide
    # when the one-time, per-session web-search consent gate applies.
    WEB_TOOLS = ("search_web", "research_web", "fetch_url", "ingest_url")

    def _web_enabled(self) -> bool:
        """True when the web-access MASTER switch (allow_web_search) is on. Read
        live so the UI toggle takes effect immediately. When False, all web
        tools refuse and web_open() is forced off."""
        return bool(self.cfg.assistant.allow_web_search)

    def web_open(self) -> bool:
        """True when the 'Allow all sites' master switch is on, meaning web
        tools may read any page without asking. When False, only the domains in
        allow_domains are readable and the agent asks one-time consent. Also
        False whenever the web-access master switch is off (no web at all)."""
        return self._web_enabled() and bool(self.cfg.assistant.allow_all_web)

    def consent_warning(self) -> str:
        """The message shown once per session before the first web search when
        'Allow all sites' is OFF. Explains what happens and the limitation."""
        allowed = ", ".join(self.cfg.assistant.allow_domains) or "(none listed)"
        prov = (self.cfg.assistant.search_provider or "").strip().lower()
        name = "Tavily" if prov == "tavily" else "DuckDuckGo"
        # DuckDuckGo searches fall back to ddgs metasearch when DuckDuckGo is
        # busy, so say where the words may actually go.
        dest = name if prov == "tavily" else (
            "DuckDuckGo, or, when DuckDuckGo is busy, to other public search "
            "engines (such as Yahoo, Brave, Mojeek or Wikipedia)")
        return (
            "\n\n---\n"
            f"To answer that, I can search the web with {name}. Before I do, "
            "you should know:\n"
            f"- Your search words are sent to {dest} (they leave this machine).\n"
            "- 'Allow all sites' is currently OFF, so I can only open and read "
            "pages from your allowed-domains list: " + allowed + ".\n"
            "- Results from other sites will show up in the search list but I "
            "will not be able to open them, so the answer may be limited.\n"
            "You can turn on 'Allow all sites' in the Web Access panel for full "
            "reading. Reply 'yes' to search now within the allowed list. I will "
            "only ask this once per session."
        )

    async def call(self, name: str, args: Dict[str, Any]) -> str:
        if name not in self.tools:
            return f"Error: unknown tool '{name}'"
        try:
            return await asyncio.wait_for(self.tools[name](args or {}), timeout=self.cfg.assistant.tool_timeout_sec)
        except asyncio.TimeoutError:
            return f"Error: tool '{name}' timed out"
        except Exception as e:
            return f"Error executing {name}: {e}"
    
    async def _code_exec(self, a):
        code = str(a.get("code", ""))
        if not code:
            return "Error: 'code' argument required."
        stdout, stderr, retcode = await self.sandbox.execute_python(code)
        out = [f"Return Code: {retcode}"]
        if stdout: out.append(f"STDOUT:\n{stdout}")
        if stderr: out.append(f"STDERR:\n{stderr}")
        return "\n".join(out).strip()

    async def _blocked_code_exec(self, _a):
        return "code_exec disabled by configuration. Set assistant.allow_code_exec: true and AEGIS_ENABLE_CODE_EXEC=1 to enable."

    async def _now(self, _a):
        from datetime import datetime
        return datetime.now().strftime("%Y-%m-%d %H:%M:%S")

    async def _calc(self, a):
        expr = str(a.get("expr",""))
        try:
            return str(_safe_eval(expr))
        except Exception as e:
            return f"Error: {e}"

    async def _search_web(self, a):
        if not self._web_enabled():
            return "Access disabled by configuration."
        q, k = str(a.get("query","")), _clamp_k(a.get("k",5), 5)
        res = await asyncio.get_event_loop().run_in_executor(
            None, self.searcher.search, q, k,
            self.cfg.assistant.search_provider, self.cfg.assistant.tavily_api_key)
        # Drop Tavily's full page text here: search_web returns a result list,
        # and whole pages would flood the model's context.
        res = [{k: v for k, v in r.items() if k != "raw_content"} for r in res]
        return json.dumps(res, ensure_ascii=False)

    async def _research_web(self, a):
        """Full research loop in one call: search, then fetch and read the top
        results, returning a compact digest the model answers from.

        For each of the top results (honoring the domain allowlist), fetch the
        page, extract the passage most relevant to the query, and assemble a
        numbered, source-attributed digest. The model reads this and writes the
        answer with a citation. Pages blocked by the allowlist or that error out
        are still listed with their status, so the model can point the user to
        the page or explain why it could not be read."""
        if not self._web_enabled():
            return "Access disabled by configuration."
        q = str(a.get("query", ""))
        k = _clamp_k(a.get("k", 4), 4)
        if not q:
            return "Error: 'query' argument required."
        # Whole-call deadline: finish a little inside tool_timeout_sec (the
        # outer wait_for in call()), so we return the pages that DID load
        # instead of being cut off and losing everything.
        loop = asyncio.get_event_loop()
        _t = float(self.cfg.assistant.tool_timeout_sec)
        deadline = loop.time() + max(0.5, min(_t - 0.5, max(3.0, _t - 2.0)))
        # 1. Search.
        try:
            results = await asyncio.wait_for(loop.run_in_executor(
                None, self.searcher.search, q, max(k, 3),
                self.cfg.assistant.search_provider, self.cfg.assistant.tavily_api_key),
                timeout=max(1.0, deadline - loop.time() - 1.0))
        except asyncio.TimeoutError:
            results = []
        if not results:
            return ("No search results were returned (the search backend may be "
                    "temporarily rate-limited). Try rephrasing or ask again.")
        # 2. Fetch and distil the top results.
        #
        # Fetch the pages CONCURRENTLY, not one after another. Each fetch_text
        # can take up to ~12s; doing k=4 of them sequentially can total ~48s and
        # blow past the tool timeout (tool_timeout_sec, e.g. 20s), which cut the
        # whole research call off and made the agent fall back to a stale memory
        # answer. Running them in parallel makes the wall-clock ~= a single
        # fetch, so all sources are actually read within the budget.
        top = list(enumerate(results[:k], 1))

        async def _get_page(url: str, raw: str = "") -> str:
            """Return the page text the search provider already sent (Tavily
            raw_content), else cached text, else fetch it (in a thread)."""
            if not url:
                return ""
            # Cache hits are re-checked against the CURRENT allowlist, so a
            # page cached while 'Allow all sites' was on is not served after.
            # check_url resolves DNS, so it runs in a thread, never on the loop.
            blocked = await loop.run_in_executor(
                None, check_url, url, self.cfg.assistant.allow_domains, self.cfg.assistant.allow_all_web)
            if blocked:
                return blocked
            # Already have the page text from the search provider: no refetch.
            # (Still checked against the allowlist above, like a fetch.)
            if raw.strip():
                return raw.strip()[:9000]
            if cached := self.cache.get(url, self.cfg.assistant.research_cache_ttl_min):
                return cached
            page = await loop.run_in_executor(
                None, fetch_text, url, BROWSER_USER_AGENT, self.cfg.assistant.allow_domains,
                9000, self.cfg.assistant.allow_all_web)
            if not is_error_text(page):
                self.cache.put(url, page)
            return page

        # Wait only until the deadline. Pages still loading then are dropped
        # (their search snippet is used instead); finished pages are kept.
        tasks = [asyncio.ensure_future(_get_page(r.get("url", ""), r.get("raw_content") or ""))
                 for _, r in top]
        remaining = max(0.5, deadline - loop.time())
        _done, pending = await asyncio.wait(tasks, timeout=remaining)
        for t in pending:
            t.cancel()
        pages = []
        for t in tasks:
            if t in pending:
                pages.append(None)  # timed out
            elif t.exception() is not None:
                pages.append(f"[Error fetching page: {t.exception()}]")
            else:
                pages.append(t.result())

        parts = []
        read_count = 0
        for (i, r), page in zip(top, pages):
            url = r.get("url", "")
            title = r.get("title", "") or url
            snippet = r.get("snippet", "") or ""
            if page is None:
                body = f"(page did not load in time) Search snippet: {snippet}"
                parts.append(f"[{i}] {title}\nURL: {url}\n{body}")
                continue
            page = page or ""
            if page.startswith("[Blocked") or page.startswith("[Error"):
                # Could not read the page; give the model the search snippet and
                # the status so it can still point the user there.
                body = f"(could not read page: {page}) Search snippet: {snippet}"
            elif page:
                body = extract_relevant(page, q)
                read_count += 1
            else:
                body = f"Search snippet: {snippet}"
            parts.append(f"[{i}] {title}\nURL: {url}\n{body}")
        header = (f"Research for: {q}\nRead {read_count} of {len(results[:k])} top "
                  f"results. Use these sources to answer. Do not write URLs or a sources "
                  f"list; the program adds the sources it read.\n")
        return header + "\n\n".join(parts)

    async def _fetch_url(self, a):
        if not self._web_enabled():
            return "Access disabled by configuration."
        url = str(a.get("url",""))
        # Re-check the allowlist even on a cache hit: the cache must not bypass it.
        # check_url resolves DNS, so it runs in a thread, never on the loop.
        blocked = await asyncio.get_event_loop().run_in_executor(
            None, check_url, url, self.cfg.assistant.allow_domains, self.cfg.assistant.allow_all_web)
        if blocked:
            return blocked
        if cached := self.cache.get(url):
            return cached
        text = await asyncio.get_event_loop().run_in_executor(None, fetch_text, url, BROWSER_USER_AGENT, self.cfg.assistant.allow_domains, 9000, self.cfg.assistant.allow_all_web)
        if not is_error_text(text):
            self.cache.put(url, text)
        return text

    async def _kb_add(self, a):
        text = str(a.get("text","")); source = str(a.get("source","tool"))
        n = await asyncio.get_event_loop().run_in_executor(None, self.kb.add_document, text, source)
        return f"Added {n} chunks."

    async def _kb_query(self, a):
        q, k = str(a.get("query","")), _clamp_k(a.get("k",3), 3)
        return await asyncio.get_event_loop().run_in_executor(None, self.kb.retrieve_context, q, k)

    async def _ingest_url(self, a):
        if not self._web_enabled():
            return "Access disabled by configuration."
        url = str(a.get("url",""))
        # _fetch_url checks the allowlist (cache hit or not) and caches only
        # good pages. A blocked/error result is reported, never stored in the KB.
        text = await self._fetch_url({"url": url})
        if is_error_text(text):
            return f"Could not ingest {url}: {text}"
        n = await asyncio.get_event_loop().run_in_executor(None, self.kb.add_document, text, url)
        return f"Ingested {n} chunks from {url}"

    async def _blocked(self, _a):
        return "Access disabled by configuration."

    async def _none(self, _a):
        return ""