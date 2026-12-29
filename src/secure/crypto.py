from pathlib import Path
from typing import Tuple
from nacl.public import PrivateKey as CurvePriv, PublicKey as CurvePub
from nacl.signing import SigningKey, VerifyKey
from nacl.bindings import crypto_sign_ed25519_sk_to_curve25519, crypto_sign_ed25519_pk_to_curve25519
import base64, hashlib

def b64(b: bytes) -> str: return base64.b64encode(b).decode()
def b64d(s: str) -> bytes: return base64.b64decode(s)

def load_or_create_keys(name: str, keys_dir: str) -> Tuple[SigningKey, VerifyKey]:
    key_dir = Path(keys_dir); key_dir.mkdir(parents=True, exist_ok=True)
    skf, pkf = key_dir / f"{name}.ed25519.sk", key_dir / f"{name}.ed25519.pk"
    if skf.exists() and pkf.exists():
        return SigningKey(b64d(skf.read_text())), VerifyKey(b64d(pkf.read_text()))
    sk = SigningKey.generate()
    skf.write_text(b64(bytes(sk))); pkf.write_text(b64(bytes(sk.verify_key)))
    return sk, sk.verify_key

def load_or_create_identity(keys_dir: str) -> Tuple[str, SigningKey, VerifyKey]:
    """(peer_id, signing key, verify key), the same on every launch.

    The peer id is stored in <keys_dir>/peer_id.txt and its keys are the
    "<peer_id>.ed25519.sk/.pk" pair next to it. First run without that file:
    adopt the newest existing key pair (older versions made a new random id,
    and keys, per launch, so a contact may already hold one of them), else make
    a new id. Existing keys are never overwritten."""
    key_dir = Path(keys_dir); key_dir.mkdir(parents=True, exist_ok=True)
    id_file = key_dir / "peer_id.txt"
    peer_id = id_file.read_text().strip() if id_file.exists() else ""
    if not peer_id:
        pairs = [p for p in key_dir.glob("*.ed25519.sk")
                 if p.with_name(p.name[:-len(".sk")] + ".pk").exists()]
        if pairs:
            newest = max(pairs, key=lambda p: p.stat().st_mtime)
            peer_id = newest.name[:-len(".ed25519.sk")]
        else:
            import uuid
            peer_id = f"agent-{uuid.uuid4().hex[:6]}"
        id_file.write_text(peer_id)
    sk, vk = load_or_create_keys(peer_id, keys_dir)
    return peer_id, sk, vk

def curve_pub_b64_from_verify_b64(vk_b64: str) -> str:
    """The Curve25519 (encryption) public key that belongs to an Ed25519
    verify key, base64. Lets a node encrypt to a trusted contact without
    waiting for (or trusting) a key announced through the relay."""
    return b64(crypto_sign_ed25519_pk_to_curve25519(b64d(vk_b64)))

def ed25519_to_curve25519(sk: SigningKey, vk: VerifyKey) -> Tuple[CurvePriv, CurvePub]:
    # SigningKey stores only the 32-byte seed, but NaCl needs the full 64-byte key
    # The full key is seed + public key
    full_sk = bytes(sk) + bytes(vk)  # 32 + 32 = 64 bytes
    
    csk = CurvePriv(crypto_sign_ed25519_sk_to_curve25519(full_sk))
    cvk = CurvePub(crypto_sign_ed25519_pk_to_curve25519(bytes(vk)))
    return csk, cvk

def verify_key_b64(vk: VerifyKey) -> str:
    return base64.b64encode(bytes(vk)).decode()

def verify_key_fingerprint(vk: VerifyKey) -> str:
    return hashlib.sha256(bytes(vk)).hexdigest()[:16]