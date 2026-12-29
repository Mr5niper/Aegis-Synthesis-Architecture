# The Aegis Nexus relay. Aegis can host it in-process (collab.host_relay in
# config.yaml), or run it on its own:
#   python -m src.nexus_server [--host 127.0.0.1] [--port 7861] [--state PATH]
# (Through the uvicorn CLI instead, add --ws-max-size 262144 for the frame
# cap; the owner map then uses $AEGIS_RELAY_STATE or data/relay_owners.json.)
# It listens on 127.0.0.1 (this machine only) unless --host says otherwise,
# e.g. --host 0.0.0.0 to accept peers from the LAN (open the port in the
# firewall only if you mean to).
#
# Connecting: the relay sends {"type":"challenge","nonce":<b64>}; the client
# answers {"type":"auth","verify_key":<b64>,"sig":<b64 of Ed25519 signature
# over b"aegis-relay-auth:" + peer_id + ":" + nonce>}. The first key that
# proves itself for a peer id owns that id for the relay's lifetime; a later
# connection for the id is accepted only with the same key (it then replaces
# the old socket, e.g. after a network drop). Anyone else is refused and the
# connected peer is left alone. The id -> key bindings are saved in a small
# JSON file (--state, default data/relay_owners.json), so an id stays bound to
# its key across relay restarts (at most MAX_OWNERS ids). Between peers the
# relay forwards only session traffic (kairos_*); it cannot read it (end-to-end
# encrypted).
from fastapi import FastAPI, WebSocket, WebSocketDisconnect
from fastapi.responses import JSONResponse
from typing import Dict
import asyncio, base64, contextlib, json, os, time
import uvicorn
from nacl.signing import VerifyKey


@contextlib.asynccontextmanager
async def _lifespan(_app):
    # Started by a server that runs the app's lifespan (python -m / uvicorn
    # CLI) without a state path chosen yet: use the default, so id -> key
    # bindings always persist. (The hosted relay sets its own path and runs
    # without lifespan.)
    if not mgr.state_path:
        mgr.set_state_path(os.getenv("AEGIS_RELAY_STATE") or DEFAULT_STATE_PATH)
    yield

app = FastAPI(title="Aegis Nexus Relay", lifespan=_lifespan)

# Largest frame the relay accepts and forwards (also passed to uvicorn as
# ws_max_size). Asks, answers and fetched pages are far below this.
MAX_FRAME_BYTES = 256 * 1024
# Per-connection rate limit: a burst of RATE_BURST frames, refilled at
# RATE_PER_SEC. Frames over the limit are dropped, not forwarded.
RATE_PER_SEC = 20.0
RATE_BURST = 60
AUTH_TIMEOUT_SEC = 10.0
DEFAULT_STATE_PATH = os.path.join("data", "relay_owners.json")
# Message types one peer may send to another through the relay. Everything
# else (in particular the relay's own control types) is dropped.
# (Fact sync, crdt_ops, is disabled and not forwarded.)
FORWARD_PREFIXES = ("kairos_",)
FORWARD_TYPES = ()
# Most peer ids the relay binds; new ids past this are refused.
MAX_OWNERS = 1000


def forwardable(msg_type) -> bool:
    return isinstance(msg_type, str) and (msg_type in FORWARD_TYPES or msg_type.startswith(FORWARD_PREFIXES))


def auth_message(peer_id: str, nonce_b64: str) -> bytes:
    """The bytes a client signs to prove it owns peer_id's key."""
    return f"aegis-relay-auth:{peer_id}:{nonce_b64}".encode()


class Manager:
    def __init__(self):
        self.conns: Dict[str, WebSocket] = {}
        # Last encryption key each connected peer announced, so a peer that
        # joins later is told the keys of those already here.
        self.pubkeys: Dict[str, str] = {}
        # peer id -> the Ed25519 verify key (b64) that first proved it,
        # persisted to state_path (see set_state_path).
        self.owners: Dict[str, str] = {}
        self.state_path: str = ""

    def set_state_path(self, path: str):
        """Load the saved id -> key bindings from path (and save there)."""
        self.state_path = path or ""
        if not self.state_path:
            return
        try:
            with open(self.state_path, "r", encoding="utf-8") as f:
                data = json.load(f)
            if isinstance(data, dict):
                self.owners.update({str(k): str(v) for k, v in data.items()})
        except FileNotFoundError:
            pass
        except Exception as e:  # noqa: BLE001  corrupt file: keep what we have
            print(f"[relay] could not read {self.state_path} ({type(e).__name__}: {e})")

    def claim(self, pid: str, vk_b64: str) -> bool:
        """True if vk_b64 owns pid (binding and saving it on first use)."""
        owner = self.owners.get(pid)
        if owner is not None:
            return owner == vk_b64
        if len(self.owners) >= MAX_OWNERS:
            print(f"[relay] refused new peer id {pid}: {MAX_OWNERS} ids already bound")
            return False
        self.owners[pid] = vk_b64
        if self.state_path:
            try:
                os.makedirs(os.path.dirname(self.state_path) or ".", exist_ok=True)
                tmp = self.state_path + ".tmp"
                with open(tmp, "w", encoding="utf-8") as f:
                    json.dump(self.owners, f)
                os.replace(tmp, self.state_path)
            except Exception as e:  # noqa: BLE001
                print(f"[relay] could not save {self.state_path} ({type(e).__name__}: {e})")
        return True

    async def connect(self, pid: str, ws: WebSocket):
        old = self.conns.get(pid)
        self.conns[pid] = ws
        if old is not None and old is not ws:
            # Same key reconnecting (e.g. the old socket is half-dead).
            try: await old.close()
            except Exception: pass
        for peer, pub in list(self.pubkeys.items()):
            if peer != pid:
                await self._send(ws, {"type": "pubkey", "peer": peer, "pubkey": pub})
        await self._broadcast_peers()

    def disconnect(self, pid: str, ws: WebSocket) -> bool:
        # Only if this socket is still the peer's current one: a reconnect has
        # already replaced it otherwise, and that one must stay.
        if self.conns.get(pid) is ws:
            self.conns.pop(pid, None)
            self.pubkeys.pop(pid, None)
            return True
        return False

    async def _send(self, ws: WebSocket, data: dict):
        try:
            await ws.send_json(data)
        except Exception:
            pass  # that peer is going away; its own handler cleans up

    async def _broadcast(self, data: dict):
        for ws in list(self.conns.values()):
            await self._send(ws, data)

    async def _broadcast_peers(self):
        await self._broadcast({"type": "peer_update", "peers": list(self.conns.keys())})

    async def route(self, sender: str, message: dict):
        dst = message.get("to")
        if not dst or dst not in self.conns:
            return
        message["from"] = sender
        await self._send(self.conns[dst], message)

mgr = Manager()

@app.get("/health")
async def health_check():
    # Only the count: the peer ids would be a list of targets for anyone.
    return JSONResponse({"status": "healthy", "connected_peers": len(mgr.conns)})

@app.get("/")
async def root():
    return {"service": "Aegis Nexus Relay", "version": "1.1"}


async def _authenticate(ws: WebSocket, peer_id: str) -> bool:
    """Challenge the client to sign a fresh nonce with its Ed25519 key; True
    when it proves the key that owns peer_id (or claims an unowned id)."""
    nonce = base64.b64encode(os.urandom(32)).decode()
    await ws.send_json({"type": "challenge", "nonce": nonce})
    deadline = time.monotonic() + AUTH_TIMEOUT_SEC
    while True:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            return False
        raw = await asyncio.wait_for(ws.receive_text(), timeout=remaining)
        if len(raw) > MAX_FRAME_BYTES:
            return False
        try:
            msg = json.loads(raw)
        except ValueError:
            continue
        if not isinstance(msg, dict) or msg.get("type") != "auth":
            continue  # e.g. an early pubkey announcement: ignored until authed
        vk_b64, sig_b64 = msg.get("verify_key") or "", msg.get("sig") or ""
        try:
            VerifyKey(base64.b64decode(vk_b64)).verify(auth_message(peer_id, nonce), base64.b64decode(sig_b64))
        except Exception:
            return False
        return mgr.claim(peer_id, vk_b64)


@app.websocket("/ws/{peer_id}")
async def ws_endpoint(ws: WebSocket, peer_id: str):
    await ws.accept()
    try:
        authed = await _authenticate(ws, peer_id)
    except Exception:
        authed = False
    if not authed:
        await mgr._send(ws, {"type": "auth_failed"})
        try: await ws.close(code=4003)
        except Exception: pass
        return
    await mgr.connect(peer_id, ws)
    tokens, last = float(RATE_BURST), time.monotonic()
    try:
        while True:
            raw = await ws.receive_text()
            now = time.monotonic()
            tokens = min(RATE_BURST, tokens + (now - last) * RATE_PER_SEC); last = now
            if tokens < 1 or len(raw) > MAX_FRAME_BYTES:
                continue  # over the rate limit or too big: dropped, not forwarded
            tokens -= 1
            try:
                msg = json.loads(raw)
            except ValueError:
                continue  # not JSON: ignore the frame, keep the peer
            if not isinstance(msg, dict):
                continue
            if mgr.conns.get(peer_id) is not ws:
                break  # replaced by a newer connection with the same key
            if msg.get("type") == "pubkey":
                mgr.pubkeys[peer_id] = msg.get("pubkey")
                await mgr._broadcast({"type": "pubkey", "peer": peer_id, "pubkey": msg.get("pubkey")})
            elif forwardable(msg.get("type")):
                await mgr.route(peer_id, msg)
    except WebSocketDisconnect:
        pass
    except Exception:
        pass  # socket error: drop this connection
    finally:
        if mgr.disconnect(peer_id, ws):
            await mgr._broadcast_peers()


def run(host: str = "127.0.0.1", port: int = 7861, state_path: str = DEFAULT_STATE_PATH):
    mgr.set_state_path(state_path)
    uvicorn.run(app, host=host, port=port, ws_max_size=MAX_FRAME_BYTES)

if __name__ == "__main__":
    import argparse
    ap = argparse.ArgumentParser(description="Aegis Nexus relay")
    ap.add_argument("--host", default="127.0.0.1", help="interface to listen on (default 127.0.0.1; 0.0.0.0 = LAN)")
    ap.add_argument("--port", type=int, default=7861)
    ap.add_argument("--state", default=DEFAULT_STATE_PATH,
                    help="JSON file keeping peer id -> key bindings (default data/relay_owners.json)")
    a = ap.parse_args()
    run(a.host, a.port, a.state)
