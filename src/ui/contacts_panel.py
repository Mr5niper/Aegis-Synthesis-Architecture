# src/ui/contacts_panel.py
import gradio as gr
import base64
import binascii
import hashlib
import json
import time

_CONTACT_HEADERS = ["Alias", "Peer ID", "Status", "Fingerprint"]
_REQUEST_HEADERS = ["Peer", "Alias", "Fingerprint", "Requested scope", "Session ends", "Answer within"]


def _fingerprint(vk_b64: str) -> str:
    """Same short fingerprint the Local Identity panel shows (sha256 of the
    raw verify key, first 16 hex chars), or "(invalid key)"."""
    try:
        raw = base64.b64decode((vk_b64 or "").strip(), validate=True)
    except (binascii.Error, ValueError):
        return "(invalid key)"
    if len(raw) != 32:
        return "(invalid key)"
    return hashlib.sha256(raw).hexdigest()[:16]


def _scope_text(scope) -> str:
    if not isinstance(scope, dict):
        return "invalid scope (not an object)"
    tools = scope.get("tools", [])
    if not isinstance(tools, list) or not all(isinstance(t, str) for t in tools):
        return "invalid scope (tools must be a list of names)"
    # Scope is explicit: an empty tools list allows nothing.
    parts = ["tools: " + (", ".join(tools) if tools else "(nothing)")]
    args = scope.get("args") or {}
    if not isinstance(args, dict):
        return "invalid scope (args must be an object)"
    if args:
        parts.append("limits: " + ", ".join(f"{k}={v}" for k, v in args.items()))
    return "; ".join(parts)


def _session_end_text(exp, now=None) -> str:
    """When the requested session's consent token expires, in local time."""
    if isinstance(exp, bool) or not isinstance(exp, (int, float)):
        return "(unknown)"
    now = time.time() if now is None else now
    if exp <= now:
        return "already expired"
    return f"{time.strftime('%H:%M', time.localtime(exp))} (in {max(1, round((exp - now) / 60))} min)"


def mount_contacts(root_blocks: gr.Blocks, contacts, kairos, broker=None, ask_service=None, peer_log=None,
                   mesh=None):
    # Don't create a new context - we're already inside root_blocks
    with gr.Accordion("Contacts & Collaboration", open=False):
        # --- Settings: on/off, relay, address (applied live, saved) --------
        from .collab_settings_panel import mount_collab_settings
        collab_status, collab_refresh = mount_collab_settings(mesh, root_blocks)
        gr.Markdown("---")
        timer = gr.Timer(2.0)
        timer.tick(collab_refresh, None, [collab_status], queue=False, show_progress="hidden")

        # --- Incoming requests --------------------------------------------
        if broker is not None:
            gr.Markdown("**Incoming collaboration requests**  \n"
                        "A trusted contact wants to start a session with this Aegis. "
                        "Check the fingerprint, the requested scope and when the session "
                        "would end, then approve or decline. A request not answered "
                        "within the time shown is declined.")
            req_table = gr.Dataframe(headers=_REQUEST_HEADERS, value=[],
                                     row_count=(0, "dynamic"), col_count=(len(_REQUEST_HEADERS), "fixed"),
                                     interactive=False, wrap=True)
            # allow_custom_value: a timer tick or click can still carry the id of a
            # request that was just answered or expired; the handlers report it
            # instead of Gradio rejecting the event.
            req_pick = gr.Dropdown(label="Request", choices=[], value=None, interactive=True,
                                   allow_custom_value=True)
            with gr.Row():
                approve_btn = gr.Button("Approve", variant="primary")
                decline_btn = gr.Button("Decline", variant="stop")
            req_status = gr.Textbox(label="Request status", interactive=False)
            gr.Markdown("---")

        # --- Contacts -----------------------------------------------------
        gr.Markdown("**Contacts**  \nAdd a person with the Peer ID and Verify Key they gave "
                    "you. A new contact is *pending*; trust it only after you have confirmed "
                    "its fingerprint with that person.")
        contact_table = gr.Dataframe(headers=_CONTACT_HEADERS, value=[],
                                     row_count=(0, "dynamic"), col_count=(len(_CONTACT_HEADERS), "fixed"),
                                     interactive=False, wrap=True)
        with gr.Row():
            peer_id_in = gr.Textbox(label="Peer ID")
            alias_in = gr.Textbox(label="Alias")
        vk_in = gr.Textbox(label="Verify Key (b64)")
        with gr.Row():
            add_btn = gr.Button("Add/Update Contact")
            trust_btn = gr.Button("Trust Contact (by Peer ID)")
        contact_status = gr.Textbox(label="Contact status", interactive=False)
        gr.Markdown("---")
        gr.Markdown("**Invite**  \nThe scope lists what the other Aegis may do for you in this "
                    "session. `tools` must name each allowed item explicitly (`ask`, `kb_query`, "
                    "`fetch_url`, `search_web`); an empty list allows nothing.")
        scope_in = gr.Textbox(label="Scope JSON", value='{"tools":["ask","kb_query"],"args":{"max_k":3}}')
        ctx_in = gr.Textbox(label="Redacted Context", value="project alpha")
        invite_btn = gr.Button("Invite to Collaborate")
        status_out = gr.Textbox(label="Status", interactive=False)
        try:
            from .peer_ask_panel import mount_peer_ask
        except ImportError:
            mount_peer_ask = None
        if mount_peer_ask is not None:
            gr.Markdown("---")
            mount_peer_ask(ask_service, peer_log)

        def refresh():
            return [[alias, pid, status, _fingerprint(vk)]
                    for alias, pid, vk, status in contacts.list_contacts()]

        def add_contact(alias, pid, vk):
            alias, pid, vk = (alias or "").strip(), (pid or "").strip(), (vk or "").strip()
            if not pid or not alias:
                return refresh(), "Enter both a Peer ID and an Alias."
            fpr = _fingerprint(vk)
            if fpr == "(invalid key)":
                return refresh(), ("The Verify Key must be the base64 key (32 bytes) from the other "
                                   "person's Local Identity panel.")
            try:
                contacts.add_pending(alias, pid, vk)
            except Exception as e:  # noqa: BLE001
                return refresh(), f"Could not save contact: {e}"
            status = {p: s for _a, p, _v, s in contacts.list_contacts()}.get(pid, "pending")
            return refresh(), (f"Saved {alias} ({pid}), status {status}. Fingerprint {fpr}: "
                               f"confirm it with them before you trust it.")

        def trust_contact(pid):
            pid = (pid or "").strip()
            known = {p: a for a, p, _vk, _s in contacts.list_contacts()}
            if pid not in known:
                return refresh(), f"No contact with Peer ID '{pid}'. Add it first."
            contacts.trust_contact(pid)
            return refresh(), f"{known[pid]} ({pid}) is now trusted."

        async def do_invite(pid, scope_json, ctx):
            try:
                scope = json.loads(scope_json)
            except Exception as e:
                return f"Invalid scope JSON: {e}"
            try:
                sid = await kairos.invite((pid or "").strip(), ctx, scope)
                return f"Invite accepted. Session {sid}"
            except Exception as e:
                return f"Invite failed: {type(e).__name__}: {e}"

        add_btn.click(add_contact, [alias_in, peer_id_in, vk_in], [contact_table, contact_status])
        trust_btn.click(trust_contact, [peer_id_in], [contact_table, contact_status])
        invite_btn.click(do_invite, [peer_id_in, scope_in, ctx_in], [status_out])
        root_blocks.load(refresh, outputs=[contact_table])

        if broker is not None:
            def pending_view(current=None):
                now = time.time()
                rows, choices = [], []
                for m in broker.list_pending():
                    left = max(0, int(m["deadline"] - now))
                    alias = m.get("alias") or "(not in contacts)"
                    scope = _scope_text(m.get("scope"))
                    rows.append([m.get("peer", ""), alias, m.get("fingerprint", ""), scope,
                                 _session_end_text(m.get("exp"), now), f"{left}s"])
                    choices.append((f"{alias} - {m.get('peer', '')} - {scope}", m["req_id"]))
                ids = [c[1] for c in choices]
                value = current if current in ids else (ids[0] if ids else None)
                return rows, gr.update(choices=choices, value=value)

            def decide(req_id, approve: bool):
                if not req_id:
                    msg = "No request selected."
                elif broker.resolve(req_id, approve):
                    msg = ("Approved" if approve else "Declined") + f" request {req_id}."
                else:
                    msg = f"Request {req_id} is no longer pending (it expired or was already answered)."
                rows, dd = pending_view()
                return rows, dd, msg

            approve_btn.click(lambda r: decide(r, True), [req_pick], [req_table, req_pick, req_status])
            decline_btn.click(lambda r: decide(r, False), [req_pick], [req_table, req_pick, req_status])
            timer.tick(pending_view, [req_pick], [req_table, req_pick], queue=False, show_progress="hidden")
            root_blocks.load(pending_view, [req_pick], [req_table, req_pick])
