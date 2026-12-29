"""Starts, stops and live-reconfigures peer collaboration (the mesh) for one
Aegis process.

- collab.collab_enabled: connect to the relay in the background (P2P),
  retrying with backoff; a missing relay never blocks or crashes the app.
- collab.host_relay (only while collaboration is on): also run the nexus
  relay (src/nexus_server.py) in this process, on its own thread and event
  loop, on collab.relay_host and the port of the relay URL.

apply() brings the running state in line with cfg.collab at any time, so the
settings panel changes take effect without a restart. In the GUI, the mesh
runs on Gradio's server event loop (lifespan() is passed to launch_gui), the
same loop as chat turns, so the model and its locks are never used from two
loops; apply_threadsafe() lets a worker thread schedule onto it.
main_headless awaits start()/stop() directly.
"""
import asyncio, concurrent.futures, contextlib, os, threading, time
from typing import Optional
from urllib.parse import urlparse

from ..core.config import effective_nexus_url


def _can_bind(host: str, port: int) -> bool:
    import socket
    s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        s.bind((host, port))
        return True
    except OSError:
        return False
    finally:
        s.close()


class RelayThread:
    """The nexus relay served by uvicorn on a daemon thread."""

    START_TIMEOUT_SEC = 5.0
    STOP_TIMEOUT_SEC = 5.0

    def __init__(self, host: str, port: int, state_path: str = ""):
        self.host, self.port, self.state_path = host, port, state_path
        self.server = None
        self.thread: Optional[threading.Thread] = None
        self.error = ""

    @property
    def running(self) -> bool:
        return bool(self.thread and self.thread.is_alive() and self.server and self.server.started)

    def start(self) -> bool:
        """Start serving; blocks until it is listening (True) or has failed
        (False, reason in .error). Call from a worker thread, not the loop."""
        import uvicorn
        from ..nexus_server import app, mgr, MAX_FRAME_BYTES, DEFAULT_STATE_PATH
        mgr.set_state_path(self.state_path or DEFAULT_STATE_PATH)
        # Explicit protocol/loop choices: no "auto" lookups by name, so the
        # frozen exe needs only the modules listed in assistant_gui.spec.
        config = uvicorn.Config(app, host=self.host, port=self.port, log_level="warning",
                                http="h11", ws="websockets", loop="asyncio", lifespan="off",
                                ws_max_size=MAX_FRAME_BYTES)
        self.server = uvicorn.Server(config)
        self.error = ""

        def _run():
            try:
                self.server.run()
            except BaseException as e:  # noqa: BLE001  uvicorn sys.exit()s if the port is taken
                self.error = f"{type(e).__name__}: {e}"
            if not self.server.started and (isinstance(self.error, str) and
                                            (not self.error or self.error.startswith("SystemExit"))):
                # uvicorn logs the bind error and exits; say what it means.
                self.error = (f"port {self.port} is already in use on {self.host} "
                              "(another program, or another Aegis, is using it)"
                              if not _can_bind(self.host, self.port) else
                              f"could not listen on {self.host}:{self.port}")

        self.thread = threading.Thread(target=_run, name="aegis-relay", daemon=True)
        self.thread.start()
        deadline = time.monotonic() + self.START_TIMEOUT_SEC
        while time.monotonic() < deadline:
            if self.server.started:
                print(f"[mesh] hosting relay on {self.host}:{self.port}")
                return True
            if not self.thread.is_alive():
                break
            time.sleep(0.05)
        if not self.error:
            self.error = "did not start in time"
        print(f"[mesh] relay could not start on {self.host}:{self.port}: {self.error}")
        self.stop()
        return False

    def stop(self) -> bool:
        """Stop and join; True once the listener is gone."""
        if self.server is not None:
            self.server.should_exit = True
        if self.thread is not None:
            self.thread.join(self.STOP_TIMEOUT_SEC)
            if self.thread.is_alive():
                print(f"[mesh] relay on {self.host}:{self.port} did not stop in time")
                return False
        return True


class MeshRuntime:
    def __init__(self, cfg, p2p, sessions):
        self.cfg, self.p2p, self.sessions = cfg, p2p, sessions
        self.relay: Optional[RelayThread] = None
        self._stuck: list = []  # old relays whose thread did not exit; retried
        self.error = ""  # last relay/start problem, shown by the panel
        self._maint: Optional[asyncio.Task] = None
        self._loop: Optional[asyncio.AbstractEventLoop] = None
        self._lock: Optional[asyncio.Lock] = None
        self._started = False

    # --- helpers ----------------------------------------------------------
    def _url(self) -> str:
        return effective_nexus_url(self.cfg)

    @staticmethod
    def _port(url: str) -> int:
        try:
            return urlparse(url).port or 7861
        except ValueError:
            return 7861

    def _state_path(self) -> str:
        # Peer id -> key bindings persist beside the app's data.
        base = os.path.dirname(self.cfg.paths.keys_dir.rstrip("/\\")) or "data"
        return os.path.join(base, "relay_owners.json")

    def _p2p_running(self) -> bool:
        t = getattr(self.p2p, "_task", None)
        return t is not None and not t.done()

    # --- lifecycle --------------------------------------------------------
    async def start(self):
        self._loop = asyncio.get_running_loop()
        self._lock = asyncio.Lock()
        self._started = True
        if not self.cfg.collab.collab_enabled:
            print("[mesh] collaboration is off (collab.collab_enabled: false)")
        await self.apply()

    async def apply(self):
        """Make the running mesh match cfg.collab (start, stop or restart the
        relay and the P2P connection as needed). Safe to call repeatedly."""
        if self._lock is None:
            self._lock = asyncio.Lock()
        async with self._lock:
            c = self.cfg.collab
            url = self._url()
            want_on = bool(c.collab_enabled)
            want_relay = want_on and bool(c.host_relay)
            relay_key = ((c.relay_host or "127.0.0.1"), self._port(url))
            loop = asyncio.get_running_loop()

            # Retry old relays that did not stop before; keep them until gone.
            if self._stuck:
                still = []
                for old in self._stuck:
                    if not await loop.run_in_executor(None, old.stop):
                        still.append(old)
                self._stuck = still

            # Relay: stop if no longer wanted or its address changed.
            if self.relay is not None and (not want_relay or (self.relay.host, self.relay.port) != relay_key):
                relay, self.relay = self.relay, None
                gone = await loop.run_in_executor(None, relay.stop)
                print(f"[mesh] relay on {relay.host}:{relay.port} stopped")
                if not gone:
                    self._stuck.append(relay)
            if want_relay and self.relay is None:
                relay = RelayThread(relay_key[0], relay_key[1], self._state_path())
                ok = await loop.run_in_executor(None, relay.start)
                if ok:
                    self.relay, self.error = relay, ""
                else:
                    self.error = f"relay failed to start on {relay.host}:{relay.port}: {relay.error}"
            elif not want_relay and self.error.startswith(("relay failed", "old relay")):
                self.error = ""

            # P2P connection.
            if not want_on:
                if self._p2p_running():
                    await self.p2p.stop()
                    self.sessions.end_all("collaboration turned off")
                if self._maint is not None:
                    self._maint.cancel()
                    with contextlib.suppress(asyncio.CancelledError, Exception):
                        await self._maint
                    self._maint = None
                return
            if self.p2p.nexus != url.rstrip("/"):
                if self._p2p_running():
                    await self.p2p.stop()
                self.p2p.nexus = url.rstrip("/")
            if not self._p2p_running():
                self.p2p.start()
            if self._maint is None:
                self._maint = asyncio.create_task(self.sessions.start_maintenance())

    async def stop(self):
        """App shutdown: stop everything (does not change the settings)."""
        if self._maint is not None:
            self._maint.cancel()
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await self._maint
            self._maint = None
        if self._p2p_running():
            await self.p2p.stop()
        loop = asyncio.get_running_loop()
        if self.relay is not None:
            relay, self.relay = self.relay, None
            await loop.run_in_executor(None, relay.stop)
        for old in self._stuck:
            await loop.run_in_executor(None, old.stop)
        self._stuck = []

    @contextlib.asynccontextmanager
    async def lifespan(self, _app=None):
        """FastAPI lifespan: start with the GUI server, stop when it stops."""
        await self.start()
        try:
            yield
        finally:
            await self.stop()

    # --- settings panel API -----------------------------------------------
    async def update_collab_settings(self, enabled: bool, host_relay: bool,
                                     nexus_url: str, relay_host: str,
                                     path: str = "config.yaml") -> str:
        """Validate, save (config.yaml), update cfg.collab and apply live.
        Raises ValueError (nothing changed) on bad input. Returns the saved path."""
        from ..core.config import update_collab_settings
        saved = update_collab_settings(self.cfg, None, enabled, host_relay, nexus_url, relay_host, path)
        if self._started:
            await self.apply()
        return saved

    def apply_threadsafe(self, timeout: float = 15.0) -> str:
        """Apply cfg.collab from any thread. On the mesh loop itself it only
        schedules the change (it cannot wait there). Returns status()["text"]."""
        loop = self._loop
        if not self._started or loop is None or loop.is_closed():
            return self.status()["text"]  # applied when the mesh starts
        try:
            running = asyncio.get_running_loop()
        except RuntimeError:
            running = None
        if running is loop:
            loop.create_task(self.apply())
        else:
            try:
                asyncio.run_coroutine_threadsafe(self.apply(), loop).result(timeout)
            except concurrent.futures.TimeoutError:
                # Saved already; the change keeps applying on the mesh loop.
                return "Saved; still applying...\n" + self.status()["text"]
        return self.status()["text"]

    def status(self) -> dict:
        """Current state for the panel; cheap and safe from any thread."""
        c = self.cfg.collab
        url = self._url()
        enabled = bool(c.collab_enabled)
        online = bool(enabled and self.p2p.connected)
        relay = self.relay
        relay_running = bool(relay is not None and relay.running)
        peers = len(list(self.p2p.peers)) if online else 0
        overridden = bool((os.getenv("AEGIS_NEXUS_URL") or "").strip())
        lines = []
        if not enabled:
            lines.append("Offline (collaboration is off)")
        elif online:
            lines.append(f"Online: connected to {url} as {self.p2p.peer_id}, "
                         f"{peers} peer{'s' if peers != 1 else ''}")
        else:
            lines.append(f"Connecting to {url} (retrying)")
        if relay_running:
            lines.append(f"Relay running on {relay.host}:{relay.port}")
        elif enabled and c.host_relay:
            lines.append("Relay not running")
        else:
            lines.append("Relay off")
        if overridden:
            lines.append("Note: the AEGIS_NEXUS_URL environment variable overrides the relay URL setting")
        stuck = [r for r in self._stuck if r.thread is not None and r.thread.is_alive()]
        for r in stuck:
            lines.append(f"Warning: old relay on {r.host}:{r.port} has not stopped yet")
        if self.error:
            lines.append(f"Error: {self.error}")
        return {
            "enabled": enabled, "online": online, "relay_running": relay_running,
            "nexus_url": url, "relay_host": c.relay_host, "peers": peers,
            "error": self.error, "nexus_overridden": overridden,
            "stuck_relays": [f"{r.host}:{r.port}" for r in stuck], "text": "\n".join(lines),
        }
