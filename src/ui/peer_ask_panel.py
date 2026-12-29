# src/ui/peer_ask_panel.py
"""'Ask peer' box and collaboration session log, shown inside the Contacts &
Collaboration panel (contacts_panel.mount_contacts calls mount_peer_ask)."""
import gradio as gr

LOG_HEADERS = ["Time", "Session", "Peer", "Direction", "Type", "ID", "Text"]


def _session_choices(ask_service) -> list:
    if ask_service is None:
        return []
    # list() snapshots the dict in one step: this runs in a UI worker thread
    # while the mesh loop adds and drops sessions.
    items = list(ask_service.sessions.sessions.items())
    return [(f"{sid} - {s.peer_id}", sid) for sid, s in items]


def mount_peer_ask(ask_service, log):
    gr.Markdown("#### Ask peer")
    if ask_service is None:
        gr.Markdown("_Collaboration is not running._")
        return
    gr.Markdown("Ask a question in an open session. The peer's assistant answers "
                "it with its own model if the session's scope lists \"ask\"; it "
                "uses the web only if the scope also lists \"search_web\" or "
                "\"fetch_url\" and its owner's Web Access allows it. Answers and "
                "tool results appear in the log below.")
    with gr.Row():
        session_in = gr.Dropdown(label="Session", choices=_session_choices(ask_service),
                                 allow_custom_value=True, scale=1)
        question_in = gr.Textbox(label="Question", lines=2, scale=3)
    with gr.Row():
        ask_btn = gr.Button("Ask peer")
        refresh_btn = gr.Button("Refresh")
    ask_status = gr.Textbox(label="Ask status", interactive=False)
    log_table = gr.Dataframe(headers=LOG_HEADERS, value=[], interactive=False, wrap=True,
                             label="Session log (newest first)")

    def refresh():
        return gr.update(choices=_session_choices(ask_service)), (log.table() if log else [])

    async def do_ask(sid, question):
        try:
            status = await ask_service.send_ask((sid or "").strip(), question)
        except Exception as e:  # noqa: BLE001
            status = f"Ask failed: {type(e).__name__}: {e}"
        return status, (log.table() if log else [])

    ask_btn.click(do_ask, [session_in, question_in], [ask_status, log_table])
    refresh_btn.click(refresh, None, [session_in, log_table])
    # Answers arrive asynchronously; poll the in-memory log every few seconds.
    if hasattr(gr, "Timer"):
        gr.Timer(3).tick(lambda: log.table() if log else [], None, [log_table])
