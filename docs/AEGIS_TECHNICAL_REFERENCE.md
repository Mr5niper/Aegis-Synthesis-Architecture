# Aegis Synthesis Architecture - Technical Reference Manual

**Version:** 1.5.0.0  
**Date:** December 2026  

---

## 1. Executive Summary

Aegis Synthesis Architecture (ASA) is a sovereign, local-first personal AI system that combines:

- Local LLM inference (GPU-accelerated via Vulkan, CPU fallback) with lazy, one-at-a-time model loading and switching
- Retrieval-augmented generation (RAG) with a local vector store
- Proactive agents (Sentinel/Curator) running asynchronously
- Secure end-to-end encrypted (E2EE) collaboration between Aegis instances, off by default, with signed, explicitly scoped consent
- Memory Inbox with user approval into a local CRDT fact graph (cross-device fact sync is disabled)
- Adaptive personalization (user profile, style adaptation) and ratings and corrections used at answer time
- A Gradio-based GUI and a headless/server mode
- Cross-platform packaging via PyInstaller

ASA is designed for privacy, reliability, and extensibility. It treats a single user's devices as a sovereign federation and optionally allows trusted inter-user collaboration sessions with verifiable consent tokens. Its architecture emphasizes: minimal dependencies, local storage via SQLite (WAL), robust async with cancellation, and clear operational controls and policies.

---

## 2. System Goals and Non-Goals

### Goals

- **Private by default**: local inference, local data, no third-party API required
- **Extensible**: tool registry, sandboxed code exec (opt-in), vector store, plugin-friendly
- **Safe and controlled**: policy gating (domain allowlist, quiet hours), explicit consent for collaboration, Memory Inbox approvals
- **Distributed**: secure peer-to-peer sessions with ephemeral session keys
- **Operationally friendly**: deterministic builds, health endpoints, offline packaging, WAL-hardened SQLite

### Non-Goals

- Cloud dependency or centralized service. The "Nexus" server is a relay that forwards only ciphertext; it keeps no data beyond which key owns each peer ID
- Full-blown multi-tenant SaaS. ASA's collaboration is explicitly consent-driven between trusted peers
- Perfect sandboxing/security for arbitrary code. The `code_exec` tool is best-effort and opt-in only

---

## 3. High-Level Capabilities

### Chat Assistant
- Local LLM with async token streaming, cancellation, and a web decision read from the model's probability of searching
- Model-judged web access: a master switch (off each session) gates all internet use; when it is on, a pasted URL or bare domain is fetched directly, and otherwise one model call decides whether a live lookup is needed and writes its own date-aware search query from the conversation; answers are grounded in fetched page text

### RAG System
- Lite SQLite vector store
- Ingest arbitrary text or URLs
- Semantic search with sentence-transformers

### Proactive Agents
- **Sentinel**: monitors clipboard/window title (if available) and suggests actions
- **Curator**: background knowledge suggestions and potential KB actions

### Collaboration
- Off by default; turned on, with the relay settings, from the top of the Contacts & Collaboration panel (`collab.*` in config.yaml). Changes apply live, with no restart
- Connects to the Nexus relay in the background and retries with backoff
- E2EE envelopes through the relay, which Aegis can host itself (`collab.host_relay`) or which runs standalone; the relay authenticates each peer ID by key
- Signed consent tokens with an explicit scope; ephemeral session keys
- Peer "ask" (the recipient answers with its own agent, isolated from its owner's data) and scoped tasks (`kb_query`, `fetch_url`, `search_web`)

### Memory
- Conversation history (SQLite), fitted to the context window, with a rolling summary of older turns and pinned facts the user stated, maintained in the background only while the user is idle
- CRDT LWW memory graph of approved facts (local only)
- Memory Inbox requiring user approval, with an audit log

### Personalization
- UserProfile to adjust prompt style
- StyleAdapter learns communication patterns (reply length, formality, code interest) from the last 200 messages, saved after every message; can be turned off or reset
- FeedbackStore keeps Good/Bad ratings and corrections and feeds those on similar questions into the answer (5.1.4); corrections can be exported as JSONL for external fine-tuning

### UI
- Gradio web app with chat, suggestions, model switcher (dropdown reflects the active model; no status box), an in-app Web Access panel that saves automatically, memory inbox, consent panel, Feedback & Learning panel, identity panel, contacts/collaboration panel, and a blue light/dark theme
- Windows executable opens in its own window (pywebview + Microsoft Edge WebView2), falling back to a console plus the browser
- Headless/server mode for non-interactive nodes

### Build and Ops
- PyInstaller packaging (no console; output in `data/logs/aegis.log` when windowed)
- Health endpoint for the Nexus relay
- Config validation and optional-dependency checks at startup
- WAL + busy_timeout for all SQLite stores

---

## 4. Architecture Overview

### 4.1 Layers and Key Modules

#### Core (`src/core`)
- `config.py`: Pydantic-driven configuration (models, assistant behavior, paths)
- `llm_async.py`: Async wrapper around llama-cpp for the blocking API with a semaphore to avoid concurrency issues, providing generate (with an optional grammar) and stream; fits every chat prompt into the context window (see 5.1.2), folds the system message into the user turn for chat formats that drop it (Mistral), and also provides `unload()` (frees the model and its GPU/CPU memory after any in-flight inference) and `is_loaded()`
- `model_manager.py`: Lazy, one-at-a-time model management. Holds model builders (not prebuilt instances) and keeps only the active model resident; builds it on first use and unloads it on switch. `get_active()` and `switch_model()` are async and serialized by a single swap lock so a switch cannot free a model a caller is about to use.
- `policy.py`: Rate limiting, quiet hours, web domain allowlist
- `prompt.py`/`schemas.py`: The chat message builder (`build_answer_messages`) and pydantic schemas for tool-calls, events
- `validate.py`: Configuration validation checks
- `user_profile.py`: Personal preferences used in prompt augmentation

#### Agent (`src/agent`)
- `react_async.py`: Chat orchestrator. Detects a URL or bare domain in the message, otherwise makes one web decision (search yes/no from the model's probability, plus the query), runs the direct fetch or the research tool, and streams the grounded answer. Also owns conversation memory: budgeted history, the rolling summary, pinned user facts, and the idle-only background memory round. Optional Memory Inbox distillation.

#### Memory (`src/memory`)
- `vector_store.py`: SQLite + sentence-transformers embeddings; compact RAG with normalized cosine similarity
- `conversation_store.py`: SQLite conversation storage: chat turns (with the web text each turn used), the per-session rolling summary, and the per-session pinned user facts
- `graph_crdt.py`: LWW CRDT representing user facts, with SQLite persistence and application of CRDT ops
- `inbox.py`: Memory Inbox pending approvals (SQLite)

#### Tools (`src/tools`)
- `registry_async.py`: Tool registry including now, calc (safe eval), search_web, research_web (search plus concurrent page reads into one source-numbered digest, returning partial results at its deadline), fetch_url, kb_add, kb_query, ingest_url, code_exec (opt-in)
- `sandbox.py`: Best-effort Python sandbox (isolated process, posix resource limits if available)
- `session_tools.py`: Session-sharing helpers (kept minimal)

#### Internet (`src/internet`)
- `search.py`: web search with a selectable provider (Tavily or DuckDuckGo); Tavily is the default and runs keyless (no API key), with an optional key for higher limits, and returns each result's page text (`include_raw_content`) so research needs no second fetch. DuckDuckGo uses the `ddgs` package, trying the `duckduckgo` backend and then `auto` (ddgs metasearch across other public engines)
- `fetch.py`: HTML fetch and main-content extraction. `check_url` blocks non-http(s) schemes, local/private addresses and hosts outside the allowlist; redirects are followed by hand (at most 5) and every hop is re-checked. Pages are read with a browser User-Agent (Wikipedia and Wikimedia hosts get `Aegis/<version> (local assistant)` instead, with no contact details), the text encoding is detected when the server sends no charset, and the main text is extracted with trafilatura (BeautifulSoup whole-page fallback). `extract_relevant` keeps the best-matching passages of a page for the research digest
- `cache.py`: SQLite-based page cache (WAL enabled) with a per-lookup TTL; blocked or error results are never cached

#### Mesh (`src/mesh`)
- `p2p.py`: WebSocket client to the relay. Background connect loop with backoff; answers the relay's key challenge; E2EE envelopes (NaCl Box). A trusted contact's encryption key is derived from its stored verify key, never taken from a relay announcement, and envelopes claiming a trusted ID with another key are dropped. Relay control messages are honored only from the relay itself. Each handler runs as its own task (at most 32 in flight); frames are capped at 256 KiB
- `session.py`: Collaboration sessions: invites with consent tokens, ephemeral keys, per-session encrypted messages with a sequence number (replays dropped), remembered invite IDs (replayed invites ignored), maintenance of stale and expired sessions
- `protocol_kairos.py`: High-level wrapper for inviting a trusted contact
- `runtime.py`: MeshRuntime starts and stops the mesh with the GUI server (FastAPI lifespan on Gradio's event loop, the loop chat turns use) or in headless mode; RelayThread hosts the relay in-process (uvicorn on its own thread). `update_collab_settings` validates and saves the panel's settings, then `apply()` brings the running relay and connection in line under a lock: turning collaboration off stops the connection and ends every session; changing the relay address or who can reach the relay restarts what changed; a relay that does not stop is reported in the status

#### Proactive (`src/proactive`)
- `sentinel.py`: Clipboard/window monitor with suggestions; holds the model manager and fetches the active model at call time
- `curator.py`: Background suggestions over the knowledge graph; also holds the model manager and fetches the active model at call time
- `controller.py`: ProactiveController starts and stops both agents live on the GUI server loop, at most one task each; honours `AEGIS_PROACTIVE=0`

#### Secure (`src/secure`)
- `crypto.py`: Key generation, ed25519curve25519 conversion, basic b64 helpers, fingerprints; `load_or_create_identity` keeps the peer ID in `data/keys/peer_id.txt` so it and its keys are the same on every launch; `curve_pub_b64_from_verify_b64` derives a contact's encryption key from its verify key
- `consent.py`: Consent token (versioned, signed, scope, exp) with verify/allows functions; `allows` requires the tool (or `ask`) to be listed in `scope.tools`, so an empty list allows nothing
- `contacts.py`: SQLite contact storage with status and verify key; a contact whose key changes goes back to pending

#### Services (`src/services`)
- `session_exec.py`: Runs a peer's tasks within the approved scope, only on the consent recipient, one at a time with at most 2 waiting; `consent_for` returns a session's consent only when this node is its recipient and it has not expired; dispatches `ask` to PeerAskService and records traffic in PeerLog
- `peer_ask.py`: PeerAskService answers a peer's question with an isolated agent turn (see 5.3) and sends asks; PeerLog keeps the session log the UI shows
- `sync.py`: CRDT op broadcast/apply. Not used: fact sync is disabled (nothing creates SyncService and the relay does not forward `crdt_ops`)

#### UI (`src/ui`)
- `gui.py`: Gradio app with chat, ratings, model switch, suggestions, inbox approvals, identity panel, contacts & collaboration, Feedback & Learning
- `assistant_panel.py`: Assistant settings (system prompt with Reset to default, web lookup time limit, page reuse times, Suggest facts about me for the Memory Inbox, Use my profile, Proactive suggestions with quiet hours and rate) and the read-only Advanced (restart required) section (models, data paths, embedding model, code execution status, GUI address from `AEGIS_GUI_PORT`)
- `feedback_panel.py`: Feedback & Learning (Use my feedback in answers, similarity slider, Style learning, saved counts, corrections with delete, Reset style, Export for fine-tuning)
- `collab_settings_panel.py`: collaboration settings at the top of Contacts & Collaboration (Enable collaboration, Host the relay on this PC, Relay address, Who can reach my relay, Save and apply) and the Collaboration status line
- `contacts_panel.py`: Contacts (status, fingerprints), incoming collaboration requests with Approve/Decline, invitations
- `peer_ask_panel.py`: Ask peer box and the collaboration session log
- `identity_panel.py`: Display peer ID, verify key base64 and fingerprint for TOFU
- `desktop.py`: the exe's own window. `setup_stdio` (sends output to `data/logs/aegis.log` when there is no console), `webview2_available` (registry check, done before importing pywebview, which would otherwise fall back to the Internet Explorer engine), `use_window`, `hold_instance` (per-port mutex), `run_window` (splash, link guard, close handling), `attach_console` (the console + browser fallback)
- `consent.py`: ConsentBroker holding pending requests (peer, alias, fingerprint, scope, deadline) until Approve/Decline or timeout

#### Utils (`src/utils`)
- `download.py`: First-run model download with optional SHA256 validation
- `db.py`: SQLite pragmas for WAL/synchronous/busy_timeout
- `hardware.py`: Runtime hardware detection (CPU threads, RAM, GPU vendor and VRAM) and per-model parameter planning (n_threads, n_ctx, n_gpu_layers). Sizes context from VRAM on a GPU build and from RAM on a CPU build, treats config ctx_size as a floor, caps at the model trained maximum, and prints `[hardware]` and `[ctx]` lines at startup.

#### Entry Points
- `aegis_launcher.py`: the executable's entry point; calls `desktop.setup_stdio()` before importing the app, then `main_gui.main()`
- `main_gui.py`: chooses the desktop window or console + browser (`main`); GUI orchestration; lazy model registration; config validation; shutdown hooks; background tasks; UI launch; async model switching (unload/lazy-load)
- `main_headless.py`: Headless node; always connects to the relay; declines every invite (no one to approve) and does not answer asks
- `nexus_server.py`: WebSocket relay: key-challenge authentication of peer IDs, ID-to-key bindings persisted to a JSON state file, forwarding of `kairos_*` messages only, 256 KiB frames, per-connection rate limit, health endpoint

### 4.2 Data Plane vs Control Plane

**Data Plane:**
- LLM prompts/responses
- Embedding computation
- Tool execution
- RAG context retrieval
- CRDT state (local)

**Control Plane:**
- Configuration
- Policy gating
- Model switching
- Consent flow
- Session management
- UI events
- Shutdown and lifecycle

---

## 5. Protocols and Data Flows

### 5.1 Local Chat Flow

The chat flow is a fixed pipeline in `react_async.ReActAgent.run`. The program, not the model, decides which step runs; the model is asked only to make the web decision and to write the answer.

1. User enters a message in the UI.
2. The system prompt is built from today's date line, the assistant system prompt, the user profile and the style adaptation; feedback on similar questions (5.1.4) is appended last.
3. Conversation memory is loaded: the last 40 stored turns (assistant text cleaned of consent and "could not reach the web" notes), the session's rolling summary, and its pinned user facts (see 5.1.3).
4. If web access is off (`allow_web_search` false), the message is answered locally in one generation (step 7, without RAG).
5. If web access is on:
   - A message containing an `http(s)://` URL, or a bare domain such as `espn.com` or `www.x.org/page`, goes straight to a direct fetch of that page (still subject to step 6); no decision call is made. Only well-known TLDs written in lowercase count as bare domains.
   - Otherwise one decision prompt asks for `{"search": true|false, "query": "..."}`. The program evaluates it plus `{"search":` once and reads P(true) against P(false) from the next-token logits (`AsyncLocalLLM.search_prob_async`, KV cache reset first so the value is repeatable); a search runs when P(true) >= 0.25 (`ReActAgent._SEARCH_P`), and the query is then completed after `{"search": true, "query": "`. A model object without `search_prob_async` uses the older grammar-constrained call. The decision covers whether a live search would help, and the search query the model wrote from the recent turns and the summary (resolving "it" or "the last game", and adding the current year to current questions). A request to search, check, verify or try again online without a subject is resolved to the latest question in the recent turns that needed current facts; with none, there is no search. The recent turns (each capped at 700 characters), the summary (1000) and the latest message (6000, keeping its start and end) are marked as quoted conversation, not instructions; the caps are tightened in steps until the prompt fits the context by real tokens, and a clipped prompt is logged. The query is capped at 100 characters. In the older grammar path the call is capped at 128 tokens; if its output is cut off mid-query, the `search` value (which comes first) is kept; an error or otherwise unparseable output means no search; an empty or over-long query falls back to the raw message. If the model says no but the message asks for the latest, current, newest or stable version or release of something, the program overrides it to yes.
6. If the web would help:
   - RAG context (top 3 knowledge-base chunks) and up to 8 personal facts from the memory graph are added.
   - With "Allow all sites" on, or after the user has consented this session, the lookup runs (5.1.1).
   - With "Allow all sites" off and no consent yet, the message is answered locally and the one-time consent question is appended. A "yes" on the next turn runs the lookup for the original question.
   - If the web would not help, the message is answered locally as in step 4.
7. The answer is streamed from a chat-format message list: one system message (instructions, pinned facts, "Conversation so far:" summary, RAG context, then the fetched web text, or a no-live-results instruction when there is none) followed by the history turns and the user message. On lookup turns the program appends the "Sources:" list of pages actually read. The prompt is fitted to the context window first (5.1.2). The turn is stored with the web text it used, a background memory round may be scheduled (5.1.3), and, on turns that ran a lookup, facts may be distilled into the Memory Inbox when `distill_facts` is on.

### 5.1.1 Web Access and Search

Web access is governed by a master switch (`allow_web_search`) that is forced off at every startup regardless of `config.yaml` and is session only, so the assistant is isolated-first on each run. While it is off the orchestrator runs no web decision, resumes no consent, and calls no web tool; the web tools also refuse on their own.

- **Direct fetch (URL or bare domain):** `fetch_url` reads the page and the first 6000 characters of its extracted text are given to the model. A bare domain is fetched as `https://<domain>`.
- **Search:** `research_web` searches with the selected provider for the model-written query, then reads the top 4 results concurrently and returns a numbered digest (title, URL and the best-matching passages of each page). Tavily already returns each result's page text, so those pages are not fetched again; DuckDuckGo results are fetched. The digest is built within a deadline just inside `tool_timeout_sec`: pages still loading at the deadline are cancelled and listed with their search snippet ("page did not load in time"), so the pages that did load are kept instead of the whole call timing out.
- **Safety checks (every fetch, every redirect hop, every cache hit, and Tavily page text):** only `http`/`https`; never a local or private address (loopback, private, link-local, reserved, multicast, unspecified, or `localhost`, checked on the resolved IPs); and, with "Allow all sites" off, only hosts that exactly match an allowlist entry or are its subdomains (`evilwikipedia.org` does not pass for `wikipedia.org`; ports are ignored). Redirects are followed by hand, at most 5. DNS lookups for these checks run in a worker thread, not on the event loop.
- **Page text:** trafilatura extracts the main content (menus, banners and related-link lists dropped), with a BeautifulSoup whole-page fallback. When the server sends no charset, the encoding is detected from the bytes. Requests use a browser User-Agent, except Wikipedia and Wikimedia hosts, which get the identifying `Aegis/<version> (local assistant)` as their policy asks (no URL or contact details).
- **Cache:** fetched pages are cached in `web_cache_db`. `fetch_url`/`ingest_url` reuse a page for `web_cache_ttl_min` (default 720 minutes); `research_web` uses the shorter `research_cache_ttl_min` (default 60). Blocked and error results are never cached.
- **Grounding:** the fetched content is placed in the system message as material the model just retrieved, so it answers from it rather than claiming it cannot reach the internet. A failed, empty or blocked lookup falls back to a local answer with an honest note.
- **Sources:** the model is told not to write URLs or a source list. The program appends a "Sources:" list of the pages whose text was actually read this turn (the fetched page, or the research results that were read, at most 5; results listed only with a snippet or an error are left out), and any URL the model writes in the answer that is not one of those pages is removed while streaming.
- **Web capability:** when web access is on and the decision call found no search needed, the reply is told web access is on, that the program searches when a message needs it but ran no search for this one, never to say it is offline, that it is searching now or that it has looked anything up, to say it has not looked up current information (rather than give it from memory) and offer to, and to ask what to look up when the user asks whether it can get online or wants an unspecified lookup; it still must not guess changing figures or name a source. When web access is off, it is told it cannot look anything up and that the user can turn it on in the Web Access panel, including when asked whether it can get online.
- **No web results:** when a reply has no fresh web text this turn for another reason (before consent, or a failed lookup), the model is told it has no live results ("apart from the earlier web content above" when an earlier page is offered again): for anything that changes over time it should say it cannot check live information right now rather than give a figure or date, and never name a website or source as where its answer came from (other than an earlier page it was given).
- **Follow-ups:** when a turn fetches nothing new, web text saved with one of the last 3 turns is offered again (up to 2500 characters, the passages that best match the new message), so a follow-up about the same page needs no new lookup.
- **Consent:** with "Allow all sites" off, the assistant asks once per session before its first search, naming the provider. For DuckDuckGo it says the search words go to DuckDuckGo or, when DuckDuckGo is busy, to other public search engines.

### 5.1.2 Context Budgeting

Every chat prompt is fitted to the model's context window before generation (`AsyncLocalLLM._fit_messages`). The budget is `n_ctx - max_tokens - 64`, counted with the model's real tokenizer. When the prompt is over budget:

1. The system message (which carries the web text, RAG and the feedback block last, so they are trimmed first) is capped at the larger of half the budget or what leaves room for the user message plus 512 tokens of history.
2. The oldest history turns are dropped, keeping the history starting on a user turn.
3. The system message is shrunk further if still needed.
4. As a last resort the user message itself is trimmed.

The number of dropped history messages is passed to conversation memory (5.1.3). If generation still fails with a context-window error, the user sees "[Sorry, that request was too long for the model's context window. Try a shorter message or start a new chat.]" instead of an empty reply.

For chat formats that drop or reject a system message (Mistral 7B v0.3), this is detected once per model by rendering a probe through the same chat formatter, and the system message is then folded into the latest user turn, separated by `---`, so the instructions, RAG and web text still reach the model.

### 5.1.3 Conversation Memory

- **Budgeted history:** up to 40 recent turns are offered; the context fitter keeps the newest that fit.
- **Rolling summary:** turns the fitter drops are folded into a per-session summary (at most 10 short bullets) that goes back into the system message as "Conversation so far:" and is also given to the web decision call. Bullets containing a URL or number that is not in the source text are discarded.
- **Pinned facts:** facts the user stated (names, people, numbers, dates, decisions, preferences) are extracted from the dropped turns' user messages as `key: value` lines and shown in the system message under "Facts the user told you earlier (if a newer message says otherwise, the newer message wins):". A fact is kept only if its numbers and at least one of its words appear in the user's own messages; a newer value for the same key replaces the old one; at most 15 facts are kept per session.
- **Idle-only background step:** this work runs after the reply, in the background. It waits for 3 seconds of quiet, then alternates fact and summary batches until nothing is pending. Before every model call it checks for a new user message and stops if there is one (a call already running finishes); the rest stays pending, tracked by stored row marks, and is picked up at the next quiet moment. The user's next reply never waits for it.

These are separate from the consent-based Memory Inbox (5.4): pinned facts and the summary are conversation context and are not committed to the memory graph.

### 5.1.4 Feedback at Answer Time

Ratings from the chat (Good, Bad, Needs Correction with the corrected text) are stored by `src/learning/feedback_store.py` in `feedback.db` next to the conversation DB, with an embedding of the question made by the knowledge base's sentence-transformers model (no second model is loaded). Rating the same answer again (same session, question and answer) replaces the earlier row. On first start, the old `data/training/corrections.jsonl` is imported once (the file is left in place).

When `assistant.use_feedback` is on, every answer path (the fast path for simple messages, the local answer, and the web answer from research or a direct fetch) first calls `find_similar`: cosine similarity between the new question and the stored questions, at or above `assistant.feedback_min_similarity` (default 0.75, settable 0.5-0.95). It takes, best first, up to 2 corrections, 1 bad-rated answer (skipped if a picked correction already covers that answer) and 1 good-rated answer. `prompt_block` turns them into instructions (follow the correction; do not repeat the bad answer; use the good answer as a guide to style and detail, not as facts), keeps whole entries only, and is capped at 15% of the context window (at most 2400 characters). The block goes at the end of the system message, so the context fitter (5.1.2) trims it first. The lookup takes about 8 ms. Peer asks (5.3) and headless mode do not use feedback.

`StyleAdapter` (`assistant.style_learning`) records each user message's length, formality words and code requests (the last 200 samples; counters cover all messages), saves atomically as UTF-8 after every message to `data/user_data/style_patterns.json`, and after 5 messages adds a short style note to the system prompt (brief or detailed, formal or casual, prefers code examples). When off it records nothing and adds nothing.

### 5.2 Proactive Agents

**Sentinel:**
- Polls clipboard/window title (if available)
- Generates a single actionable suggestion with a minimal prompt
- Emits to EventBus and UI

**Curator:**
- Periodically examines memory graph facts
- Suggests a single next action or idea
- Emits to EventBus and UI

Both run on the GUI server's event loop, under `ProactiveController`: started with the server when `assistant.proactive_enabled` is on, started or stopped live by Proactive suggestions in Assistant settings (at most one task per agent; turning off cancels them and clears `policy.proactive_enabled`), cancelled at shutdown, and never started while `AEGIS_PROACTIVE` is `0`. The GUI subscribes to the `suggestions` topic once, before the agents start (at server start, or when the panel turns them on; the event bus keeps no history), and shows the last 15 in the Proactive Feed through a 2 s timer that is active only while the agents run (a page loaded after turning them on shows the feed). When on, Sentinel reads your clipboard (the first 500 characters) and the title of the active window every 3 seconds and sends them to the local model only, never to peers or the web; anything you copy, a password too, goes into that local prompt. Both agents use the chat model, so a chat can wait behind them, and they may load the model before you chat. Quiet hours and suggestions per minute are copied into the policy when saved.

### 5.3 Collaboration Session (Kairos)

**Precondition:** collaboration is on (`collab.collab_enabled`) on both sides, both are connected to the same relay, and each owner has the other as a TRUSTED contact (verify key entered and its fingerprint confirmed out-of-band).

**Relay connection:** the client connects to `<nexus_url>/ws/<peer_id>`. The relay sends `{"type":"challenge","nonce"}`; the client answers `{"type":"auth","verify_key","sig"}`, an Ed25519 signature over `aegis-relay-auth:<peer_id>:<nonce>`, within 10 s. The first key that proves an ID owns it (recorded in the state file, at most 1000 IDs); a later connection for that ID with another key gets `auth_failed` and close code 4003, and the connected peer is left alone. Unauthenticated sockets are never listed or routed to. Between peers the relay forwards only `kairos_*` messages, adds `from`, drops frames over 256 KiB, and rate-limits each connection (20 frames/s, burst 60).

**Flow:**
1. Invite (`kairos_invite`, encrypted to the recipient's static Curve25519 key derived from its verify key): a ConsentToken `{version, session_id, initiator_id, recipient_id, scope, context_hash, exp, _sig}` signed with the initiator's Ed25519 key (`exp` = now + 600 s; `context_hash` is the SHA-256 of the "Redacted Context" text), plus an ephemeral public key.
2. The recipient checks that the sender is a trusted contact, the signature is valid and unexpired, the token's `session_id`, `initiator_id` and `recipient_id` match this invite, its sender and itself, the scope is valid (`tools` a list of names from `ask`, `kb_query`, `fetch_url`, `search_web`; `args` optional with only an integer `max_k` >= 0; nothing else), the expiry is at most 15 minutes (plus 60 s clock skew) ahead, and the session ID is not in use or already seen (replayed invites are ignored until the token expires). An invite failing these checks is rejected without prompting the owner. It then asks its owner (ConsentBroker, 120 s; no answer = decline). The initiator waits up to 150 s.
3. Accept (`kairos_accept`, with the recipient's ephemeral key) or reject (`kairos_reject`), each accepted only from the token's recipient. Both sides build the session Box from the ephemeral keys.
4. Session messages (`kairos_session_msg`): the inner JSON is encrypted with the session Box; the envelope payload carries `session_id` and a per-sender `seq`, and a message whose `seq` is not higher than the last one accepted is dropped. Only the session's peer may use the session.
   - task: `{"type":"task","task_id":"t-<8hex>","tool":str,"args":{}}`
     result: `{"type":"result","task_id","tool","result":str}` or `{...,"error":str}`; errors: `not allowed by consent scope`, `consent expired`, `tool not allowed`, `not available`, `busy, try again later`
   - ask: `{"type":"ask","ask_id":"a-<8hex>","question":str}` (at most 2000 characters)
     answer: `{"type":"answer","ask_id","answer":str}` (at most 4000 characters) or `{"type":"answer","ask_id","error":str}`; errors: `not allowed by consent scope`, `empty question`, `question too long`, `busy, try again later`, `timed out`, `answer error: <type>`
5. Rules on the receiving side: only the consent RECIPIENT runs tasks or answers asks (the initiator approved nothing and ignores them); the consent must be unexpired; each tool, and `ask`, must be listed in `scope.tools` (empty = nothing); peer tools are at most `kb_query`, `fetch_url`, `search_web`; `k` must be a whole number from 1 to `scope.args.max_k` (5 when no `max_k` is set), and the limit is used when `k` is omitted; the tools also clamp `k` to 1..20. Tasks run one at a time with at most 2 waiting.
6. Ask handling (`src/services/peer_ask.py`): one ReActAgent turn in a separate ConversationMemory (`peer_sessions.db` next to the conversation DB, session `peer:<session_id>`), with no user profile, style model, personal-facts graph or fact distillation, and a system-prompt note that the question comes from a collaborator. The knowledge base is used only with `kb_query` in scope. The web is used only when the owner's Web Access allows it AND the scope lists `search_web` (search) or `fetch_url` (a page named in the question); a peer's "yes" never grants web consent, and with "Allow all sites" off the answer says web lookups need the owner's approval. One ask at a time with at most 2 waiting, 240 s timeout; the answer runs in its own task so the mesh keeps reading.
7. Initiator side: PeerLog records sent asks and tasks and received answers and results (a send that fails is reported as not sent); the Contacts & Collaboration panel shows it and refreshes every 3 s.
8. Closure: sessions are dropped by maintenance after 30 minutes or when the consent expires; ephemeral keys are discarded.

### 5.4 Memory Inbox and CRDT

- Distilled facts from chat are not auto-committed
- User approves via Inbox UI; on approval the relation is upserted in the local LWW CRDT and appended to the audit JSONL
- Facts are not synchronized to other devices or peers: the CRDT op broadcast is disabled (no SyncService is created, and the relay does not forward `crdt_ops`)

---

## 6. Security Model

- **Local-first**: no third-party LLM APIs required
- **Collaboration off by default**: nothing goes online unless Enable collaboration (`collab.collab_enabled`) is on
- **E2EE**: The Nexus relay sees only ciphertext and metadata (which peer IDs are connected, message sizes and timing)
- **Relay authentication**: a peer ID must be proven with its Ed25519 key, and stays bound to the first key that proved it; the relay forwards only `kairos_*` messages, caps frames at 256 KiB and rate-limits each connection. Sessions do not depend on the relay being honest: they are protected by the signed consent token, keys derived from trusted verify keys, and ephemeral session keys
- **Consent Tokens**: Signed by Ed25519 key; explicit scope and expiry; bound to session, initiator and recipient; verified on receipt; replayed invites and session messages are dropped
- **Peer requests**: run only on the consent recipient, within the listed scope, one at a time with a short queue; a peer's ask never sees the owner's chats, profile, style or personal facts, and uses the knowledge base and web only as the scope and the owner's Web Access allow
- **Ephemeral Session Keys**: Curve25519; session-scoped; only valid for session lifetime
- **Tool Policies**:
  - Domain allowlist for web fetching (exact host or subdomain), no fetching of local or private addresses, and both checks repeated on every redirect hop and cache hit
  - Timeouts for tools to avoid hangs
  - Safe eval for calc; code_exec disabled by default (requires `allow_code_exec: true` + env `AEGIS_ENABLE_CODE_EXEC=1`)
- **Privacy**:
  - Memory Inbox ensures no automatic personal fact commits
  - UserProfile/Style patterns stored locally in `data/user_data`; ratings and corrections in `data/conversations/feedback.db`, never sent to peers

---

## 7. Storage and Schema

### 7.1 SQLite Configuration

- WAL mode enabled; synchronous NORMAL; busy_timeout=5000ms across all stores to reduce "database is locked" issues
- **DB files:**
  - `conversations`: stores session chat turns and the web text each turn used (`conversations` table), the per-session rolling summary (`conversation_summaries`: summary, last summarized row, and `facts_last_row_id`, the last row scanned for facts, added to older databases automatically by `ALTER TABLE` at startup), and the pinned facts (`user_facts`: session, key, value, updated; at most 15 per session)
  - `knowledge_base_db`: vector store (docs table with text and float32 embedding blobs)
  - `memory_graph_db`: relations table with key (src|rel|dst), ts
  - `inbox_db`: pending facts for approval
  - `web_cache_db`: url -> extracted page text; the TTL is chosen per lookup (`web_cache_ttl_min` for fetch_url/ingest_url, `research_cache_ttl_min` for research_web); blocked or error results are never stored
  - `contacts_db`: verify keys and trust status
  - `peer_sessions.db` (next to the conversation DB): questions peers asked and the answers given, same schema as the conversations DB, one session per collaboration session (`peer:<session_id>`)
  - `data/keys/peer_id.txt`: this instance's peer ID; `data/relay_owners.json`: the hosted relay's peer ID to key bindings

### 7.2 Vector Store

- Embeddings by sentence-transformers (all-MiniLM-L6-v2)
- Cosine similarity via dot product on normalized embeddings
- Single-table docs schema with BLOB embeddings and indexes by source

### 7.3 CRDT

- LWWGraph where each relation is keyed by `(src|rel|dst)` and tagged with a timestamp `ts`
- **Ops:**
  - `upsert_relation {op, src, rel, dst, ts}`; accept op iff `ts >= existing ts`

---

## 8. Model Management and Rationale

- **llama-cpp-python** for local inference:
  - The Windows build is compiled against the Vulkan backend, so one executable uses whatever GPU is present (AMD, NVIDIA, or Intel) and falls back to CPU when none is usable. GPU offload is automatic (`n_gpu_layers`: 0 in config means auto, offloading all layers when a usable GPU is detected). A CPU-only fallback build is also available.
  - Async wrapper ensures semaphore-guarded access to prevent concurrency-related issues
- **Lazy, one-at-a-time Model Manager:**
  - Register "default" and "large" or more; actively switchable in UI
  - Only the ACTIVE model is resident. The manager holds builders and constructs the active model on first use, unloading the previous one on switch, so the active model gets the whole GPU and can run a larger context. Switching costs a few seconds to load the new model.
  - `get_active()` and `switch_model()` are async and serialized by a swap lock; `AsyncLocalLLM.unload()` waits for any in-flight inference before freeing the model. Background agents fetch the active model from the manager at call time rather than caching an instance (there is no `set_llm`).
  - Context length is chosen at startup by `hardware.plan_model_params`: from VRAM on a GPU build (where the KV cache lives) and from RAM on a CPU build, with config ctx_size as a floor and the model trained maximum as a cap. If a GPU is present but VRAM cannot be read, a safe fixed ceiling is used instead of RAM.

**Why this approach:**
- Keeps footprint manageable; only one model resident, so the active model gets the full device
- Gives engineers control over tradeoffs: RAM vs speed vs accuracy
- Avoids dependency on networked inference

---

## 9. Build, Packaging, and Deployment

### 9.1 Developer Setup

- Python 3.13+ recommended
- Create and activate virtualenv; `pip install -r requirements.txt`
- Optional OS-specific deps (commented in requirements.txt) if you need active window titles on Windows/macOS

### 9.2 Running Locally

**Nexus relay (only for collaboration):**
```bash
python -m src.nexus_server --host 127.0.0.1 --port 7861 --state data/relay_owners.json
```
- Started with the uvicorn CLI instead (`uvicorn src.nexus_server:app`), pass `--ws-max-size 262144`; the state file is then `$AEGIS_RELAY_STATE` or `data/relay_owners.json`
- Or tick Host the relay on this PC (`collab.host_relay`) to run it inside Aegis. Use `--host 0.0.0.0` (or Who can reach my relay: My network, `relay_host: "0.0.0.0"`) to accept other machines, with the port open only to the LAN
- Health: `GET /health` (peer count); `GET /`

**Agent GUI:**
```bash
python -m src.main_gui
```
- Turn on Enable collaboration in Contacts & Collaboration to go online, and set Relay address (`collab.nexus_url`) to point to a remote relay; `AEGIS_NEXUS_URL=ws://<relay-ip>:7861` overrides the address
- `AEGIS_PROACTIVE=0` to disable background agents
- `AEGIS_GUI_PORT=<port>` to serve the GUI on another port (default 7860; a second instance on the same PC needs its own port and its own folder), `AEGIS_NO_BROWSER=1` to open neither the browser nor the window at startup
- `AEGIS_WINDOW=1` to use the desktop window from source (the exe uses it by default), `AEGIS_BROWSER=1` to force the console + browser

**Agent headless:**
```bash
python -m src.main_headless
```
- Always connects to the relay; declines every invite and does not answer asks

### 9.3 Packaging

**PyInstaller one-folder build:**
```bash
python build_executable.py
```
- `dist/Aegis/` contains the binary and bundled assets
- `assistant_gui.spec` includes hiddenimports for gradio/fastapi/uvicorn/nacl and the web stack (`ddgs`, `primp`, `trafilatura`, plus every `ddgs.engines` submodule, which ddgs discovers at runtime where PyInstaller cannot see them), bundles trafilatura's data files (it reads `settings.cfg` at import), and collects the llama_cpp native libraries; the models and data folders are NOT bundled (they are created next to the executable at runtime)
- The exe is built with `console=False`. The spec lists `webview` submodules except the Qt, GTK, macOS, CEF and Android backends (excluded, with PySide6/PyQt5/PyQt6/gi/cefpython3), and `clr`, `clr_loader`, `pythonnet`; pywebview's hook adds the WebView2 loader DLLs. `pywebview` 6.2.1, `pythonnet` 3.2.1, `clr_loader` 0.3.1, `bottle` 0.13.5 and `proxy_tools` 0.1.0 are Windows-only pins in requirements.txt (proxy_tools installs from sdist)

**Desktop window startup (Windows exe):**
1. `aegis_launcher.py` calls `desktop.setup_stdio()`: with no console, `sys.stdout`/`sys.stderr` are None, which breaks uvicorn (`isatty`) and tqdm, so the log file is dup'ed onto fds 1 and 2 and set as both streams (llama.cpp's own output lands there too). A parent's handles (test rigs) are left alone
2. `main()` uses the window when the exe has no console (or `AEGIS_WINDOW=1`), WebView2 is installed (.NET 4.6.2+ and a runtime of version 86+, per user or machine) and neither `AEGIS_BROWSER=1` nor `AEGIS_NO_BROWSER=1` is set. A per-port mutex (`Local\Aegis-GUI-<port>`) turns a second launch on the same port into an "already running" message box (in console mode the same mutex prints the message and waits for a key)
3. `run_window` shows a splash at once and, on pywebview's worker thread, runs the normal startup with `launch_gui(block=False)` (Gradio's `prevent_thread_lock`, no browser); the splash shows the latest output line (download progress included). Then the window loads `http://127.0.0.1:<port>/`. A `NavigationStarting` handler on the UI thread sends any address outside the app to the default browser (target=_blank links go there through pywebview), and the right-click menu (copy, paste) is turned back on. WebView2 data lives in `data/webview2`
4. Closing the window calls `demo.close()`: the server's lifespan shutdown runs (mesh, `proactive.aclose()`), then `exit_now` waits (up to 5 s) for any save in progress, closes every SQLite connection (folding the WAL into the database), logs `[exit] N database(s) closed`, flushes and fsyncs the log, and ends the process at once (TerminateProcess, skipping the slow DLL teardown), even if a generation is still running. A fatal startup error shows a message box with a plain explanation (`startup_error_text`: a `config.yaml` syntax error names its line) and the log path; the traceback goes to the log
5. If the splash does not load within 20 s (WebView2 cannot start), nothing has been started yet: `attach_console()` opens a console (AllocConsole, `CONOUT$` onto fds 1 and 2) and Aegis starts as before, with the browser

### 9.4 Configuration

- `config.yaml` drives:
  - **models**: list with name/path/url/ctx_size/n_gpu_layers
  - **assistant** (set from Assistant settings, except `allow_code_exec`): `system_prompt`, `tool_timeout_sec` (10-60), `web_cache_ttl_min` and `research_cache_ttl_min`, `distill_facts`, `proactive_enabled` (default false, also when the key is missing), `quiet_hours`, `suggestions_per_min` (1-30). `update_assistant_settings` validates them, saves, then sets them live; the policy and the web cache's default lifetime are re-synced. System behavior (proactive, timeouts, allow_code_exec; `max_reasoning_steps` is still accepted but no longer used) and web access (`allow_web_search` master switch, always forced off at startup whatever the file says; `allow_all_web`; `allow_domains` allowlist; `search_provider` Tavily or DuckDuckGo; `tavily_api_key` blank for keyless; `web_cache_ttl_min` (default 720) and `research_cache_ttl_min` (default 60), page-cache lifetimes in minutes, defined in `config.py` and not listed in the shipped `config.yaml`, so the defaults apply unless you add them under `assistant`)
  - **assistant** feedback settings (set from Feedback & Learning): `use_feedback` (default true), `feedback_min_similarity` (default 0.75, 0.5-0.95), `style_learning` (default true)
  - **user_profile**: `enabled` (Use my profile; read on every turn, so turning it off drops the profile from the next prompt), `path`; learning paths
  - Read-only in the GUI, restart required: models, paths, embeddings, `allow_code_exec` (code execution also needs `AEGIS_ENABLE_CODE_EXEC=1`), and the GUI port (environment variable `AEGIS_GUI_PORT`, not config.yaml)
  - **paths** for all SQLite DBs
  - **collab** (set from the Contacts & Collaboration panel): `collab_enabled` (default false), `nexus_url` (default `ws://127.0.0.1:7861`; `ws://` or `wss://` with host and port, no path; the `AEGIS_NEXUS_URL` environment variable overrides it), `host_relay` (default false; run the relay in this process, while collaboration is on, on the port of the relay address), `relay_host` (default `127.0.0.1`; `0.0.0.0` accepts other machines; or one IPv4 address of this machine)
- The panels (Web Access, Contacts & Collaboration) save with `save_config`, which writes `config.yaml` atomically as UTF-8, rewritten from the settings, so comments in the file are not kept. Collaboration settings are validated and saved before the running settings change, so an invalid or unsaved change alters nothing
- At startup:
  - Config validated; directories ensured; optional deps checked

---

## 10. UI, Usage, and Operator Workflows

### 10.1 Identity and Contacts

**Local Identity panel shows:**
- Peer ID, Verify Key (base64), Fingerprint (short sha256), each with a copy button; they stay the same across restarts

**Contacts & Collaboration panel:**
- Contacts table (alias, peer ID, status, fingerprint)
- Add/Update Contact (peer ID, alias, verify key base64); a new or changed key is pending
- Trust Contact (by Peer ID), after out-of-band fingerprint confirmation
- Invite to Collaborate (Scope JSON, default `{"tools":["ask","kb_query"],"args":{"max_k":3}}`, and Redacted Context)

### 10.2 Collaboration Consent and Use

- Incoming collaboration requests are listed with peer, alias, fingerprint, requested scope ("invalid scope ..." if malformed), "Session ends" (the token's expiry, local time and minutes from now) and "Answer within" (the 120 s countdown); pick one and press Approve or Decline. Unanswered requests are declined after 120 s
- Ask peer: pick a session, type a question, press Ask peer; answers, task results and errors appear in the Session log (newest first, refreshed every 3 s)

### 10.3 Memory Inbox

- Pending facts are listed when the page loads and on Refresh, and the list refreshes after Approve Selected
- Approved facts are committed to the local CRDT (not sent to other devices or peers)
- Append-only audit JSONL in `data/user_data/inbox_approved.jsonl`

### 10.4 Models

- Drop-down to switch the active model; the dropdown reflects the model in use, also after a page reload (only a user's pick switches models). Switching unloads the current model and loads the chosen one (a few seconds). Background agents pick up the active model automatically at their next call.

### 10.5 Feedback/Corrections

- Rate answers with Good, Bad or Needs Correction (a box for the corrected answer; Enter saves it). The status line says how the rating will be used, and notes when Use my feedback in answers is off
- Feedback & Learning panel: Use my feedback in answers, How similar a question must be to use feedback (0.5-0.95), Style learning, Save feedback settings; saved counts; the corrections table (newest first, up to 200 shown) with Delete correction and Refresh; Reset style; Export for fine-tuning (JSONL, with a note that Aegis does not fine-tune)

### 10.6 Proactive Agents

- Suggestions feed shows Sentinel or Curator prompts while the agents run (Assistant settings > Proactive suggestions)
- Use "Use Last Suggestion" to insert a suggestion into the message box

---

## 11. Performance, Scaling, and Tuning

- **LLM threads and offload**: `n_threads`, `n_ctx`, and `n_gpu_layers` are chosen automatically at startup by `hardware.plan_model_params` from the detected CPU, RAM, and GPU/VRAM. On the Vulkan build all layers offload to the GPU when one is usable; on CPU-only it runs on the CPU. Config values act as overrides/floors, not required settings.
- **Context sizing**: sized from VRAM on a GPU build and RAM on a CPU build, capped at the model trained maximum. Only one model is resident, so the active model is sized against the whole device.
- **Sentence-transformers**: warm-up step avoids first inference latency
- **Vector store**: suitable up to tens of thousands of chunks. For larger corpora, replace with FAISS (not included by default to keep packaging simpler)
- **SQLite WAL**: store DBs on SSD; avoid networked file systems for concurrency

---

## 12. Security Hardening

- Leave `code_exec` disabled unless you explicitly enable: `assistant.allow_code_exec: true` + `AEGIS_ENABLE_CODE_EXEC=1`
- Maintain a strict domain allowlist in `assistant.allow_domains`
- Use TOFU to trust contacts by verifying fingerprints out-of-band
- Keep the Nexus relay private to your environment (LAN only; open its port in the firewall only for the local network); content is encrypted, but peer IDs and traffic timing are visible to the relay
- Grant the narrowest scope that works; `ask` alone answers from the peer's model only

---

## 13. Testing and CI Ideas

**Unit tests for:**
- Tool registry in isolation (calc, search, fetch with mock HTTP)
- CRDT op application
- Consent token verification/allows

**Integration smoke test:**
- Start Nexus; run two headless nodes; script an invitation; auto-approve; delegate kb_query; verify response; approve a fact; verify CRDT sync appears on peer

**Performance tests:**
- Evaluate token throughput and end-to-end latency per model

---

## 14. Troubleshooting

**GUI hangs or slow:**
- Verify llama-cpp model loads; adjust `n_threads`; ensure not over-subscribing CPU

**"database is locked":**
- WAL + busy_timeout are applied; if you push heavy parallelism, serialize operations or isolate per-DB operations; ensure DBs are not on NFS

**The desktop window is blank or Aegis "could not start" (exe):**
- Blank: a missing WebView2 is detected and falls back to the console + browser, so blank means WebView2 is installed but broken; repair or reinstall the Microsoft Edge WebView2 Runtime or set `AEGIS_BROWSER=1`. If it cannot start within 20 s Aegis falls back by itself
- "could not start" / "already running": see `data/logs/aegis.log`; a second copy needs its own folder and `AEGIS_GUI_PORT`

**Clipboard/window titles missing:**
- Install optional deps pyperclip, pygetwindow; on Windows, consider pywin32; on macOS, PyObjC frameworks

**No peers appear:**
- Check the Collaboration status line in Contacts & Collaboration (connection, peer count, relay state, last error), the Relay address (or `AEGIS_NEXUS_URL`) and the relay machine's firewall; `[mesh]` console lines show connection attempts; `GET /health` on the relay shows how many peers are connected
- `[mesh] relay refused peer id`: the relay holds another key for this peer ID (keys replaced); remove the ID from the relay's `relay_owners.json` and restart the relay

**Web answers say the web could not be reached:**
- Check that "Enable web access" is on (it is off at every launch). The console `[search]` lines show the provider's result: a keyless Tavily limit message, or DuckDuckGo falling back to `auto`. `[Blocked ...]` means the page is outside the allowlist or on a local/private address

**"[Sorry, that request was too long for the model's context window...]":**
- The prompt could not be fitted even after trimming (see 5.1.2). Send a shorter message or start a new chat

**Collaboration invite fails:**
- "Peer not trusted": trust the contact first. "Invite declined": the other owner declined or did not answer within 120 s. "Error: peer key ... unknown" / "not connected": the relay or the peer is offline

---

## 15. Design Rationale

**Local-first + SQLite:**
- Predictable, low-ops footprint. WAL config + busy timeout reduces lock thrash without distributed DB complexity

**Async everything:**
- LLM streaming, tools, web requests, and background agents are non-blocking; UI stays responsive and cancellable

**Explicit consent & Memory Inbox:**
- Prevents accidental data propagation; users approve what becomes "memory"

**P2P with Zero Trust Relay:**
- Keeps all content encrypted and avoids central data stores; introduces only a lightweight "router" that authenticates peer IDs but is not trusted with content or consent

**Simplicity over frameworks:**
- Avoid large orchestration frameworks; clear Python modules are easier to audit and package

---

## 16. Extensibility and Plugin Approach

**Tools:**
- Add new tools by extending `registry_async`. Use pydantic schemas for args if desired. Gate network tools with allowlist

**Models:**
- Add more models to config; register automatically; update UI dropdown

**APIs:**
- Expose local HTTP endpoints for automation (not included by default)

**Voice:**
- Add STT/TTS building blocks (e.g., faster-whisper, pyttsx3) gated behind config

---

## 17. File and Module Index

- `src/main_gui.py`: Primary entry; loads config, models; starts UI and background tasks; installs shutdown, validates config
- `src/core/*.py`: Configuration, prompts, schemas, policies, model management, validation, version
- `src/agent/react_async.py`: Chat orchestrator: web decision, direct fetch and research, grounded answer, conversation memory
- `src/tools/*.py`: Tool registry; sandboxed code exec; session tools
- `src/memory/*.py`: All persistence stores and CRDT implementation
- `src/mesh/*.py`: P2P E2EE client; sessions and protocol wrapper; mesh runtime and in-process relay
- `src/proactive/*.py`: Sentinel and Curator background agents; fetch the active model from the manager at call time
- `src/ui/*.py`: Gradio UI and panels
- `src/internet/*.py`: Web search (Tavily, DuckDuckGo via ddgs), safe fetch with trafilatura extraction, page cache
- `src/secure/*.py`: Keys, consent tokens, contacts
- `src/services/*.py`: Session execution, peer ask, and the (unused) CRDT sync
- `src/utils/*.py`: Common helpers, including SQLite configuration and model download
- `src/nexus_server.py`: Relay with peer-ID authentication, persisted ID bindings, forwarding of collaboration messages, and health

---

## 18. Appendix

### 18.1 Sample Consent Token JSON

```json
{
  "version": "1",
  "session_id": "ses-abc12345",
  "initiator_id": "agent-1a2b3c",
  "recipient_id": "agent-9f8e7d",
  "scope": {
    "tools": ["ask", "kb_query"],
    "args": {"max_k": 3}
  },
  "context_hash": "a3a0aef...e9c",
  "exp": 1735689600,
  "_sig": "base64_signature_here"
}
```

### 18.2 Nexus Health Check

**`GET /health`:**
- Returns JSON with `status` and `connected_peers` (a count; peer IDs are not listed)

**`GET /`:**
- Returns basic service metadata

### 18.3 Configuration Validation

- Errors () will abort
- Warnings () show potential misconfigurations but allow start

---

## 19. Commands Reference

**Start relay (standalone):**
```bash
python -m src.nexus_server --host 127.0.0.1 --port 7861 --state data/relay_owners.json
```
(`--host 0.0.0.0` to serve the LAN. Or tick Host the relay on this PC to run it inside Aegis.)

**Start GUI agent against another relay:**
```bash
AEGIS_NEXUS_URL=ws://<relay-ip>:7861 python -m src.main_gui
```
(with Enable collaboration on)

**Start headless node:**
```bash
python -m src.main_headless
```

**Disable proactive:**
```bash
AEGIS_PROACTIVE=0 python -m src.main_gui
```

**Second instance on the same PC (own folder):**
```bash
AEGIS_GUI_PORT=7870 AEGIS_NO_BROWSER=1 python -m src.main_gui
```

**Enable code_exec:**
- Set `assistant.allow_code_exec: true` in config.yaml and `export AEGIS_ENABLE_CODE_EXEC=1`

**Build executable:**
```bash
python build_executable.py
```

---

## 20. Conclusion

ASA is designed to be a trustworthy, capable personal AI platform: private by default, powerful when federated, and friendly to operate. Engineers can manage the deployment as a local desktop app or a headless service, grow it with additional tools and models, and rely on a strong security posture with explicit consent-driven collaboration.

This document should be sufficient to build, operate, extend, and reason about the system confidently.

---

**Document Information:**

**Title:** Aegis Synthesis Architecture - Technical Reference Manual  
**Version:** 1.5.0.0  
**Date:** December 2026  

---
