import os, asyncio, uuid, base64, signal, contextlib, threading
from datetime import timedelta
import sys # Added for dependency check and graceful shutdown
from pathlib import Path

from .core.config import load_config, ensure_dirs, ModelConfig, effective_nexus_url
from .core.llm_async import AsyncLocalLLM
from .core.event_bus import EventBus
from .core.policy import PolicyManager
from .core.model_manager import ModelManager
from .core.user_profile import UserProfile
from .core.validate import validate_config # Added for config check
from .__version__ import get_version_info # Added for versioning

from .secure.crypto import load_or_create_identity, verify_key_b64, verify_key_fingerprint
from .secure.contacts import ContactManager
from .mesh.p2p import P2P
from .mesh.session import SessionManager
from .mesh.protocol_kairos import Kairos
from .mesh.runtime import MeshRuntime

from .memory.vector_store import LiteVectorStore
from .memory.conversation_store import ConversationMemory
from .memory.graph_crdt import LWWGraph
from .memory.inbox import MemoryInbox

from .learning.feedback_store import FeedbackStore
from .learning.style_adapter import StyleAdapter

from .tools.registry_async import AsyncToolRegistry
from .agent.react_async import ReActAgent
from .services.session_exec import SessionExec
from .services.peer_ask import PeerAskService, PeerLog

from .proactive.sentinel import Sentinel
from .proactive.curator import Curator
from .proactive.controller import ProactiveController

from .ui.gui import launch_gui
from .ui.consent import ConsentBroker
from .ui import desktop

from .utils.download import download_file
from .utils.hardware import detect_hardware, plan_model_params, describe as describe_hw

MODEL_THREADS = max(2, os.cpu_count() or 2)

stop_events: list[asyncio.Event] = []

def check_optional_dependencies():
    """Check and warn about missing optional dependencies"""
    warnings = []
    
    try:
        import pyperclip
    except ImportError:
        warnings.append("⚠️ pyperclip not installed - clipboard monitoring disabled")
    
    try:
        import pygetwindow
    except ImportError:
        warnings.append("⚠️ pygetwindow not installed - window context disabled")
    
    if warnings:
        print("\n".join(warnings))
        print("Install optional dependencies: pip install pyperclip pygetwindow\n")

def install_shutdown(p2p, sentinel, curator):
    if threading.current_thread() is not threading.main_thread():
        return  # desktop window: closing the window shuts Aegis down (ui/desktop.py)
    loop = asyncio.get_event_loop()
    stop = asyncio.Event()
    stop_events.append(stop)

    async def cleanup():
        print("\n🛑 Shutting down Aegis Synthesis...")
        
        # Signal all background tasks to stop
        for e in stop_events:
            e.set()
        
        # Close websocket
        if p2p and p2p.ws:
            try:
                await p2p.ws.close()
            except Exception:
                pass
        
        # Give background tasks time to cleanup
        await asyncio.sleep(1)
        print("✅ Shutdown complete")

    def _handler(*_):
        try:
            loop.create_task(cleanup())
        except Exception as e:
            print(f"Shutdown error: {e}")
            sys.exit(1)

    for sig in (signal.SIGINT, signal.SIGTERM):
        try:
            loop.add_signal_handler(sig, _handler)
        except NotImplementedError:
            # Windows doesn't support add_signal_handler
            signal.signal(sig, lambda s, f: _handler())

# Name of the marker file Aegis drops inside its own onefile unpack dir, used
# to identify which _MEI* temp folders belong to THIS app (see cleanup below).
_AEGIS_MEIPASS_MARKER = ".aegis_meipass"

def _mark_own_meipass():
    """Drop a marker file in this run's onefile unpack dir so a later launch
    can recognize an Aegis temp folder and clean it up safely.
    """
    if not getattr(sys, "frozen", False):
        return
    meipass = getattr(sys, "_MEIPASS", None)
    if not meipass:
        return
    try:
        with open(os.path.join(meipass, _AEGIS_MEIPASS_MARKER), "w") as f:
            f.write("aegis")
    except Exception:
        pass

def _cleanup_orphaned_meipass():
    """Remove leftover Aegis onefile temp dirs from previous hard-killed runs.

    In a onefile build the bootloader unpacks into a temporary _MEIxxxxxx
    folder and deletes it when the process exits normally. A hard kill (Task
    Manager, crash, power loss) skips that cleanup and orphans the folder.

    IMPORTANT: every PyInstaller onefile app on the system unpacks to a
    _MEIxxxxxx folder with no app name in it, so we must NOT delete by the
    _MEI* name alone - that would destroy other apps' running temp dirs. We
    only delete a folder if it contains OUR marker file (_AEGIS_MEIPASS_MARKER,
    written by _mark_own_meipass), and never the current process's own dir.
    """
    if not getattr(sys, "frozen", False):
        return
    import tempfile, shutil, glob
    current = getattr(sys, "_MEIPASS", None)
    current_norm = os.path.normcase(os.path.abspath(current)) if current else None
    temp_root = tempfile.gettempdir()
    for path in glob.glob(os.path.join(temp_root, "_MEI*")):
        # Skip the temp dir this running exe is using.
        if current_norm and os.path.normcase(os.path.abspath(path)) == current_norm:
            continue
        # Only touch folders we can prove are Aegis's, via our marker file.
        marker = os.path.join(path, _AEGIS_MEIPASS_MARKER)
        if not os.path.isfile(marker):
            continue
        # Guard against a CONCURRENTLY running Aegis instance: its unpack dir
        # also carries the marker, but a live instance holds its DLLs/pyd files
        # open so they cannot be deleted. Use rmtree WITHOUT ignore_errors: if
        # any file is locked the call raises partway and we abort for that dir,
        # leaving it intact rather than gutting a running instance. Only a fully
        # idle orphan (no open handles) deletes cleanly. ignore_errors is
        # deliberately NOT used here, precisely so locked dirs are left alone.
        try:
            shutil.rmtree(path)
        except Exception:
            # In use by a live instance, or a permission issue - leave it.
            pass

def _run(block: bool = True):
    # When running as a PyInstaller-built exe, the process working directory is
    # wherever the user launched from (e.g. C:\Windows\System32 for a shortcut),
    # NOT where Aegis.exe lives. Every path in this app (models/, data/*, keys,
    # config.yaml) is relative, so anchor the working directory to the exe's
    # folder. This makes the frozen app behave exactly like running from the
    # repo root: models download into <exe dir>\models, data into <exe dir>\data,
    # and config.yaml is read from beside the exe. Running from source is
    # unaffected (sys.frozen is not set).
    if getattr(sys, "frozen", False):
        os.chdir(Path(sys.executable).parent)

    # Mark this run's onefile unpack dir as ours, then sweep any Aegis temp
    # dirs orphaned by a previous hard-killed run. Only folders containing our
    # marker are removed, so other onefile apps' temp dirs are never touched.
    _mark_own_meipass()
    _cleanup_orphaned_meipass()

    check_optional_dependencies()
    
    cfg = load_config()

    # Validate config
    if issues := validate_config(cfg):
        print("\n".join(issues))
        if any("❌" in i for i in issues):
            print("\n❌ Fatal configuration errors. Exiting.")
            sys.exit(1)
    
    ensure_dirs(cfg)

    # Detect hardware once so every model is built with settings that fit this
    # machine (threads, context, and GPU offload) instead of the old hardcoded
    # CPU-only values. Fully best-effort: on any failure it returns safe CPU
    # defaults. Note: GPU offload only takes effect if the installed
    # llama-cpp-python was built with a GPU backend (see utils/hardware.py).
    hw = detect_hardware()
    print(f"[hardware] {describe_hw(hw)}")

    model_manager = ModelManager()

    # Each GGUF model was trained for a maximum context length; using more than
    # this degrades output. llama.cpp reports it at load as n_ctx_train, but we
    # need it BEFORE load to size n_ctx, so we keep a small known-values table
    # keyed by a substring of the model file/name. Anything not listed falls
    # back to 0 = unknown, which makes plan_model_params stay at the configured
    # baseline (no upward scaling) to stay safe. Update this if models change.
    CTX_TRAIN_MAX = {
        "llama-3.2": 131072,   # Llama-3.2-3B-Instruct: 128K trained context
        "mistral-7b": 32768,   # Mistral-7B-Instruct-v0.3: 32K trained context
    }

    def _ctx_train_max_for(mc) -> int:
        hay = (mc.path + " " + mc.name).lower()
        for key, val in CTX_TRAIN_MAX.items():
            if key in hay:
                return val
        return 0

    # 1. Register models as LAZY BUILDERS (download now if missing, but do NOT
    #    load into memory yet). Only the active model is loaded, on first use,
    #    and it is unloaded when the user switches models. This gives the active
    #    model the whole GPU so it can run a large context; the cost is a few
    #    seconds to load on a deliberate switch. Because only ONE model is
    #    resident at a time, each model is sized against the whole card
    #    (concurrent_models=1), not a divided share.
    for model_cfg_data in cfg.models:
        model_cfg = ModelConfig(**model_cfg_data)
        mp = Path(model_cfg.path)
        if not mp.exists():
            print(f"Model '{model_cfg.name}' not found. Downloading...")
            download_file(model_cfg.url, mp, model_cfg.sha256 or "")

        # Plan params from detected hardware. Config still has the final say:
        # a non-zero n_gpu_layers in config is treated as an explicit override;
        # 0 means 'auto' (offload all layers if a usable GPU backend exists).
        params = plan_model_params(hw, model_cfg.ctx_size, model_cfg.n_gpu_layers,
                                   ctx_train_max=_ctx_train_max_for(model_cfg),
                                   concurrent_models=1)
        print(f"[model:{model_cfg.name}] planned n_ctx={params['n_ctx']} "
              f"n_threads={params['n_threads']} n_gpu_layers={params['n_gpu_layers']} "
              f"(loads on first use)")

        # Bind the current values into a builder. Default args capture them by
        # value so the loop variable does not leak across iterations.
        def _make_builder(path=model_cfg.path, p=params, name=model_cfg.name):
            def _build():
                print(f"[model:{name}] loading into memory...")
                inst = AsyncLocalLLM(
                    path,
                    n_ctx=p['n_ctx'],
                    n_threads=p['n_threads'],
                    n_gpu_layers=p['n_gpu_layers'],
                )
                print(f"[model:{name}] loaded (n_ctx={p['n_ctx']}).")
                return inst
            return _build

        model_manager.register_model(model_cfg.name, _make_builder())

    bus = EventBus()

    PROACTIVE_ENV = os.getenv("AEGIS_PROACTIVE", "").strip()
    proactive_enabled = cfg.assistant.proactive_enabled and PROACTIVE_ENV != "0"

    policy = PolicyManager(
        allow_web_search=cfg.assistant.allow_web_search,
        proactive_enabled=proactive_enabled,
        allow_domains=cfg.assistant.allow_domains,
        allow_all_web=cfg.assistant.allow_all_web,
        quiet_hours=cfg.assistant.quiet_hours,
        suggestions_per_min=cfg.assistant.suggestions_per_min,
    )

    # Core Systems
    user_profile = UserProfile(cfg.user_profile.path)
    style_adapter = StyleAdapter(storage_path="data/user_data/style_patterns.json") # Added persistence path
    style_adapter.enabled = cfg.assistant.style_learning

    kb = LiteVectorStore(cfg.paths.knowledge_base_db, cfg.embeddings.model_name)
    try:
        # Pre-warm embeddings to avoid first-lag
        _ = kb.model.encode(["warmup"], normalize_embeddings=True)
    except Exception:
        pass

    mem = ConversationMemory(cfg.paths.conversation_db)
    # Ratings and corrections, used when answering similar questions. Reuses
    # the knowledge base's embedding model (no second load); imports the old
    # corrections.jsonl once.
    feedback_store = FeedbackStore(
        os.path.join(os.path.dirname(cfg.paths.conversation_db) or "data", "feedback.db"), kb.model,
        legacy_jsonl=os.path.join(cfg.learning.training_output_dir, "corrections.jsonl"),
        export_dir=cfg.learning.training_output_dir)
    graph = LWWGraph(cfg.paths.memory_graph_db)
    inbox = MemoryInbox(cfg.paths.inbox_db)

    # Same peer id and keys on every launch (data/keys/peer_id.txt), so
    # contacts stay valid across restarts.
    peer_id, ed_sk, ed_vk = load_or_create_identity(cfg.paths.keys_dir)
    contacts = ContactManager(cfg.paths.contacts_db)
    # Trusted contacts' encryption keys come from their stored verify keys,
    # not from (unauthenticated) relay announcements.
    p2p = P2P(peer_id, effective_nexus_url(cfg), ed_sk, trusted_vk_b64=contacts.get_verify_key)

    # Initialize background agents with the MODEL MANAGER (not a fixed llm).
    # With lazy one-at-a-time loading there is no single persistent instance to
    # hand them; instead they fetch the active model from the manager at call
    # time, so they always use whatever is currently loaded and never hold a
    # reference to a model that has been unloaded by a switch.
    sentinel = Sentinel(model_manager, bus, policy)
    curator = Curator(model_manager, bus, policy, graph, kb)
    
    install_shutdown(p2p, sentinel, curator) # Updated shutdown call

    def get_trusted_vk(pid: str):
        from nacl.signing import VerifyKey
        vk_b64 = contacts.get_verify_key(pid)
        return VerifyKey(base64.b64decode(vk_b64)) if vk_b64 else None

    session_manager = SessionManager(p2p, ed_sk, get_trusted_vk)
    kairos_protocol = Kairos(session_manager, contacts)
    # Fact sync over the mesh is disabled: it sent approved personal facts to
    # every peer on the relay and applied facts from anyone. No SyncService is
    # created, so nothing is sent and inbound crdt_ops have no handler.
    sync_service = None

    tools = AsyncToolRegistry(kb, cfg, peer_client=p2p)
    
    # Agent factory fetches the current LLM on demand. get_active() is async
    # (it lazily loads the active model if not resident), so the factory is
    # async too; the UI awaits it once per turn.
    async def agent_factory():
        llm_current = await model_manager.get_active()
        return ReActAgent(
            llm_current, tools, mem, kb, graph, cfg.assistant.system_prompt, 
            cfg.assistant.max_reasoning_steps, inbox=inbox,
            user_profile=user_profile, style_adapter=style_adapter,
            distill_facts=cfg.assistant.distill_facts, feedback_store=feedback_store
        )

    consent_broker = ConsentBroker()

    CONSENT_TIMEOUT_SEC = 120

    async def consent_cb(sender_id: str, session_id: str, consent_obj: dict) -> bool:
        # Shown in Contacts & Collaboration > Incoming collaboration requests,
        # where the user approves or declines; no answer in time = declined.
        req_id = f"{session_id}-{uuid.uuid4().hex[:6]}"
        contact = contacts.get_contact(sender_id)
        fpr = ""
        if contact and contact[2]:
            try:
                from nacl.signing import VerifyKey
                fpr = verify_key_fingerprint(VerifyKey(base64.b64decode(contact[2])))
            except Exception:  # noqa: BLE001
                fpr = "(invalid key)"
        fut = consent_broker.create(req_id, {
            "peer": sender_id, "alias": contact[0] if contact else "", "fingerprint": fpr,
            "scope": consent_obj.get("scope"), "session_id": session_id,
            "exp": consent_obj.get("exp"),  # when the session's consent token expires
        }, timeout_sec=CONSENT_TIMEOUT_SEC)
        await bus.publish("suggestions", {"type": "consent_request", "text": (
            f"Collaboration request from {contact[0] if contact else sender_id}: open "
            f"Contacts & Collaboration to approve or decline (expires in {CONSENT_TIMEOUT_SEC}s)")})
        try:
            return bool(await asyncio.wait_for(fut, timeout=CONSENT_TIMEOUT_SEC))
        except asyncio.TimeoutError:
            return False
        finally:
            consent_broker.discard(req_id)

    session_manager.on_consent_request = consent_cb

    session_exec = SessionExec(session_manager)
    session_exec.register_kb(kb)
    session_exec.register_config(cfg)

    # Peer "ask": a trusted collaborator's assistant can ask this one a question
    # (answered in a separate memory, under the consent scope), and the Contacts
    # panel shows the session log of asks, answers and tool results.
    peer_log = PeerLog()
    peer_log.peer_of = lambda sid: getattr(session_manager.sessions.get(sid), "peer_id", "")
    peer_ask = PeerAskService(session_manager, peer_id, model_manager.get_active, tools, cfg,
                              kb=kb, log=peer_log,
                              consent_for=getattr(session_exec, "consent_for", None))
    session_exec.log, session_exec.ask_service = peer_log, peer_ask

    # Peer collaboration starts with the GUI server (on its event loop, the one
    # chat turns use) when collab.collab_enabled is on; see mesh/runtime.py.
    mesh = MeshRuntime(cfg, p2p, session_manager)

    # The proactive agents run on the GUI server's event loop, started and
    # stopped with it (like the mesh). Tasks created on this module's loop
    # froze as soon as run_until_complete returned, so they never suggested
    # anything after their first step.
    # Assistant settings can turn them on and off live (always on the server
    # loop); the controller keeps at most one task per agent.
    proactive = ProactiveController({"sentinel": sentinel, "curator": curator}, policy,
                                    env_off=(PROACTIVE_ENV == "0"))

    def sync_assistant_runtime():
        """Copy saved Assistant settings into objects built from them at
        startup (the policy and the web page cache)."""
        a = cfg.assistant
        policy.quiet_hours = tuple(a.quiet_hours)
        policy.suggestions_per_min = int(a.suggestions_per_min)
        tools.cache.ttl = timedelta(minutes=int(a.web_cache_ttl_min))

    @contextlib.asynccontextmanager
    async def app_lifespan(app=None):
        if proactive_enabled:
            await proactive.set(True)
        try:
            async with mesh.lifespan(app):
                yield
        finally:
            await proactive.aclose()

    async def subscribe_suggestions():
        q = asyncio.Queue()
        await bus.subscribe("suggestions", q.put)
        while True:
            event = await q.get()
            yield event.get("text", "...")

    identity = (peer_id, verify_key_b64(ed_vk), verify_key_fingerprint(ed_vk))
    model_names = model_manager.list_models()

    async def switch_model_cb(name: str) -> str:
        # switch_model is async: it unloads the current model (waiting for any
        # in-flight inference) and the next get_active() lazily loads the new
        # one. Background agents read the active model from the manager at call
        # time, so there is no set_llm to update here.
        ok = await model_manager.switch_model(name)
        if not ok:
            return f"Unknown model: {name}"
        return f"Switched to: {name} (loads on next use)"

    return launch_gui(
        block=block,
        agent_factory=agent_factory,
        subscribe_suggestions=subscribe_suggestions,
        contacts=contacts,
        kairos=kairos_protocol,
        inbox=inbox,
        graph=graph,
        sync_service=sync_service,
        broker=consent_broker,
        identity=identity,
        feedback_store=feedback_store,
        style_adapter=style_adapter,
        model_names=model_names,
        on_switch_model=switch_model_cb,
        cfg=cfg,
        policy=policy,
        ask_service=peer_ask,
        peer_log=peer_log,
        lifespan=app_lifespan,
        mesh=mesh,
        get_active_model=model_manager.active_name,
        proactive_enabled=proactive_enabled,
        assistant_hooks={"sync": sync_assistant_runtime, "proactive": proactive.set,
                         "running": proactive.running},
    )

def main():
    """The Windows exe started without a console opens in its own window when
    the WebView2 Runtime is installed (ui/desktop.py). Otherwise, and when run
    from source, Aegis starts as before: console window plus the browser."""
    if desktop.use_window():
        port = int(os.getenv("AEGIS_GUI_PORT", "7860"))
        if not desktop.hold_instance(port):
            desktop.message_box(f"Aegis is already running at http://127.0.0.1:{port}\n\n"
                                "To run a second copy, start it from its own folder with "
                                "AEGIS_GUI_PORT set to another port.")
            return
        app = {}

        def start():
            app["demo"] = _run(block=False)
            return f"http://127.0.0.1:{port}/"

        def close():
            if app.get("demo") is not None:
                app["demo"].close()   # runs the server's shutdown (mesh, proactive agents)

        result = desktop.run_window(start, close)
        if result != "fallback":
            desktop.exit_now(1 if result == "failed" else 0)
        print("[window] WebView2 did not start; opening in the browser instead.")
    desktop.attach_console()
    port = int(os.getenv("AEGIS_GUI_PORT", "7860"))
    if not desktop.hold_instance(port):   # True if window mode already took it
        desktop.already_running_console(port)
        return
    _run()

if __name__ == "__main__":
    main()