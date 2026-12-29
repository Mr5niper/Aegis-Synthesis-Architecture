import asyncio, json, base64
import websockets
from typing import Dict, List, Callable, Awaitable, Optional
from nacl.public import PrivateKey as CurvePriv, PublicKey as CurvePub, Box
from nacl.signing import SigningKey
from nacl.utils import random as nacl_random
from ..secure.crypto import ed25519_to_curve25519, curve_pub_b64_from_verify_b64, b64, b64d

class P2P:
    """Connection to the nexus relay. start() runs a background loop that
    connects, announces this node's encryption key and listens; when the relay
    is missing or drops, it retries with backoff (it never raises into the
    app). stop() ends it cleanly.

    trusted_vk_b64(peer_id) -> the Ed25519 verify key (base64) of a TRUSTED
    contact, or None. A trusted contact's encryption key is derived from it, so
    it never depends on a relay announcement, and an envelope or announcement
    claiming to be that peer with a different key is dropped."""

    _BACKOFF_MAX = 30.0
    # Matches the relay's frame cap (nexus_server.MAX_FRAME_BYTES).
    _MAX_FRAME_BYTES = 256 * 1024
    # Most envelopes handled at once; more are dropped (a flood from the relay
    # or a peer cannot pile up unbounded tasks).
    _MAX_HANDLER_TASKS = 32
    # Types only the relay itself sends (a forwarded envelope carries "from").
    _RELAY_TYPES = ("challenge", "auth_ok", "auth_failed", "peer_update", "pubkey")

    def __init__(self, peer_id: str, nexus_url: str, ed_sk: SigningKey,
                 trusted_vk_b64: Optional[Callable[[str], Optional[str]]] = None):
        self.peer_id, self.nexus, self.ws = peer_id, nexus_url.rstrip("/"), None
        self.peers: List[str] = []
        self.peer_curve_pubs: Dict[str, str] = {}
        self.msg_handlers: Dict[str, Callable[[dict], Awaitable[None]]] = {}
        self.ed_sk, self.ed_vk = ed_sk, ed_sk.verify_key
        self.curve_sk, self.curve_pk = ed25519_to_curve25519(self.ed_sk, self.ed_vk)
        self.trusted_vk_b64 = trusted_vk_b64
        self._task: Optional[asyncio.Task] = None
        self._stopping = False
        self._handler_tasks: set = set()

    @property
    def connected(self) -> bool:
        return self.ws is not None

    async def connect(self):
        """Start the background connection loop (name kept for callers).
        Returns at once; a missing relay is retried in the background."""
        self.start()

    def start(self):
        if self._task is None or self._task.done():
            self._stopping = False
            self._task = asyncio.create_task(self._run())

    async def stop(self):
        self._stopping = True
        ws, self.ws = self.ws, None
        if ws is not None:
            try: await ws.close()
            except Exception: pass
        if self._task is not None:
            self._task.cancel()
            try: await self._task
            except (asyncio.CancelledError, Exception): pass
            self._task = None
        for task in list(self._handler_tasks):
            task.cancel()
        print("[mesh] stopped")

    async def _run(self):
        uri = f"{self.nexus}/ws/{self.peer_id}"
        delay = 1.0
        while not self._stopping:
            try:
                ws = await websockets.connect(uri, open_timeout=10, ping_interval=20, ping_timeout=20,
                                              max_size=self._MAX_FRAME_BYTES)
            except asyncio.CancelledError:
                raise
            except Exception as e:  # noqa: BLE001  relay missing, refused, bad URL ...
                print(f"[mesh] relay {self.nexus} not reachable ({type(e).__name__}: {e}); retrying in {delay:.0f}s")
            else:
                self.ws = ws
                delay = 1.0
                print(f"[mesh] connected to {self.nexus} as {self.peer_id}")
                try:
                    await self._announce_pubkey()
                    await self._listen(ws)
                    print("[mesh] relay closed the connection")
                except asyncio.CancelledError:
                    raise
                except Exception as e:  # noqa: BLE001
                    print(f"[mesh] connection lost ({type(e).__name__}: {e})")
                finally:
                    if self.ws is ws:
                        self.ws = None
                    self.peers = []
                    try: await ws.close()
                    except Exception: pass
            if self._stopping:
                break
            await asyncio.sleep(delay)
            delay = min(delay * 2, self._BACKOFF_MAX)

    async def _answer_challenge(self, nonce: str):
        """Prove to the relay that this node owns its peer id: sign the relay's
        nonce with the Ed25519 key (format: nexus_server.auth_message)."""
        msg = f"aegis-relay-auth:{self.peer_id}:{nonce}".encode()
        await self.ws.send(json.dumps({"type": "auth", "verify_key": b64(bytes(self.ed_vk)),
                                       "sig": b64(self.ed_sk.sign(msg).signature)}))
        await self._announce_pubkey()

    async def _announce_pubkey(self):
        if self.ws: await self.ws.send(json.dumps({"type": "pubkey", "pubkey": b64(bytes(self.curve_pk))}))

    def _trusted_pub(self, peer: str) -> Optional[str]:
        """Encryption key derived from a trusted contact's verify key, or None."""
        if not self.trusted_vk_b64 or not peer:
            return None
        try:
            vk = self.trusted_vk_b64(peer)
            return curve_pub_b64_from_verify_b64(vk) if vk else None
        except Exception:  # noqa: BLE001  bad stored key
            return None

    async def _listen(self, ws):
        # Ends when the socket closes; ConnectionClosedError propagates to
        # _run, which reconnects. A bad message never kills the listener.
        async for raw in ws:
            try:
                msg = json.loads(raw)
                t = msg.get("type")
                if t in self._RELAY_TYPES and "from" in msg:
                    continue  # control types only count from the relay itself, never forwarded
                if t == "challenge":
                    await self._answer_challenge(str(msg.get("nonce", "")))
                elif t == "auth_failed":
                    print(f"[mesh] relay refused peer id {self.peer_id}: another key already owns it")
                elif t == "peer_update":
                    old = set(self.peers)
                    self.peers = [p for p in msg.get("peers", []) if p != self.peer_id]
                    # A peer that joined after our announcement never saw our
                    # key: announce again whenever someone new appears.
                    if set(self.peers) - old:
                        await self._announce_pubkey()
                elif t == "pubkey":
                    peer, pub = msg.get("peer"), msg.get("pubkey")
                    if not peer or not pub or peer == self.peer_id:
                        continue
                    trusted = self._trusted_pub(peer)
                    if trusted and trusted != pub:
                        print(f"[mesh] ignoring key announced for {peer}: not the trusted contact's key")
                        continue
                    self.peer_curve_pubs[peer] = pub
                elif (h := self.msg_handlers.get(t)):
                    if "ciphertext" in msg:
                        sender = msg.get("from", "")
                        trusted = self._trusted_pub(sender)
                        if trusted and msg.get("sender_pub") != trusted:
                            print(f"[mesh] dropped {t} claiming to be from {sender}: wrong key")
                            continue
                    # Run each handler as its own task: an invite waits up to
                    # minutes for the owner's approval, and the listener must
                    # keep reading (other peers, keys, session traffic) meanwhile.
                    if len(self._handler_tasks) >= self._MAX_HANDLER_TASKS:
                        print(f"[mesh] busy: dropped {t} from {msg.get('from', '?')}")
                        continue
                    task = asyncio.create_task(self._run_handler(t, h, msg))
                    self._handler_tasks.add(task)
                    task.add_done_callback(self._handler_tasks.discard)
            except asyncio.CancelledError:
                raise
            except Exception as e:  # noqa: BLE001
                print(f"[mesh] bad message ignored ({type(e).__name__}: {e})")

    async def _run_handler(self, t: str, h, msg: dict):
        try:
            await h(msg)
        except asyncio.CancelledError:
            raise
        except Exception as e:  # noqa: BLE001  malformed payload, peer gone ...
            print(f"[mesh] {t} from {msg.get('from', '?')} failed ({type(e).__name__}: {e})")

    def on(self, msg_type: str, handler: Callable[[dict], Awaitable[None]]): self.msg_handlers[msg_type] = handler

    def _box_for(self, peer: str) -> Box | None:
        if (pk_b64 := self._trusted_pub(peer) or self.peer_curve_pubs.get(peer)):
            return Box(self.curve_sk, CurvePub(b64d(pk_b64)))
        return None

    async def send_encrypted(self, to_peer: str, msg_type: str, payload: dict):
        """None when sent, else an "Error: ..." string (never raises)."""
        if not self.ws: return "Error: not connected"
        if not (box := self._box_for(to_peer)): return f"Error: peer key for {to_peer} unknown"
        nonce = nacl_random(Box.NONCE_SIZE)
        ct = box.encrypt(json.dumps(payload).encode(), nonce).ciphertext
        envelope = {"to": to_peer, "type": msg_type, "nonce": b64(nonce), "ciphertext": b64(ct), "sender_pub": b64(bytes(self.curve_pk))}
        try:
            await self.ws.send(json.dumps(envelope))
        except Exception as e:  # noqa: BLE001  socket dropped mid-send
            return f"Error: not connected ({type(e).__name__})"
        return None

    def decrypt_from(self, sender_pub_b64: str, nonce_b64: str, ct_b64: str) -> dict | None:
        try:
            box = Box(self.curve_sk, CurvePub(b64d(sender_pub_b64)))
            return json.loads(box.decrypt(b64d(ct_b64), b64d(nonce_b64)))
        except Exception: return None
