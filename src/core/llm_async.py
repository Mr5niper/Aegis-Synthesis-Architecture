# src/core/llm_async.py
import asyncio, threading
from typing import AsyncGenerator, Optional, List
from pathlib import Path
from llama_cpp import Llama

class AsyncLocalLLM:
    def __init__(self, model_path: str, n_ctx: int, n_threads: int, n_gpu_layers: int = 0, verbose: bool = False):
        mp = Path(model_path)
        if not mp.exists():
            raise FileNotFoundError(f"Model not found at {mp}")
        self._llm = Llama(
            model_path=str(mp),
            n_ctx=n_ctx,
            n_threads=n_threads,
            n_gpu_layers=n_gpu_layers,
            use_mmap=True,
            verbose=verbose,
        )
        # Serialize access across all calls to this instance.
        # llama.cpp is NOT reentrant: only one inference may touch self._llm at a time.
        self._sem = asyncio.Semaphore(1)
        self.n_ctx = n_ctx  # Expose context window size

    async def unload(self):
        """Free the underlying llama.cpp model and its GPU/CPU memory.

        Used by ModelManager when swapping models so only the active model is
        resident (the active model then gets the whole card, allowing a larger
        context). We acquire the same semaphore that guards inference FIRST, so
        unload cannot run while a generation is mid-flight (llama.cpp is not
        reentrant; freeing under an active call would crash). Once acquired, we
        drop the reference and force a collection; llama_cpp frees the native
        model (and its VRAM) when the Llama object is destroyed. Idempotent:
        a second call is a no-op.
        """
        async with self._sem:
            if getattr(self, "_llm", None) is None:
                return
            self._llm = None
            import gc
            gc.collect()

    def is_loaded(self) -> bool:
        return getattr(self, "_llm", None) is not None

    # --- System-message support -------------------------------------------
    # Some chat formats silently drop the system message (llama-cpp's
    # "mistral-instruct" formatter) or reject it (Mistral v0.3's own GGUF
    # template). Then the system prompt, RAG and fetched web text would never
    # reach the model. Detect this once by rendering a probe through the same
    # formatter create_chat_completion uses, and if the system text does not
    # survive, fold it into the user turn instead.
    _SYS_PROBE = "AEGIS_SYSTEM_PROBE_7f3"

    def _chat_formatter(self):
        """The formatter create_chat_completion will use, or None if unknown."""
        from llama_cpp import llama_chat_format as lcf
        llm = self._llm
        if getattr(llm, "chat_handler", None) is not None:
            return None  # custom handler: cannot inspect it
        name = getattr(llm, "chat_format", None) or ""
        if name.startswith("chat_template."):
            key = ("tokenizer.chat_template" if name == "chat_template.default"
                   else "tokenizer." + name)
            tmpl = (llm.metadata or {}).get(key)
            if not tmpl:
                return None
            def tok_text(tid):
                return llm._model.token_get_text(tid) if tid != -1 else ""
            return lcf.Jinja2ChatFormatter(template=tmpl, eos_token=tok_text(llm.token_eos()),
                                           bos_token=tok_text(llm.token_bos()))
        return getattr(lcf, "format_" + name.replace("-", "_"), None)

    def _system_supported(self) -> bool:
        """True if the active chat format keeps a system message. Cached."""
        cached = getattr(self, "_sys_ok", None)
        if cached is not None:
            return cached
        ok = True
        try:
            fmt = self._chat_formatter()
            if fmt is not None:
                try:
                    r = fmt(messages=[{"role": "system", "content": self._SYS_PROBE},
                                      {"role": "user", "content": "hi"}])
                    ok = self._SYS_PROBE in r.prompt
                except Exception:
                    ok = False  # the template rejects a system role
            else:
                ok = getattr(self._llm, "chat_format", None) != "mistral-instruct"
        except Exception as e:
            print(f"[llm] system-message probe failed ({e!r}); assuming supported")
            ok = True
        self._sys_ok = ok
        print(f"[llm] chat format {getattr(self._llm, 'chat_format', None)!r}: "
              f"system message {'kept' if ok else 'NOT kept -> folding it into the user turn'}")
        return ok

    @staticmethod
    def _fold_system(messages: List[dict]) -> List[dict]:
        """Move the system message's content into the latest user turn (as
        Mistral's own template does), so a format without a system role still
        sees the instructions, RAG and web text next to the question."""
        if not messages or messages[0].get("role") != "system":
            return messages
        sys_c = (messages[0].get("content") or "").strip()
        rest = [dict(m) for m in messages[1:]]
        if not sys_c:
            return rest
        for m in reversed(rest):
            if m.get("role") == "user":
                m["content"] = f"{sys_c}\n\n---\n\n{m.get('content') or ''}"
                return rest
        return [{"role": "user", "content": sys_c}] + rest

    # --- Context budgeting -------------------------------------------------
    # llama.cpp does not trim prompts: a prompt >= n_ctx raises ValueError and
    # a prompt that leaves less than max_tokens silently cuts the answer short.
    # _fit_messages trims the messages so prompt + max_tokens fits in n_ctx.
    _CTX_MARGIN = 64        # template preamble (e.g. Llama 3 date lines) + slack
    _PER_MSG_TOKENS = 8     # chat-template role/header tokens per message
    _FIXED_TOKENS = 16      # BOS + assistant header priming the reply
    _TRUNC_NOTE = " [...trimmed to fit the context window]"
    _HISTORY_RESERVE = 512  # tokens kept free for recent turns when capping the system text

    def _count(self, text: str) -> int:
        return len(self._llm.tokenize(text.encode("utf-8"), add_bos=False, special=True))

    def _trim_to(self, text: str, max_tok: int) -> str:
        """Keep the first max_tok tokens of text (by real tokens, not chars)."""
        toks = self._llm.tokenize(text.encode("utf-8"), add_bos=False, special=True)
        if len(toks) <= max_tok:
            return text
        keep = max(0, max_tok - self._count(self._TRUNC_NOTE))
        head = self._llm.detokenize(toks[:keep]).decode("utf-8", errors="ignore")
        return head + self._TRUNC_NOTE

    def _fit_messages(self, messages: List[dict], max_tokens: int,
                      info: Optional[dict] = None) -> List[dict]:
        """Return a copy of messages whose prompt fits n_ctx - max_tokens - margin.

        Expects [system, *history, user] (build_answer_messages). Order:
          1. cap the system message (it carries the web/page text and RAG,
             appended last, so trimming its tail shrinks those first) so the
             user message and a small history reserve still fit (never below
             half the budget);
          2. drop the oldest history turns;
          3. shrink the system message further, down to what is left;
          4. last resort: trim the current user message.
        """
        msgs = [dict(m) for m in messages]
        if info is not None:
            info["dropped"] = 0  # history messages dropped from the front
        budget = int(self.n_ctx) - int(max_tokens or 0) - self._CTX_MARGIN
        if budget <= 0 or not msgs:
            return msgs
        sizes = [self._count(m.get("content") or "") + self._PER_MSG_TOKENS for m in msgs]
        total = lambda: sum(sizes) + self._FIXED_TOKENS
        before = total()
        if before <= budget:
            return msgs

        has_sys = msgs[0].get("role") == "system"
        if has_sys:  # 1. cap web text / RAG first
            cap = max(budget // 2, budget - sizes[-1] - self._HISTORY_RESERVE, 1)
            if sizes[0] > cap:
                msgs[0]["content"] = self._trim_to(msgs[0]["content"], cap - self._PER_MSG_TOKENS)
                sizes[0] = self._count(msgs[0]["content"]) + self._PER_MSG_TOKENS
        first_hist = 1 if has_sys else 0
        dropped = 0
        while total() > budget and len(msgs) - first_hist > 1:  # 2. oldest history
            msgs.pop(first_hist); sizes.pop(first_hist); dropped += 1
            # Keep history starting on a user turn: strict templates (Mistral)
            # reject a conversation that does not alternate user/assistant.
            while len(msgs) - first_hist > 1 and msgs[first_hist].get("role") == "assistant":
                msgs.pop(first_hist); sizes.pop(first_hist); dropped += 1
        if total() > budget and has_sys:  # 3. shrink system further
            room = budget - (total() - sizes[0]) - self._PER_MSG_TOKENS
            msgs[0]["content"] = self._trim_to(msgs[0]["content"], max(room, 0))
            sizes[0] = self._count(msgs[0]["content"]) + self._PER_MSG_TOKENS
        if total() > budget:  # 4. the user message itself is too long
            room = budget - (total() - sizes[-1]) - self._PER_MSG_TOKENS
            msgs[-1]["content"] = self._trim_to(msgs[-1]["content"], max(room, 0))
            sizes[-1] = self._count(msgs[-1]["content"]) + self._PER_MSG_TOKENS
        if info is not None:
            info["dropped"] = dropped
        print(f"[ctx] prompt ~{before} tok > budget {budget} (n_ctx {self.n_ctx}, "
              f"max_tokens {max_tokens}); dropped {dropped} history turn(s) -> ~{total()} tok")
        return msgs

    # generate_async also takes a prompt BUILDER: build(count, budget) -> str,
    # called here (in the worker thread, under the semaphore, since tokenize()
    # touches the model) so a raw prompt can be fitted to n_ctx by real tokens.
    fits_prompts = True

    def _generate_blocking(self, prompt, max_tokens: int, temperature: float = 0.6, top_p: float = 0.9, top_k: int = 40, repeat_penalty: float = 1.1, stop: Optional[List[str]] = None, grammar=None) -> str:
        # grammar: optional llama_cpp.LlamaGrammar that constrains the output
        # (e.g. to a JSON schema). None = unconstrained, as before.
        if callable(prompt):
            budget = int(self.n_ctx) - int(max_tokens or 0) - self._CTX_MARGIN
            prompt = prompt(lambda t: self._count(t) + 1, budget)  # +1: BOS
        stop = stop or ["\nUser:", "\nSystem:"]
        out = self._llm(
            prompt=prompt,
            max_tokens=max_tokens,
            temperature=temperature,
            top_p=top_p,
            top_k=top_k,
            repeat_penalty=repeat_penalty,
            stop=stop,
            echo=False,
            stream=False,
            grammar=grammar,
        )
        return out["choices"][0]["text"]

    async def generate_async(self, *args, **kwargs) -> str:
        return await self._locked(lambda: self._generate_blocking(*args, **kwargs))

    # --- P(search) for the web decision -----------------------------------
    # The decision prompt ends where the model writes its JSON. Evaluating it
    # plus '{"search":' and reading the next-token logits gives P(true) vs
    # P(false) in one forward pass, so the caller can use a tuned threshold
    # instead of the sampled answer. logprobs from create_completion need
    # logits_all=True (about 2 GB of logits at n_ctx 4096), so the logits are
    # read from the context directly. The query, when wanted, is a second
    # completion that reuses the evaluated prompt from the KV cache.
    _DECISION_PREFIX = '{"search":'

    def _prefix_eval(self, tokens) -> None:
        """Evaluate tokens, reusing the cached prefix (as Llama.generate does)."""
        llm = self._llm
        n = 0
        for a, b in zip(llm._input_ids, tokens[:-1]):
            if a != b:
                break
            n += 1
        llm.n_tokens = n
        llm.eval(tokens[n:])

    def _value_ids(self, word: str) -> set:
        """Token ids that can start `word` right after the prefix (with or
        without a leading space), for any tokenizer (Llama 3 BPE, Mistral SP)."""
        base = self._llm.tokenize(self._DECISION_PREFIX.encode("utf-8"), add_bos=False, special=True)
        ids = set()
        for w in (" " + word, word):
            t = self._llm.tokenize((self._DECISION_PREFIX + w).encode("utf-8"), add_bos=False, special=True)
            if t[:len(base)] == base and len(t) > len(base):
                ids.add(t[len(base)])
        return ids

    def _search_prob_blocking(self, prompt, want_query: bool = True, query_max_tokens: int = 48,
                              threshold: float = 0.5, fresh: bool = True) -> dict:
        import numpy as np
        if callable(prompt):   # a builder, fitted to n_ctx by real tokens (see _generate_blocking)
            budget = int(self.n_ctx) - int(query_max_tokens) - self._CTX_MARGIN
            prompt = prompt(lambda t: self._count(t) + 1, budget)
        llm = self._llm
        toks = llm.tokenize((prompt + self._DECISION_PREFIX).encode("utf-8"), add_bos=True, special=True)
        if len(toks) >= int(self.n_ctx):
            raise ValueError(f"Requested tokens ({len(toks)}) exceed context window of {self.n_ctx}")
        if fresh:   # no KV reuse: exactly repeatable (reuse drifted p_true by up to 0.05)
            llm.reset()
        self._prefix_eval(toks)
        logits = np.ctypeslib.as_array(llm._ctx.get_logits(), shape=(llm.n_vocab(),)).astype(np.float64)
        probs = np.exp(logits - logits.max())
        probs /= probs.sum()
        pt = float(sum(probs[i] for i in self._value_ids("true")))
        pf = float(sum(probs[i] for i in self._value_ids("false")))
        p_true = pt / (pt + pf) if pt + pf > 0 else 0.0
        query = ""
        if want_query and p_true >= threshold:
            out = llm(prompt=prompt + self._DECISION_PREFIX + ' true, "query": "',
                      max_tokens=query_max_tokens, temperature=0.0, top_p=1.0, top_k=1,
                      repeat_penalty=1.0, stop=['"', "\n"], echo=False, stream=False)
            query = out["choices"][0]["text"].strip()[:100]
        return {"p_true": p_true, "mass": pt + pf, "query": query, "prompt_tokens": len(toks)}

    async def search_prob_async(self, prompt, want_query: bool = True, query_max_tokens: int = 48,
                                threshold: float = 0.5, fresh: bool = True) -> dict:
        """{"p_true", "mass", "query", "prompt_tokens"} for the web decision.
        prompt: the decision prompt (ending where the JSON answer starts), or a
        builder like generate_async takes. mass = P(true)+P(false) before
        normalizing (low mass = the model wanted to write something else). The
        query is written only when p_true >= threshold. fresh=True (default)
        evaluates the whole prompt, so p_true is exactly repeatable and a
        threshold tuned offline means the same in the app; reusing the KV cache
        (fresh=False) is slightly faster but moved p_true by up to 0.05 with
        what ran before. Raises on errors, like generate_async, so the caller
        keeps its fallbacks."""
        return await self._locked(lambda: self._search_prob_blocking(
            prompt, want_query, query_max_tokens, threshold, fresh))

    async def _locked(self, fn):
        """Run fn in a worker thread while holding the model's semaphore."""
        async with self._sem:
            loop = asyncio.get_running_loop()
            fut = loop.run_in_executor(None, fn)
            # If the caller is cancelled (Stop button, proactive agents turned
            # off, shutdown), llama.cpp keeps running in its thread. Hold the
            # semaphore until that thread is done, or the next call (or a
            # model unload) would touch the non-reentrant model concurrently.
            cancelled = False
            while True:
                try:
                    result = await asyncio.shield(fut)
                    break
                except asyncio.CancelledError:
                    if fut.done():
                        raise
                    cancelled = True
            if cancelled:
                raise asyncio.CancelledError()
            return result

    async def _stream_tokens(
        self,
        run_stream,
        extract_token,
        cancel_event: Optional[asyncio.Event] = None,
    ) -> AsyncGenerator[str, None]:
        """Shared streaming machinery for both raw-completion and chat-
        completion generation. run_stream() must return the llama.cpp
        streaming iterator; extract_token(chunk) must return the token text
        (or empty string) for a chunk. All the disconnect/cancel/semaphore
        safety lives here so both callers share it identically.
        """
        async with self._sem:
            q: asyncio.Queue = asyncio.Queue(maxsize=100)
            end_sentinel = object()
            loop = asyncio.get_event_loop()
            internal_stop = threading.Event()

            async def _offer(item):
                try:
                    q.put_nowait(item)
                    return True
                except asyncio.QueueFull:
                    pass
                for _ in range(50):  # ~5s total (50 x 0.1s)
                    if internal_stop.is_set() or (cancel_event and cancel_event.is_set()):
                        return False
                    await asyncio.sleep(0.1)
                    try:
                        q.put_nowait(item)
                        return True
                    except asyncio.QueueFull:
                        continue
                return False

            def producer():
                try:
                    for chunk in run_stream():
                        if internal_stop.is_set() or (cancel_event and cancel_event.is_set()):
                            break
                        token = extract_token(chunk)
                        if not token:
                            continue
                        try:
                            fut = asyncio.run_coroutine_threadsafe(_offer(token), loop)
                            if not fut.result():
                                break
                        except Exception:
                            break
                except Exception as e:
                    # A failed generation (e.g. llama.cpp's "Requested tokens
                    # exceed context window" ValueError) used to be swallowed
                    # here, leaving an empty reply. Log it and tell the user.
                    import traceback
                    print(f"[llm] generation failed: {e!r}")
                    traceback.print_exc()
                    if "context window" in str(e):
                        msg = ("[Sorry, that request was too long for the model's context "
                               "window. Try a shorter message or start a new chat.]")
                    else:
                        msg = f"[Sorry, the model failed to generate a reply: {e}]"
                    try:
                        asyncio.run_coroutine_threadsafe(_offer(msg), loop).result(timeout=5)
                    except Exception:
                        pass
                finally:
                    try:
                        asyncio.run_coroutine_threadsafe(_offer(end_sentinel), loop).result(timeout=5)
                    except Exception:
                        pass

            # NOT a daemon thread: must be joined before releasing the
            # semaphore so a second caller cannot re-enter llama.cpp while this
            # worker is still mid-inference (non-reentrant -> corruption).
            producer_thread = threading.Thread(target=producer)
            producer_thread.start()

            try:
                while True:
                    item = await q.get()
                    if item is end_sentinel:
                        break
                    if cancel_event and cancel_event.is_set():
                        internal_stop.set()
                        while True:
                            tail = await q.get()
                            if tail is end_sentinel:
                                break
                        break
                    yield item
            except GeneratorExit:
                internal_stop.set()
                raise
            finally:
                internal_stop.set()
                await loop.run_in_executor(None, producer_thread.join)

    async def stream_async(
        self,
        prompt: str, max_tokens: int, temperature: float, top_p: float, top_k: int, repeat_penalty: float,
        stop: Optional[List[str]] = None, cancel_event: Optional[asyncio.Event] = None
    ) -> AsyncGenerator[str, None]:
        """Raw-completion streaming (used by the JSON router, where we need
        tight control over stop strings)."""
        stop_tokens = stop or ["\nUser:", "\nSystem:"]
        def run_stream():
            return self._llm(
                prompt=prompt, max_tokens=max_tokens, temperature=temperature,
                top_p=top_p, top_k=top_k, repeat_penalty=repeat_penalty,
                stop=stop_tokens, echo=False, stream=True,
            )
        def extract(chunk):
            return chunk["choices"][0]["text"]
        async for tok in self._stream_tokens(run_stream, extract, cancel_event):
            yield tok

    async def stream_chat_async(
        self,
        messages: List[dict], max_tokens: int, temperature: float = 0.6, top_p: float = 0.9,
        top_k: int = 40, repeat_penalty: float = 1.1,
        stop: Optional[List[str]] = None, cancel_event: Optional[asyncio.Event] = None,
        fit_info: Optional[dict] = None,
    ) -> AsyncGenerator[str, None]:
        """Chat-completion streaming. Uses the model's built-in chat template
        (Llama/Mistral special tokens) via create_chat_completion, so the model
        sees the exact format it was trained on and stops at its own end-of-turn
        token instead of running on into a fake transcript. This is the correct
        home for the final answer generation."""
        def run_stream():
            # Fit the prompt into n_ctx here, in the worker thread under the
            # semaphore, since tokenize() touches the (non-reentrant) model.
            fitted = self._fit_messages(messages, max_tokens, fit_info)
            # Fold AFTER fitting: the budget already counts the system text, and
            # folding first would put it in a history turn the fitter may drop.
            if not self._system_supported():
                fitted = self._fold_system(fitted)
            return self._llm.create_chat_completion(
                messages=fitted, max_tokens=max_tokens, temperature=temperature,
                top_p=top_p, top_k=top_k, repeat_penalty=repeat_penalty,
                stop=stop, stream=True,
            )
        def extract(chunk):
            # Chat streaming chunks carry the text in choices[0].delta.content
            # (absent on the role-priming first chunk and the final chunk).
            try:
                return chunk["choices"][0]["delta"].get("content", "") or ""
            except (KeyError, IndexError, AttributeError):
                return ""
        async for tok in self._stream_tokens(run_stream, extract, cancel_event):
            yield tok
