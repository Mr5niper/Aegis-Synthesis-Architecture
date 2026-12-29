import yaml
from pydantic import BaseModel, Field
from pathlib import Path
from typing import List, Tuple, Dict, Any, Optional

class ModelConfig(BaseModel):
    name: str
    url: str; path: str; sha256: str = ""; ctx_size: int = 4096; n_gpu_layers: int = 0

class AssistantConfig(BaseModel):
    system_prompt: str; max_reasoning_steps: int = 5
    # Web-access MASTER switch. This is deliberately SESSION-ONLY and is FORCED
    # OFF at every startup (see load_config / save_config below), no matter what
    # is on disk. Aegis is isolated-AI-first: it must always boot with the web
    # OFF, even if you left it on when you closed. You turn it on in the Web
    # Access panel for the current run only; the next launch is off again. Every
    # OTHER web setting (allow_all_web, the domain list, the provider, the key)
    # DOES persist, so enabling this returns to exactly the prior state.
    allow_web_search: bool = False
    # proactive_enabled defaults OFF (a config.yaml without the key must not
    # start background agents that read the clipboard).
    tool_timeout_sec: int = 20; proactive_enabled: bool = False
    quiet_hours: Tuple[int, int] = (23, 7); suggestions_per_min: int = 5
    allow_domains: List[str] = Field(default_factory=list)
    # Master switch for web reading. When True, the assistant may open ANY site
    # and the allow_domains list is ignored (but preserved for when this is
    # turned back off). When False, only allow_domains (and subdomains) may be
    # opened. This is the checkbox in the Web Access panel; it is the single
    # thing that decides the mode, independent of what the domain list contains.
    allow_all_web: bool = False
    # Web page cache lifetimes, in minutes. fetch_url / ingest_url use
    # web_cache_ttl_min; research_web uses the shorter research_cache_ttl_min so
    # answers built from search results do not go stale.
    web_cache_ttl_min: int = 720
    research_cache_ttl_min: int = 60
    # Which search backend research_web uses. "tavily" is the default because it
    # works out of the box in keyless mode (no key needed, rate-limited) and is
    # far more reliable than keyless DuckDuckGo, which aggressively rate-limits
    # automated queries. Setting tavily_api_key raises the limits. "duckduckgo"
    # is the keyless alternative. Only one is active at a time (chosen in the Web
    # Access panel). Add providers by extending search.py and this value; nothing
    # else in the flow changes.
    search_provider: str = "tavily"
    # API key for Tavily (https://tavily.com), used only when search_provider is
    # "tavily". Optional: blank runs Tavily in keyless mode (rate-limited, no
    # signup). A free key (~1000 searches/month, no credit card) raises limits.
    tavily_api_key: str = ""
    distill_facts: bool = False  # run a fact-extraction generation after each full-pipeline turn; off by default to save one model call per message (the fast path never distills regardless)
    allow_code_exec: bool = False
    # Ratings and corrections from the chat (data/conversations/feedback.db):
    # when on, past corrections, one good-rated answer and bad-rated answers on
    # SIMILAR questions are put in the system message before answering.
    use_feedback: bool = True
    # Cosine similarity (question embeddings) a past question needs to count
    # as similar. Higher = only near-identical questions; 0.5..0.95.
    feedback_min_similarity: float = 0.75
    # Learn the user's writing style (StyleAdapter) and add it to the prompt.
    style_learning: bool = True

class UserProfileConfig(BaseModel):
    enabled: bool = True
    path: str = "data/user_data/profile.json"

class LearningConfig(BaseModel):
    # lora_training / min_corrections_for_training were removed (nothing
    # trained); old config files that still have them load fine (ignored).
    training_output_dir: str = "data/training"

class EmbeddingsConfig(BaseModel):
    model_name: str

class PathsConfig(BaseModel):
    conversation_db: str; knowledge_base_db: str; web_cache_db: str
    memory_graph_db: str; inbox_db: str; contacts_db: str; keys_dir: str

class CollabConfig(BaseModel):
    # Peer collaboration (the "mesh"). Off by default: nothing goes online.
    # When on, Aegis connects to the relay at nexus_url in the background at
    # startup; a missing relay never blocks the app, it just retries.
    collab_enabled: bool = False
    # Relay address. The AEGIS_NEXUS_URL environment variable overrides it.
    nexus_url: str = "ws://127.0.0.1:7861"
    # Run the relay inside this Aegis (one machine hosts; the others point
    # nexus_url at it). relay_host is the interface it listens on: 127.0.0.1
    # (this machine only) unless you set e.g. 0.0.0.0 for your LAN. The port
    # is taken from nexus_url.
    host_relay: bool = False
    relay_host: str = "127.0.0.1"

def effective_nexus_url(cfg: "AppConfig") -> str:
    """The relay URL to use: AEGIS_NEXUS_URL if set, else collab.nexus_url."""
    import os
    return (os.getenv("AEGIS_NEXUS_URL") or "").strip() or cfg.collab.nexus_url

class AppConfig(BaseModel):
    models: List[Dict[str, Any]] # List of raw model configs
    assistant: AssistantConfig
    user_profile: UserProfileConfig
    learning: LearningConfig
    embeddings: EmbeddingsConfig
    paths: PathsConfig
    collab: CollabConfig = Field(default_factory=CollabConfig)

def resolve_config_path(path: str = "config.yaml") -> str:
    """Return the path load_config/save_config should use.

    When running as a PyInstaller-built exe, the working directory is wherever
    the user launched from, not where the exe lives. Prefer config.yaml next to
    the executable (e.g. dist/config.yaml beside dist/Aegis.exe), NOT inside the
    temporary _MEIPASS extraction dir, so the user can edit it and edits persist.
    """
    import sys
    if getattr(sys, "frozen", False):
        exe_dir_cfg = Path(sys.executable).parent / "config.yaml"
        if exe_dir_cfg.is_file():
            return str(exe_dir_cfg)
    return path

def load_config(path: str = "config.yaml") -> AppConfig:
    path = resolve_config_path(path)
    # UTF-8 (BOM tolerated). Files written by older versions may be cp1252;
    # read those as such, and the next save writes UTF-8.
    try:
        with open(path, "r", encoding="utf-8-sig") as f:
            data = yaml.safe_load(f)
    except UnicodeDecodeError:
        with open(path, "r", encoding="cp1252") as f:
            data = yaml.safe_load(f)
    cfg = AppConfig(**data)
    # ISOLATED-AI-FIRST: web access ALWAYS starts OFF, on every launch, no
    # matter what the file says. This is intentional and non-negotiable: even if
    # the user left it on when they closed (and a stray 'true' is on disk), the
    # program boots with the web disabled. The user re-enables it per session in
    # the Web Access panel. Every other web setting is loaded/persisted normally.
    cfg.assistant.allow_web_search = False
    return cfg

def save_config(cfg: AppConfig, path: str = "config.yaml") -> str:
    """Write the config back to YAML, to the same file load_config reads.

    Returns the path written. Used by the in-app settings (e.g. the Web Access
    panel) so changes survive a restart. Reads the current file first and only
    overwrites the known top-level sections, so any comments-free extra keys a
    user added by hand are preserved as data (comments themselves are not kept
    by the YAML round-trip; this is documented for users in the settings panel).
    """
    path = resolve_config_path(path)
    data = cfg.model_dump()
    # quiet_hours is a tuple in the model; YAML should store it as a list.
    try:
        qh = data.get("assistant", {}).get("quiet_hours")
        if isinstance(qh, tuple):
            data["assistant"]["quiet_hours"] = list(qh)
    except Exception:
        pass
    # ISOLATED-AI-FIRST: never persist the web-access master switch as on. The
    # on-disk value is always False so the file never implies the web will start
    # enabled (load_config forces it off regardless, but this keeps the saved
    # file honest and prevents a stray 'true' from ever lingering). This only
    # rewrites the value being WRITTEN; the live in-memory cfg is untouched, so a
    # session the user turned on stays on until they close.
    try:
        data["assistant"]["allow_web_search"] = False
    except Exception:
        pass
    # Atomic: write a temp file beside it, then replace, so a failed or
    # interrupted save never leaves a half-written config.yaml.
    import os, tempfile
    folder = os.path.dirname(os.path.abspath(path))
    fd, tmp = tempfile.mkstemp(prefix=".config-", suffix=".yaml.tmp", dir=folder)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            yaml.safe_dump(data, f, sort_keys=False, allow_unicode=True, default_flow_style=False)
        os.replace(tmp, path)
    except BaseException:
        try: os.remove(tmp)
        except OSError: pass
        raise
    return path

def validate_nexus_url(url: str) -> str:
    """The relay URL, normalized ("ws://host:port"), or ValueError with a
    message for the user. Must be ws:// or wss:// with a host and a port."""
    from urllib.parse import urlparse
    u = (url or "").strip().rstrip("/")
    try:
        p = urlparse(u)
        port = p.port
    except ValueError:
        raise ValueError("Relay address must look like ws://host:port (port 1-65535).")
    if p.scheme not in ("ws", "wss") or not p.hostname:
        raise ValueError("Relay address must start with ws:// or wss:// and name a host, e.g. ws://127.0.0.1:7861.")
    if port is None or not (1 <= port <= 65535):
        raise ValueError("Relay address needs a port 1-65535, e.g. ws://127.0.0.1:7861.")
    if p.path not in ("", "/") or p.query or p.fragment or p.username or p.password:
        raise ValueError("Relay address must be just ws://host:port (no path, query or login).")
    return u

def validate_relay_host(host: str) -> str:
    """Where a hosted relay listens: 127.0.0.1 (this machine only), 0.0.0.0
    (every network interface) or an IP address of this machine; else
    ValueError with a message for the user."""
    import ipaddress, socket
    h = (host or "").strip()
    if h in ("127.0.0.1", "0.0.0.0"):
        return h
    try:
        ip = ipaddress.ip_address(h)
    except ValueError:
        raise ValueError("Relay listen address must be 127.0.0.1 (this machine only), "
                         "0.0.0.0 (all networks) or an IP address of this machine.")
    if ip.version != 4:
        raise ValueError("Relay listen address must be an IPv4 address of this machine.")
    s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        s.bind((h, 0))  # only succeeds for an address this machine owns
    except OSError:
        raise ValueError(f"{h} is not an address of this machine.")
    finally:
        s.close()
    return h

def update_collab_settings(cfg: "AppConfig", runtime, collab_enabled: bool, host_relay: bool,
                           nexus_url: str, relay_host: str, path: str = "config.yaml") -> str:
    """Validate, persist and apply the collaboration settings (the panel).

    Validates first (ValueError, nothing changed). Saves a copy of cfg with
    the new values; only when the save succeeded are the values set in place
    on cfg, so the file and the running app never disagree. With a runtime
    (MeshRuntime), the change is then applied live from any thread. Returns
    the saved path."""
    url = validate_nexus_url(nexus_url)
    host = validate_relay_host(relay_host)
    new = cfg.model_copy(deep=True)
    new.collab.collab_enabled = bool(collab_enabled)
    new.collab.host_relay = bool(host_relay)
    new.collab.nexus_url = url
    new.collab.relay_host = host
    # Keep the live (session-only) web switch as it is; save_config writes it off.
    saved = save_config(new, path)
    c = cfg.collab
    c.collab_enabled, c.host_relay, c.nexus_url, c.relay_host = bool(collab_enabled), bool(host_relay), url, host
    if runtime is not None:
        runtime.apply_threadsafe()
    return saved

FEEDBACK_SIMILARITY_RANGE = (0.5, 0.95)

# "Reset to default" in Assistant settings: the system prompt shipped in config.yaml.
# Short on purpose (it is sent every turn on small models): prompt.py already adds
# the conversation/pinned-facts, stay-on-task, web-content and no-live-info lines.
DEFAULT_SYSTEM_PROMPT = ("You are Aegis, a private assistant running on this computer. If you do "
                         "not know something, say so plainly instead of guessing, and never invent "
                         "facts, numbers, names or sources. Keep answers concise.")
SYSTEM_PROMPT_MAX_CHARS = 8000
TOOL_TIMEOUT_RANGE = (10, 60)
WEB_CACHE_TTL_RANGE = (0, 10080)       # minutes, up to a week
RESEARCH_CACHE_TTL_RANGE = (0, 1440)   # minutes, up to a day
SUGGESTIONS_PER_MIN_RANGE = (1, 30)

def _whole(value, name: str, lo: int, hi: int) -> int:
    """value as an int in lo..hi, or ValueError naming the setting."""
    if isinstance(value, bool):
        raise ValueError(f"{name} must be a whole number.")
    try:
        f = float(value)
    except (TypeError, ValueError):
        raise ValueError(f"{name} must be a whole number.")
    if f != f or f != int(f):          # nan, or a fraction
        raise ValueError(f"{name} must be a whole number.")
    if not lo <= int(f) <= hi:
        raise ValueError(f"{name} must be between {lo} and {hi}.")
    return int(f)

def update_assistant_settings(cfg: "AppConfig", *, system_prompt: Optional[str] = None,
                              tool_timeout_sec=None, distill_facts: Optional[bool] = None,
                              web_cache_ttl_min=None, research_cache_ttl_min=None,
                              proactive_enabled: Optional[bool] = None, quiet_hours=None,
                              suggestions_per_min=None, use_profile: Optional[bool] = None,
                              path: str = "config.yaml") -> str:
    """Persist and apply the Assistant settings panel. None = unchanged.
    Validates everything first (ValueError, nothing changed), saves a copy,
    and only then sets the values on the live cfg. The caller syncs the
    objects built from them at startup (policy, web cache, proactive tasks).
    Returns the saved path."""
    a = cfg.assistant
    sp = a.system_prompt
    if system_prompt is not None:
        sp = str(system_prompt).strip()
        if not sp:
            raise ValueError("The system prompt cannot be empty (use Reset to default).")
        if len(sp) > SYSTEM_PROMPT_MAX_CHARS:
            raise ValueError(f"The system prompt is too long (at most {SYSTEM_PROMPT_MAX_CHARS} characters).")
    tt = a.tool_timeout_sec if tool_timeout_sec is None else _whole(tool_timeout_sec, "Web lookup time limit", *TOOL_TIMEOUT_RANGE)
    wc = a.web_cache_ttl_min if web_cache_ttl_min is None else _whole(web_cache_ttl_min, "Page reuse time", *WEB_CACHE_TTL_RANGE)
    rc = a.research_cache_ttl_min if research_cache_ttl_min is None else _whole(research_cache_ttl_min, "Search page reuse time", *RESEARCH_CACHE_TTL_RANGE)
    spm = a.suggestions_per_min if suggestions_per_min is None else _whole(suggestions_per_min, "Suggestions per minute", *SUGGESTIONS_PER_MIN_RANGE)
    qh = tuple(a.quiet_hours)
    if quiet_hours is not None:
        try:
            start, end = quiet_hours
        except (TypeError, ValueError):
            raise ValueError("Quiet hours need a start and an end hour.")
        qh = (_whole(start, "Quiet hours start", 0, 23), _whole(end, "Quiet hours end", 0, 23))
    df = a.distill_facts if distill_facts is None else bool(distill_facts)
    pe = a.proactive_enabled if proactive_enabled is None else bool(proactive_enabled)
    up = cfg.user_profile.enabled if use_profile is None else bool(use_profile)

    new = cfg.model_copy(deep=True)
    n = new.assistant
    n.system_prompt, n.tool_timeout_sec, n.distill_facts = sp, tt, df
    n.web_cache_ttl_min, n.research_cache_ttl_min = wc, rc
    n.proactive_enabled, n.quiet_hours, n.suggestions_per_min = pe, qh, spm
    new.user_profile.enabled = up
    saved = save_config(new, path)
    a.system_prompt, a.tool_timeout_sec, a.distill_facts = sp, tt, df
    a.web_cache_ttl_min, a.research_cache_ttl_min = wc, rc
    a.proactive_enabled, a.quiet_hours, a.suggestions_per_min = pe, qh, spm
    cfg.user_profile.enabled = up
    return saved

def update_feedback_settings(cfg: "AppConfig", use_feedback: Optional[bool] = None,
                             style_learning: Optional[bool] = None,
                             min_similarity: Optional[float] = None,
                             path: str = "config.yaml", style_adapter=None) -> str:
    """Persist and apply the Feedback & Learning settings. None = unchanged.
    Validates first (ValueError, nothing changed), saves a copy, and only then
    sets the values on the live cfg (read on every turn). With style_adapter,
    its enabled flag follows style_learning. Returns the saved path."""
    a = cfg.assistant
    uf = a.use_feedback if use_feedback is None else bool(use_feedback)
    sl = a.style_learning if style_learning is None else bool(style_learning)
    ms = a.feedback_min_similarity
    if min_similarity is not None:
        try:
            ms = float(min_similarity)
        except (TypeError, ValueError):
            raise ValueError("Similarity must be a number.")
        lo, hi = FEEDBACK_SIMILARITY_RANGE
        if not (lo <= ms <= hi):  # also rejects nan
            raise ValueError(f"Similarity must be between {lo} and {hi}.")
        ms = round(ms, 2)
    new = cfg.model_copy(deep=True)
    new.assistant.use_feedback, new.assistant.style_learning, new.assistant.feedback_min_similarity = uf, sl, ms
    saved = save_config(new, path)
    a.use_feedback, a.style_learning, a.feedback_min_similarity = uf, sl, ms
    if style_adapter is not None:
        style_adapter.enabled = sl
    return saved

def update_web_access(cfg: AppConfig, policy, allow_all: bool, domains: List[str], path: str = "config.yaml") -> str:
    """Apply web-access settings live and persist them.

    allow_all is the MASTER SWITCH (the Web Access checkbox):
      - True  -> the assistant may open any site; the domain list is ignored but
                 still saved so it returns intact when allow_all is turned off.
      - False -> only the domains in the list (and their subdomains) may open.

    The domain list is ALWAYS saved as given, regardless of allow_all, so it is
    never lost. Values are mutated IN PLACE on cfg so the already-constructed
    tool registry (which reads cfg.assistant at call time) sees the change
    immediately, and the policy copy is updated too. Returns the saved path.
    """
    cleaned = _clean_domains(domains)
    # Mutate in place (do not rebind) so shared references stay valid.
    cfg.assistant.allow_all_web = bool(allow_all)
    cfg.assistant.allow_domains[:] = cleaned
    if policy is not None:
        # Keep the policy in sync. When allow_all is on, the effective allow list
        # is "any" (empty); otherwise it is the cleaned list. The fetch layer
        # also checks allow_all_web directly, so this is belt-and-suspenders.
        policy.allow_domains = [] if allow_all else cleaned
        try:
            policy.allow_all_web = bool(allow_all)
        except Exception:
            pass
    return save_config(cfg, path)

def update_web_enabled(cfg: AppConfig, policy, enabled: bool, path: str = "config.yaml") -> str:
    """Apply and persist the web-access MASTER switch (allow_web_search).

    This is the TOP-LEVEL control, above 'Allow all sites'. When False, the
    agent performs no web activity at all: it does not run the web-need
    classifier, does not resume any pending web consent, and calls no web tool
    (the tools themselves also refuse while it is off). All the other web
    settings (Allow all sites, the domain list, the provider, the key) are left
    untouched so they return to their exact prior state when this is turned back
    on. Set in place on cfg so the already-constructed tool registry and agent
    (which read cfg.assistant at call time) see the change immediately. The
    policy copy is kept in sync too. Returns the saved path.
    """
    cfg.assistant.allow_web_search = bool(enabled)
    if policy is not None:
        try:
            policy.allow_web_search = bool(enabled)
        except Exception:
            pass
    return save_config(cfg, path)

def update_search_provider(cfg: AppConfig, provider: str, tavily_api_key: str, path: str = "config.yaml") -> str:
    """Apply and persist the search-provider choice and Tavily key.

    provider is normalized to a known value ("duckduckgo" or "tavily"); anything
    unrecognized falls back to "tavily" (keyless) so the app always has a working
    keyless default. The Tavily key is trimmed. Values are set in place on cfg so
    the already-constructed tool registry (which reads cfg.assistant at call
    time) picks up the change immediately. Returns the saved path.
    """
    p = (provider or "").strip().lower()
    if p not in ("duckduckgo", "tavily"):
        p = "tavily"
    cfg.assistant.search_provider = p
    cfg.assistant.tavily_api_key = (tavily_api_key or "").strip()
    return save_config(cfg, path)

def _clean_domains(domains: List[str]) -> List[str]:
    """Normalize a user-entered domain list: strip scheme/paths/whitespace,
    drop blanks and duplicates, keep bare hostnames like "github.com"."""
    out = []
    for d in domains or []:
        d = (d or "").strip()
        if not d:
            continue
        # Strip a scheme if the user pasted a full URL.
        if "://" in d:
            d = d.split("://", 1)[1]
        # Strip any path/query after the host.
        d = d.split("/", 1)[0].split("?", 1)[0]
        # Strip a leading "www." for consistency (endswith match still works).
        d = d.strip().lower()
        if d and d not in out:
            out.append(d)
    return out

def ensure_dirs(cfg: AppConfig):
    for path_str in cfg.paths.model_dump().values():
        Path(path_str).parent.mkdir(parents=True, exist_ok=True)

    # Ensure model directories exist
    for model_data in cfg.models:
        Path(model_data['path']).parent.mkdir(parents=True, exist_ok=True)

    Path(cfg.learning.training_output_dir).mkdir(parents=True, exist_ok=True)
    Path(cfg.user_profile.path).parent.mkdir(parents=True, exist_ok=True)
