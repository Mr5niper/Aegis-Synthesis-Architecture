# src/ui/identity_panel.py
import gradio as gr

def mount_identity(root: gr.Blocks, peer_id: str, vk_b64: str, fingerprint: str):
    # Don't nest contexts
    with gr.Accordion("Local Identity", open=False):
        gr.Markdown("Give these three values to a person you want to collaborate with, so they "
                    "can add you as a contact. Confirm the fingerprint with them out-of-band "
                    "(in person or by phone) before either of you trusts the other.")
        gr.Textbox(label="Peer ID", value=peer_id, interactive=False, show_copy_button=True)
        gr.Textbox(label="Verify Key (base64)", value=vk_b64, lines=2, interactive=False,
                   show_copy_button=True)
        gr.Textbox(label="Fingerprint (SHA256 short)", value=fingerprint, interactive=False,
                   show_copy_button=True)
