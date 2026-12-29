# src/ui/assistant_panel.py
"""Assistant settings: system prompt, web lookup limits, fact suggestions,
profile, proactive agents (applied live, saved to config.yaml), plus a
read-only Advanced section for settings that only take effect at startup."""
import os

import gradio as gr

from ..core.config import (DEFAULT_SYSTEM_PROMPT, TOOL_TIMEOUT_RANGE, WEB_CACHE_TTL_RANGE,
                           RESEARCH_CACHE_TTL_RANGE, SUGGESTIONS_PER_MIN_RANGE)

PROACTIVE_NOTE = (
    "**Proactive suggestions** run two background agents. **Sentinel** reads your "
    "clipboard (up to 500 characters) and the title of the active window every 3 "
    "seconds and sends them to the local model only, never to peers or the web. "
    "Anything you copy goes into that local prompt, a copied password too. "
    "**Curator** suggests next steps from your saved facts every few minutes. Both use "
    "the chat model, so a chat can wait behind them, and they may load the model "
    "before you chat. Suggestions appear in the Proactive Feed. The environment "
    "variable `AEGIS_PROACTIVE=0` keeps them off whatever this says.")


def _clamp(v, lo, hi, default):
    try:
        v = int(v)
    except (TypeError, ValueError):
        return default
    return min(max(v, lo), hi)


def advanced_text(cfg) -> str:
    """Read-only summary of the settings that need a restart."""
    if cfg is None:
        return "Not available."
    lines = ["These are read from `config.yaml` at startup. Change them there and restart "
             "Aegis; nothing here is editable.", "", "**Models**"]
    for m in (getattr(cfg, "models", None) or []):
        m = m if isinstance(m, dict) else getattr(m, "__dict__", {})
        ngl = m.get("n_gpu_layers", 0)
        lines.append(f"- `{m.get('name', '?')}`: context at least {m.get('ctx_size', 4096)} tokens "
                     f"(sized up to your hardware), GPU layers {'auto' if not ngl else ngl}, "
                     f"file `{m.get('path', '')}`")
    p = getattr(cfg, "paths", None)
    lines += ["", "**Data**"]
    if p is not None:
        conv = getattr(p, "conversation_db", "")
        for label, val in (("Conversations", conv),
                           ("Ratings and corrections", os.path.join(os.path.dirname(conv) or "data", "feedback.db")),
                           ("Knowledge base", getattr(p, "knowledge_base_db", "")),
                           ("Web page cache", getattr(p, "web_cache_db", "")),
                           ("Approved facts", getattr(p, "memory_graph_db", "")),
                           ("Memory Inbox", getattr(p, "inbox_db", "")),
                           ("Contacts", getattr(p, "contacts_db", "")),
                           ("Identity keys", getattr(p, "keys_dir", ""))):
            lines.append(f"- {label}: `{val}`")
    up = getattr(cfg, "user_profile", None)
    if up is not None:
        lines.append(f"- User profile: `{getattr(up, 'path', '')}`")
    lr = getattr(cfg, "learning", None)
    if lr is not None:
        lines.append(f"- Corrections export folder: `{getattr(lr, 'training_output_dir', '')}`")
    emb = getattr(getattr(cfg, "embeddings", None), "model_name", "")
    lines += ["", f"**Embedding model:** `{emb}`. Changing it makes the existing knowledge base "
                  "and saved feedback unusable for search."]
    allow = bool(getattr(getattr(cfg, "assistant", None), "allow_code_exec", False))
    env = os.getenv("AEGIS_ENABLE_CODE_EXEC", "") == "1"
    if allow and env:
        state = "**on** (experimental and not fully secure)"
    elif allow:
        state = "off: `allow_code_exec` is true, but `AEGIS_ENABLE_CODE_EXEC=1` is not set"
    elif env:
        state = "off: `AEGIS_ENABLE_CODE_EXEC=1` is set, but `allow_code_exec` is false"
    else:
        state = "off"
    lines += ["", f"**Code execution:** {state}. It needs both `assistant.allow_code_exec: true` "
                  "in config.yaml and the environment variable `AEGIS_ENABLE_CODE_EXEC=1`, "
                  "and is read at startup."]
    port = os.getenv("AEGIS_GUI_PORT", "7860")
    lines += ["", f"**GUI address:** `http://127.0.0.1:{port}`. The port is set with the "
                  "environment variable `AEGIS_GUI_PORT` (default 7860), and "
                  "`AEGIS_NO_BROWSER=1` stops the browser opening at startup."]
    return "\n".join(lines)


def mount_assistant_panel(cfg, hooks=None):
    """Build the panel inside the current Blocks context.

    hooks (all optional): "sync" - re-sync objects built from the settings at
    startup (policy, web cache); "proactive" - async fn(on) -> "running" |
    "off" | "blocked"; "running" - fn() -> bool, whether the agents run now."""
    hooks = hooks or {}
    a = lambda: getattr(cfg, "assistant", None)  # noqa: E731

    def g(name, default):
        return lambda: getattr(a(), name, default)

    gr.Markdown("Changes apply from the next message, without a restart, and are saved "
                "to `config.yaml` when you press **Save assistant settings**.")
    prompt_tb = gr.Textbox(label="System prompt", lines=4, value=g("system_prompt", DEFAULT_SYSTEM_PROMPT))
    reset_btn = gr.Button("Reset to default")
    timeout_sl = gr.Slider(*TOOL_TIMEOUT_RANGE, step=1, label="Web lookup time limit (seconds)",
                           value=lambda: _clamp(getattr(a(), "tool_timeout_sec", 20), *TOOL_TIMEOUT_RANGE, 20))
    web_ttl = gr.Number(label="Reuse a page opened from a link for (minutes)", precision=0,
                        minimum=WEB_CACHE_TTL_RANGE[0], maximum=WEB_CACHE_TTL_RANGE[1],
                        value=g("web_cache_ttl_min", 720))
    res_ttl = gr.Number(label="Reuse a page found by a web search for (minutes)", precision=0,
                        minimum=RESEARCH_CACHE_TTL_RANGE[0], maximum=RESEARCH_CACHE_TTL_RANGE[1],
                        value=g("research_cache_ttl_min", 60))
    distill_cb = gr.Checkbox(label="Suggest facts about me for the Memory Inbox",
                             info="After an answer that looked something up, one extra model call "
                                  "finds facts about you; they wait in the Memory Inbox for approval.",
                             value=g("distill_facts", False))
    profile_cb = gr.Checkbox(label="Use my profile",
                             value=lambda: bool(getattr(getattr(cfg, "user_profile", None), "enabled", True)))
    gr.Markdown(PROACTIVE_NOTE)
    proactive_cb = gr.Checkbox(label="Proactive suggestions", value=g("proactive_enabled", False))
    with gr.Row():
        qh_start = gr.Number(label="Quiet hours start (0-23)", precision=0, minimum=0, maximum=23,
                             value=lambda: list(getattr(a(), "quiet_hours", (23, 7)))[0])
        qh_end = gr.Number(label="Quiet hours end (0-23)", precision=0, minimum=0, maximum=23,
                           value=lambda: list(getattr(a(), "quiet_hours", (23, 7)))[1])
        spm_sl = gr.Slider(*SUGGESTIONS_PER_MIN_RANGE, step=1, label="Suggestions per minute (at most)",
                           value=lambda: _clamp(getattr(a(), "suggestions_per_min", 5),
                                                *SUGGESTIONS_PER_MIN_RANGE, 5))
    save_btn = gr.Button("Save assistant settings", variant="primary")
    result_tb = gr.Textbox(label="Assistant settings result", interactive=False)
    with gr.Accordion("Advanced (restart required)", open=False):
        gr.Markdown(advanced_text(cfg))

    def reset():
        return DEFAULT_SYSTEM_PROMPT, "Default prompt filled in; press Save assistant settings to use it."

    async def save(prompt, timeout, w_ttl, r_ttl, distill, profile, proactive, q_start, q_end, spm):
        if cfg is None:
            return "Settings are not available."
        try:
            from ..core.config import update_assistant_settings
            was_running = bool(hooks["running"]()) if "running" in hooks else None
            saved = update_assistant_settings(
                cfg, system_prompt=prompt, tool_timeout_sec=timeout, distill_facts=bool(distill),
                web_cache_ttl_min=w_ttl, research_cache_ttl_min=r_ttl,
                proactive_enabled=bool(proactive), quiet_hours=(q_start, q_end),
                suggestions_per_min=spm, use_profile=bool(profile))
        except ValueError as e:
            return f"Not saved: {e}"
        except Exception as e:  # noqa: BLE001
            print(f"[assistant] SAVE FAILED: {type(e).__name__}: {e}")
            return f"Could not save the settings: {type(e).__name__}: {e}"
        msg = f"Saved to {saved}."
        try:
            if "sync" in hooks:
                hooks["sync"]()
            if "proactive" in hooks:
                state = await hooks["proactive"](bool(proactive))
                if state == "blocked":
                    msg += " Proactive suggestions are saved as on, but AEGIS_PROACTIVE=0 keeps them off."
                elif state == "running" and was_running is False:
                    msg += " Proactive suggestions started; reload the page to see the feed."
                elif state == "off" and was_running:
                    msg += " Proactive suggestions stopped."
        except Exception as e:  # noqa: BLE001
            print(f"[assistant] APPLY FAILED: {type(e).__name__}: {e}")
            msg += f" Saved, but applying failed: {type(e).__name__}: {e}"
        return msg

    reset_btn.click(reset, None, [prompt_tb, result_tb], queue=False)
    save_btn.click(save, [prompt_tb, timeout_sl, web_ttl, res_ttl, distill_cb, profile_cb,
                          proactive_cb, qh_start, qh_end, spm_sl], [result_tb])
