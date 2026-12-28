# Aegis Synthesis Architecture - Technical Reference Manual

**Version:** 1.4.0.0  
**Date:** July 2026  

---

## 1. Executive Summary

Aegis Synthesis Architecture (ASA) is a sovereign, local-first personal AI system that combines:

- Local LLM inference (GPU-accelerated via Vulkan, CPU fallback) with lazy, one-at-a-time model loading and switching
- Retrieval-augmented generation (RAG) with a local vector store
- Proactive agents (Sentinel/Curator) running asynchronously
- Secure end-to-end encrypted (E2EE) P2P collaboration with explicit consent
- Memory Inbox with user approval and CRDT-backed distributed fact synchronization
- Adaptive personalization (user profile, style adaptation), and an offline LoRA training pipeline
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

- Cloud dependency or centralized service. The "Nexus" server is a stateless relay that sees only ciphertext
- Full-blown multi-tenant SaaS. ASA's collaboration is explicitly consent-driven between trusted peers
- Perfect sandboxing/security for arbitrary code. The `code_exec` tool is best-effort and opt-in only

---

## 3. High-Level Capabilities

### Chat Assistant
- Local LLM with async token streaming, cancellation, and a grammar-constrained JSON web decision
- Model-judged web access: a master switch (off each session) gates all internet use; when it is on, a pasted URL or bare domain is fetched directly, and otherwise one model call decides whether a live lookup is needed and writes its own date-aware search query from the conversation; answers are grounded in fetched page text

### RAG System
- Lite SQLite vector store
- Ingest arbitrary text or URLs
- Semantic search with sentence-transformers

### Proactive Agents
- **Sentinel**: monitors clipboard/window title (if available) and suggests actions
- **Curator**: background knowledge suggestions and potential KB actions

### Collaboration
- E2EE P2P via a local relay (Nexus)
- Consent tokens (Ed25519 signed) and ephemeral session keys (Curve25519)
- Session-scoped delegation of tasks and shared context

### Memory
- Conversation history (SQLite), fitted to the context window, with a rolling summary of older turns and pinned facts the user stated, maintained in the background only while the user is idle
- CRDT LWW memory graph (distributed facts)
- Memory Inbox requiring user approval, with an audit log

### Personalization
- UserProfile to adjust prompt style
- StyleAdapter learns communication patterns with persistence
- LoRA correction logging and training dataset preparation with a UI viewer

### UI
- Gradio web app with chat, suggestions, model switcher (dropdown reflects the active model; no status box), an in-app Web Access panel that saves automatically, memory inbox, consent panel, training viewer, identity panel, contacts/collaboration panel, and a blue light/dark theme
- Headless/server mode for non-interactive nodes

### Build and Ops
- PyInstaller packaging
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
- `react_async.py`: Chat orchestrator. Detects a URL or bare domain in the message, otherwise makes one grammar-constrained web decision call (search yes/no plus the query), runs the direct fetch or the research tool, and streams the grounded answer. Also owns conversation memory: budgeted history, the rolling summary, pinned user facts, and the idle-only background memory round. Optional Memory Inbox distillation.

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
- `p2p.py`: WebSocket-based P2P client with E2EE (box encryption), pubkey announce
- `session.py`: Ephemeral session management for secure collaboration (consent tokens, ephemeral keys, session messaging)
- `protocol_kairos.py`: High-level wrapper for initiating a collaboration session

#### Proactive (`src/proactive`)
- `sentinel.py`: Clipboard/window monitor with suggestions; holds the model manager and fetches the active model at call time
- `curator.py`: Background suggestions over the knowledge graph; also holds the model manager and fetches the active model at call time

#### Secure (`src/secure`)
- `crypto.py`: Key generation, ed25519curve25519 conversion, basic b64 helpers, fingerprints
- `consent.py`: Consent token (versioned, signed, scope, exp) with verify/allows functions
- `contacts.py`: SQLite contact storage with status and verify key

#### Services (`src/services`)
- `session_exec.py`: Restrictive execution of allowed tools upon session requests
- `sync.py`: Broadcast CRDT ops and apply inbound ops to the memory graph

#### UI (`src/ui`)
- `gui.py`: Gradio app with chat, model switch, suggestions, inbox approvals, collaboration requests, identity panel, training viewer
- `contacts_panel.py`: Manage trusted contacts and invitations
- `identity_panel.py`: Display verify key base64 and fingerprint for TOFU
- `consent.py`: ConsentBroker to handle interactive approvals

#### Utils (`src/utils`)
- `download.py`: First-run model download with optional SHA256 validation
- `db.py`: SQLite pragmas for WAL/synchronous/busy_timeout
- `hardware.py`: Runtime hardware detection (CPU threads, RAM, GPU vendor and VRAM) and per-model parameter planning (n_threads, n_ctx, n_gpu_layers). Sizes context from VRAM on a GPU build and from RAM on a CPU build, treats config ctx_size as a floor, caps at the model trained maximum, and prints `[hardware]` and `[ctx]` lines at startup.

#### Entry Points
- `main_gui.py`: GUI orchestration; lazy model registration; config validation; shutdown hooks; background tasks; UI launch; async model switching (unload/lazy-load)
- `main_headless.py`: Headless server-mode node; denies consent by default
- `nexus_server.py`: Stateless WebSocket relay; peer updates; routing; health endpoints

### 4.2 Data Plane vs Control Plane

**Data Plane:**
- LLM prompts/responses
- Embedding computation
- Tool execution
- RAG context retrieval
- CRDT state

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
2. The system prompt is built from today's date line, the assistant system prompt, the user profile and the style adaptation.
3. Conversation memory is loaded: the last 40 stored turns (assistant text cleaned of consent and "could not reach the web" notes), the session's rolling summary, and its pinned user facts (see 5.1.3).
4. If web access is off (`allow_web_search` false), the message is answered locally in one generation (step 7, without RAG).
5. If web access is on:
   - A message containing an `http(s)://` URL, or a bare domain such as `espn.com` or `www.x.org/page`, goes straight to a direct fetch of that page (still subject to step 6); no decision call is made. Only well-known TLDs written in lowercase count as bare domains.
   - Otherwise one grammar-constrained decision call returns `{"search": true|false, "query": "..."}`: whether a live search would help, and the search query the model wrote from the recent turns and the summary (resolving "it" or "the last game", and adding the current year to current questions). The query is capped at 100 characters and the call at 128 tokens. If the output is cut off mid-query, the `search` value (which comes first) is kept; an error or otherwise unparseable output means no search; an empty or over-long query falls back to the raw message. If the model says no but the message asks for the latest, current, newest or stable version or release of something, the program overrides it to yes.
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
- **No web results:** when a reply has no fresh web text this turn (web off, not needed, before consent, or a failed lookup), the model is told it has no live results ("apart from the earlier web content above" when an earlier page is offered again): for anything that changes over time it should say it cannot check live information right now rather than give a figure or date, and never name a website or source as where its answer came from (other than an earlier page it was given).
- **Follow-ups:** when a turn fetches nothing new, web text saved with one of the last 3 turns is offered again (up to 2500 characters, the passages that best match the new message), so a follow-up about the same page needs no new lookup.
- **Consent:** with "Allow all sites" off, the assistant asks once per session before its first search, naming the provider. For DuckDuckGo it says the search words go to DuckDuckGo or, when DuckDuckGo is busy, to other public search engines.

### 5.1.2 Context Budgeting

Every chat prompt is fitted to the model's context window before generation (`AsyncLocalLLM._fit_messages`). The budget is `n_ctx - max_tokens - 64`, counted with the model's real tokenizer. When the prompt is over budget:

1. The system message (which carries the web text and RAG last, so they are trimmed first) is capped at the larger of half the budget or what leaves room for the user message plus 512 tokens of history.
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

### 5.2 Proactive Agents

**Sentinel:**
- Polls clipboard/window title (if available)
- Generates a single actionable suggestion with a minimal prompt
- Emits to EventBus and UI

**Curator:**
- Periodically examines memory graph facts
- Suggests a single next action or idea
- Emits to EventBus and UI

### 5.3 Collaboration Session (Kairos)

**Precondition:** Both peers are trusted (contacts with verify key recorded)

**Flow:**
1. Initiator sends an invite with:
   - Signed ConsentToken (issuer, subject, scope like allowed tools/args, expiry)
   - Ephemeral public key for session channel
2. Recipient validates token (verify signature; not expired; scope OK) and prompts user via ConsentBroker in UI
3. Accept:
   - Generates ephemeral keypair; sends accept with its ephemeral pubkey
   - Both sides derive an E2EE Box. Session established
4. Messaging:
   - Session messages are encrypted with the session box (separate from P2P envelope encryption)
   - Task requests: limited toolset (kb_query, fetch_url, search_web by default)
   - Responses returned via session channel
5. Closure:
   - Sessions pruned by maintenance if stale; ephemeral keys discarded

### 5.4 Memory Inbox and CRDT Sync

- Distilled facts from chat are not auto-committed
- User approves via Inbox UI; on approval:
  - Relation upserted in the local LWW CRDT and appended to audit JSONL
  - CRDT ops broadcast to peers for eventual consistency (apply-op merges by timestamp)

---

## 6. Security Model

- **Local-first**: no third-party LLM APIs required
- **E2EE P2P**: The Nexus relay sees only ciphertext and routing metadata (peer IDs)
- **Consent Tokens**: Signed by Ed25519 key; contain scope and expiry; subject must match recipient peer; verified on receipt
- **Ephemeral Session Keys**: Curve25519; session-scoped; only valid for session lifetime
- **Tool Policies**:
  - Domain allowlist for web fetching (exact host or subdomain), no fetching of local or private addresses, and both checks repeated on every redirect hop and cache hit
  - Timeouts for tools to avoid hangs
  - Safe eval for calc; code_exec disabled by default (requires `allow_code_exec: true` + env `AEGIS_ENABLE_CODE_EXEC=1`)
- **Privacy**:
  - Memory Inbox ensures no automatic personal fact commits
  - UserProfile/Style patterns stored locally in `data/user_data`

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

**Nexus relay (stateless router):**
```bash
uvicorn src.nexus_server:app --host 0.0.0.0 --port 7861
```
- Health: `GET /health`; `GET /`

**Agent GUI:**
```bash
python -m src.main_gui
```
- `AEGIS_NEXUS_URL=ws://<relay-ip>:7861` to point to remote relay
- `AEGIS_PROACTIVE=0` to disable background agents

**Agent headless:**
```bash
python -m src.main_headless
```
- Denies collaboration by default

### 9.3 Packaging

**PyInstaller one-folder build:**
```bash
python build_executable.py
```
- `dist/Aegis/` contains the binary and bundled assets
- `assistant_gui.spec` includes hiddenimports for gradio/fastapi/uvicorn/nacl and the web stack (`ddgs`, `primp`, `trafilatura`, plus every `ddgs.engines` submodule, which ddgs discovers at runtime where PyInstaller cannot see them), bundles trafilatura's data files (it reads `settings.cfg` at import), and collects the llama_cpp native libraries; the models and data folders are NOT bundled (they are created next to the executable at runtime)

### 9.4 Configuration

- `config.yaml` drives:
  - **models**: list with name/path/url/ctx_size/n_gpu_layers
  - **assistant**: system behavior (proactive, timeouts, allow_code_exec; `max_reasoning_steps` is still accepted but no longer used) and web access (`allow_web_search` master switch, always forced off at startup whatever the file says; `allow_all_web`; `allow_domains` allowlist; `search_provider` Tavily or DuckDuckGo; `tavily_api_key` blank for keyless; `web_cache_ttl_min` (default 720) and `research_cache_ttl_min` (default 60), page-cache lifetimes in minutes, defined in `config.py` and not listed in the shipped `config.yaml`, so the defaults apply unless you add them under `assistant`)
  - **user_profile**, learning paths
  - **paths** for all SQLite DBs
- At startup:
  - Config validated; directories ensured; optional deps checked

---

## 10. UI, Usage, and Operator Workflows

### 10.1 Identity and Contacts

**Identity panel shows:**
- Peer ID, verify key (base64), fingerprint (short sha256)

**Contacts panel:**
- Add contact (alias, peer_id, verify key base64)
- Trust contact (after out-of-band fingerprint confirmation)
- Invite to collaborate (scope JSON, redacted context)

### 10.2 Collaboration Consent

- Incoming request appears in Suggestions; copy the Request ID to Collaboration Requests panel and Approve/Deny
- After approval, you can session-delegate allowed tools

### 10.3 Memory Inbox

- Approved facts are committed to the CRDT and broadcast
- Append-only audit JSONL in `data/user_data/inbox_approved.jsonl`

### 10.4 Models

- Drop-down to switch the active model; the dropdown reflects the model in use. Switching unloads the current model and loads the chosen one (a few seconds). Background agents pick up the active model automatically at their next call.

### 10.5 Feedback/Corrections

- Rate answers; log "Needs Correction" into LoRA corrections file
- Training viewer shows progress; after threshold, dataset generated and training script displayed

### 10.6 Proactive Agents

- Suggestions feed shows Sentinel or Curator prompts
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
- Keep the Nexus relay private to your environment; all content is still encrypted, but treat peer IDs as metadata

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

**Clipboard/window titles missing:**
- Install optional deps pyperclip, pygetwindow; on Windows, consider pywin32; on macOS, PyObjC frameworks

**No peers appear:**
- Check Nexus `/health`; ensure agent uses correct `AEGIS_NEXUS_URL`; confirm firewall rules

**Web answers say the web could not be reached:**
- Check that "Enable web access" is on (it is off at every launch). The console `[search]` lines show the provider's result: a keyless Tavily limit message, or DuckDuckGo falling back to `auto`. `[Blocked ...]` means the page is outside the allowlist or on a local/private address

**"[Sorry, that request was too long for the model's context window...]":**
- The prompt could not be fitted even after trimming (see 5.1.2). Send a shorter message or start a new chat

**Collaboration approval stuck:**
- Ensure Request ID is pasted exactly; check console logs; verify ConsentBroker resolves

---

## 15. Design Rationale

**Local-first + SQLite:**
- Predictable, low-ops footprint. WAL config + busy timeout reduces lock thrash without distributed DB complexity

**Async everything:**
- LLM streaming, tools, web requests, and background agents are non-blocking; UI stays responsive and cancellable

**Explicit consent & Memory Inbox:**
- Prevents accidental data propagation; users approve what becomes "memory"

**P2P with Zero Trust Relay:**
- Keeps all content encrypted and avoids central data stores; introduces only a lightweight "router"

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
- `src/mesh/*.py`: P2P E2EE client; ephemeral session and protocol wrapper
- `src/proactive/*.py`: Sentinel and Curator background agents; fetch the active model from the manager at call time
- `src/ui/*.py`: Gradio UI and panels
- `src/internet/*.py`: Web search (Tavily, DuckDuckGo via ddgs), safe fetch with trafilatura extraction, page cache
- `src/secure/*.py`: Keys, consent tokens, contacts
- `src/services/*.py`: Session execution and CRDT synchronization
- `src/utils/*.py`: Common helpers, including SQLite configuration and model download
- `src/nexus_server.py`: Stateless relay with peer updates and health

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
    "tools": ["kb_query", "search_web"],
    "args": {"max_k": 3}
  },
  "context_hash": "a3a0aef...e9c",
  "exp": 1735689600,
  "_sig": "base64_signature_here"
}
```

### 18.2 Nexus Health Check

**`GET /health`:**
- Returns JSON with `connected_peers` and `peer_ids`

**`GET /`:**
- Returns basic service metadata

### 18.3 Configuration Validation

- Errors () will abort
- Warnings () show potential misconfigurations but allow start

---

## 19. Commands Reference

**Start relay:**
```bash
uvicorn src.nexus_server:app --host 0.0.0.0 --port 7861
```

**Start GUI agent:**
```bash
AEGIS_NEXUS_URL=ws://<relay-ip>:7861 python -m src.main_gui
```

**Start headless node:**
```bash
python -m src.main_headless
```

**Disable proactive:**
```bash
AEGIS_PROACTIVE=0 python -m src.main_gui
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
**Version:** 1.4.0.0  
**Date:** July 2026  

---
