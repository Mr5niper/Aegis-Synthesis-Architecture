import asyncio, json, base64, uuid, time
from typing import Dict, Optional, Callable, Awaitable
from nacl.public import PrivateKey as CurvePriv, PublicKey as CurvePub, Box
from nacl.utils import random as nacl_random
from .p2p import P2P
from ..secure.crypto import b64, b64d
from ..secure.consent import ConsentToken, sha256_hex, valid_scope
from nacl.signing import SigningKey, VerifyKey

class Session:
    def __init__(self, sid: str, peer: str, priv: CurvePriv, pub: CurvePub, consent: dict):
        self.session_id, self.peer_id, self.box, self.consent, self.created_at = sid, peer, Box(priv, pub), consent, time.time()
        # Replay protection: every message this side sends carries the next
        # seq; a received seq must be higher than the last one accepted.
        self.send_seq, self.recv_seq = 0, 0

class SessionManager:
    def __init__(self, p2p: P2P, own_sk: SigningKey, contacts_verify: Callable[[str], Optional[VerifyKey]]):
        self.p2p, self.own_sk, self.get_peer_verify = p2p, own_sk, contacts_verify
        self.sessions: Dict[str, Session] = {}
        self.p2p.on("kairos_invite", self._on_invite); self.p2p.on("kairos_accept", self._on_accept)
        self.p2p.on("kairos_reject", self._on_reject); self.p2p.on("kairos_session_msg", self._on_session_msg)
        self._pending_inv: Dict[str, tuple] = {}
        # Invite session ids already seen -> token exp. A replayed invite is
        # ignored (the owner is not prompted again) until it would expire anyway.
        self._seen_invites: Dict[str, int] = {}
        self.on_consent_request: Optional[Callable[[str, str, dict], Awaitable[bool]]] = None
        self.on_session_message: Optional[Callable[[str, dict], Awaitable[None]]] = None

    async def start_maintenance(self, max_age_sec: int = 1800):
        while True:
            await asyncio.sleep(60)
            now = time.time()
            stale = [sid for sid, s in self.sessions.items()
                     if now - s.created_at > max_age_sec or int((s.consent or {}).get("exp", 0)) < now]
            for sid in stale:
                self.sessions.pop(sid, None)
            for sid in [s for s, exp in self._seen_invites.items() if exp < now]:
                self._seen_invites.pop(sid, None)

    # How long the inviter waits for the other owner to approve. Longer than
    # the receiver's approval prompt (120s), so a late approval still lands.
    ACCEPT_TIMEOUT_SEC = 150
    # Longest session an invite may ask for, measured by the RECEIVER's clock
    # (plus a little skew): a crafted far-future exp is refused.
    MAX_TOKEN_TTL_SEC = 15 * 60
    CLOCK_SKEW_SEC = 60

    def end_all(self, reason: str = "collaboration turned off"):
        """Drop every session and fail pending invites (collaboration was
        switched off). Their consent no longer lets anything run."""
        n = len(self.sessions)
        self.sessions.clear()
        for sid, (fut, _priv, _consent) in list(self._pending_inv.items()):
            if not fut.done():
                fut.set_exception(ConnectionError(reason))
        self._pending_inv.clear()
        if n:
            print(f"[mesh] ended {n} session(s): {reason}")

    async def initiate(self, peer_id: str, ctx: str, scope: dict, ttl_sec: int = 600,
                       accept_timeout: float | None = None) -> str:
        sid = f"ses-{uuid.uuid4().hex[:8]}"
        token = ConsentToken("1", sid, self.p2p.peer_id, peer_id, scope, sha256_hex(ctx), int(time.time())+ttl_sec)
        consent = token.sign(self.own_sk)
        eph_priv = CurvePriv.generate()
        fut = asyncio.get_running_loop().create_future()
        self._pending_inv[sid] = (fut, eph_priv, consent)
        try:
            err = await self.p2p.send_encrypted(peer_id, "kairos_invite", {"session_id": sid, "consent": consent, "eph_pub": b64(bytes(eph_priv.public_key))})
            if err: raise ConnectionError(err)
            if not await asyncio.wait_for(fut, timeout=accept_timeout or self.ACCEPT_TIMEOUT_SEC):
                raise PermissionError("Invite declined")
        finally:
            self._pending_inv.pop(sid, None)
        return sid

    async def _on_invite(self, env: dict):
        payload = self.p2p.decrypt_from(env["sender_pub"], env["nonce"], env["ciphertext"])
        if not payload: return
        peer_id, sid, consent, eph_pub = env["from"], payload["session_id"], payload["consent"], payload["eph_pub"]
        vk = self.get_peer_verify(peer_id)
        reject = lambda: self.p2p.send_encrypted(peer_id, "kairos_reject", {"session_id": sid})
        if not vk or not isinstance(consent, dict) or not ConsentToken.verify(vk, consent): return await reject()
        # The signed token must be for THIS invite, from this sender, to us; a
        # valid token copied from another session or peer is refused.
        if (consent.get("session_id") != sid or consent.get("initiator_id") != peer_id
                or consent.get("recipient_id") != self.p2p.peer_id or sid in self.sessions
                or not valid_scope(consent.get("scope"))):
            return await reject()
        try:
            too_long = int(consent.get("exp", 0)) > time.time() + self.MAX_TOKEN_TTL_SEC + self.CLOCK_SKEW_SEC
        except (TypeError, ValueError):
            too_long = True
        if too_long:
            print(f"[mesh] refused invite {sid} from {peer_id}: lifetime over {self.MAX_TOKEN_TTL_SEC // 60} min")
            return await reject()
        if sid in self._seen_invites:
            return  # replayed invite: already prompted (or answered) once
        self._seen_invites[sid] = int(consent.get("exp", 0))
        try:
            approved = await self.on_consent_request(peer_id, sid, consent) if self.on_consent_request else False
        except Exception as e:  # noqa: BLE001
            print(f"[mesh] consent prompt failed ({type(e).__name__}: {e}); declining")
            approved = False
        if not approved: return await reject()
        my_priv = CurvePriv.generate()
        self.sessions[sid] = Session(sid, peer_id, my_priv, CurvePub(b64d(eph_pub)), consent)
        await self.p2p.send_encrypted(peer_id, "kairos_accept", {"session_id": sid, "eph_pub": b64(bytes(my_priv.public_key))})

    async def _on_accept(self, env: dict):
        payload = self.p2p.decrypt_from(env["sender_pub"], env["nonce"], env["ciphertext"])
        if not payload: return
        sid, peer_pub_b64 = payload["session_id"], payload["eph_pub"]
        if not (pending := self._pending_inv.get(sid)): return
        fut, my_priv, consent = pending
        if env.get("from") != consent.get("recipient_id") or fut.done(): return
        self.sessions[sid] = Session(sid, env["from"], my_priv, CurvePub(b64d(peer_pub_b64)), consent)
        fut.set_result(True); self._pending_inv.pop(sid, None)

    async def _on_reject(self, env: dict):
        payload = self.p2p.decrypt_from(env["sender_pub"], env["nonce"], env["ciphertext"])
        if not payload: return
        if (pending := self._pending_inv.get(payload.get("session_id"))):
            if env.get("from") != pending[2].get("recipient_id") or pending[0].done(): return
            pending[0].set_result(False); self._pending_inv.pop(payload["session_id"], None)
    
    async def send_session(self, sid: str, payload: dict):
        """None when sent, else an "Error: ..." string (e.g. relay down).
        Raises ValueError for an unknown session."""
        if not (sess := self.sessions.get(sid)): raise ValueError("Unknown session")
        nonce = nacl_random(Box.NONCE_SIZE)
        ct = sess.box.encrypt(json.dumps(payload).encode(), nonce)
        sess.send_seq += 1
        return await self.p2p.send_encrypted(sess.peer_id, "kairos_session_msg", {"session_id": sid, "seq": sess.send_seq, "nonce_s": b64(nonce), "ciphertext_s": b64(ct.ciphertext)})

    async def _on_session_msg(self, env: dict):
        payload = self.p2p.decrypt_from(env["sender_pub"], env["nonce"], env["ciphertext"])
        if not payload or not (sess := self.sessions.get(payload.get("session_id"))): return
        if env.get("from") != sess.peer_id: return  # only the session's peer may use it
        seq = payload.get("seq")
        if not isinstance(seq, int) or seq <= sess.recv_seq:
            print(f"[mesh] dropped replayed/out-of-order message in {sess.session_id}")
            return
        inner = sess.box.decrypt(b64d(payload["ciphertext_s"]), b64d(payload["nonce_s"]))
        sess.recv_seq = seq  # only after it decrypted: a forged seq cannot block later messages
        if self.on_session_message: await self.on_session_message(payload["session_id"], json.loads(inner))