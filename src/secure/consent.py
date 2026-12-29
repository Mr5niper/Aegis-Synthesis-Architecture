import time, json, hashlib, base64
from dataclasses import dataclass, asdict
from typing import Dict, Any
from nacl.signing import SigningKey, VerifyKey

def sha256_hex(s: str) -> str: return hashlib.sha256(s.encode()).hexdigest()

# What a collaboration scope may grant, and the only limit it may set.
SCOPE_TOOLS = ("ask", "kb_query", "fetch_url", "search_web")
# Largest k a peer may ask for when the scope sets no max_k.
DEFAULT_MAX_K = 5

def valid_scope(scope) -> bool:
    """True only for {"tools": [<names from SCOPE_TOOLS>], "args": {"max_k": int}}
    (args optional, max_k optional). Anything else (a string for tools,
    unknown names or keys) is refused before the owner is asked, so what the
    owner approves is exactly what gets enforced."""
    if not isinstance(scope, dict) or set(scope) - {"tools", "args"}:
        return False
    tools = scope.get("tools")
    if not isinstance(tools, list) or not all(isinstance(t, str) and t in SCOPE_TOOLS for t in tools):
        return False
    args = scope.get("args", {})
    if not isinstance(args, dict) or set(args) - {"max_k"}:
        return False
    mk = args.get("max_k", 1)
    return isinstance(mk, int) and not isinstance(mk, bool) and mk >= 1

@dataclass
class ConsentToken:
    version: str; session_id: str; initiator_id: str; recipient_id: str
    scope: Dict[str, Any]; context_hash: str; exp: int; _sig: str = ""

    def sign(self, sk: SigningKey) -> dict:
        data = {k: v for k, v in asdict(self).items() if k != "_sig"}
        msg = json.dumps(data, sort_keys=True, separators=(",", ":")).encode()
        sig = sk.sign(msg).signature
        out = dict(data); out["_sig"] = base64.b64encode(sig).decode(); return out

    @staticmethod
    def verify(vk: VerifyKey, obj: dict) -> bool:
        try:
            if int(obj.get("exp", 0)) < int(time.time()): return False
            # Sign-time bytes are every field except _sig. Build them without
            # touching the caller's dict (it is stored and checked again later).
            sig_b64 = obj.get("_sig", "")
            data = {k: v for k, v in obj.items() if k != "_sig"}
            if not sig_b64: return False
            msg = json.dumps(data, sort_keys=True, separators=(",", ":")).encode()
            vk.verify(msg, base64.b64decode(sig_b64)); return True
        except Exception: return False

    @staticmethod
    def allows(obj: dict, tool: str, args: dict) -> bool:
        # Explicit scope: the tool (or "ask") must be listed in scope.tools; an
        # empty or missing list allows nothing.
        scope = obj.get("scope")
        if not valid_scope(scope): return False
        if tool not in scope["tools"]: return False
        lim = scope.get("args", {})
        if "k" in args:
            # k must be a whole number from 1 to the limit (a negative k would
            # slice nearly the whole knowledge base; floats/strings/bools are
            # refused rather than coerced).
            k = args["k"]
            if not isinstance(k, int) or isinstance(k, bool):
                return False
            if k < 1 or k > lim.get("max_k", DEFAULT_MAX_K):
                return False
        return True