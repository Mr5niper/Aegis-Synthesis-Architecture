# src/ui/feedback_panel.py
"""Feedback & Learning panel: what Aegis does with your ratings, corrections
and writing style, with every related setting (saved to config.yaml)."""
from datetime import datetime, timezone

import gradio as gr

SIM_MIN, SIM_MAX, SIM_STEP = 0.5, 0.95, 0.05
_CELL = 160  # characters shown per table cell

FINE_TUNE_NOTE = (
    "**Export for fine-tuning** writes your corrections as question/answer pairs "
    "(JSON Lines: `instruction`, `output`). Aegis does **not** fine-tune models. "
    "Training a model on this file needs a separate fine-tuning tool and, in practice, "
    "an NVIDIA GPU, and the result must be converted back to GGUF to use it in Aegis. "
    "You do not need to do this: corrections already improve answers through "
    "**Use my feedback in answers**.")


def _short(text, n: int = _CELL) -> str:
    t = " ".join(str(text or "").split())
    return t if len(t) <= n else t[: n - 1] + "…"


def _date(ts) -> str:
    """ts may be epoch seconds or an ISO string; show local date and time."""
    if ts in (None, ""):
        return ""
    try:
        if isinstance(ts, (int, float)):
            d = datetime.fromtimestamp(float(ts), tz=timezone.utc)
        else:
            d = datetime.fromisoformat(str(ts).replace("Z", "+00:00"))
            if d.tzinfo is None:
                d = d.replace(tzinfo=timezone.utc)
        return d.astimezone().strftime("%Y-%m-%d %H:%M")
    except (ValueError, OverflowError, OSError):
        return str(ts)


def counts_text(store) -> str:
    if store is None:
        return "Feedback storage is not available."
    try:
        c = store.counts() or {}
    except Exception as e:  # noqa: BLE001
        return f"Counts unavailable ({type(e).__name__}: {e})"
    return (f"**Saved feedback:** {int(c.get('good', 0))} good, {int(c.get('bad', 0))} bad, "
            f"{int(c.get('corrections', 0))} corrections")


def corrections_rows(store) -> list:
    if store is None:
        return []
    try:
        entries = store.list_corrections() or []
    except Exception as e:  # noqa: BLE001
        print(f"[feedback] list failed: {type(e).__name__}: {e}")
        return []
    return [[e.get("id"), _short(e.get("question")), _short(e.get("correction")), _date(e.get("ts"))]
            for e in entries]


def style_text(style_adapter) -> str:
    if style_adapter is None:
        return ""
    try:
        n = int(style_adapter.stats().get("messages", 0))
    except Exception:  # noqa: BLE001
        return ""
    if n < 5:
        return f"Style learned from {n} message{'s' if n != 1 else ''} (used after 5)."
    return f"Style learned from {n} messages."


def mount_feedback_panel(store, style_adapter, cfg):
    """Build the panel inside the current Blocks context."""
    # Values are callables so Gradio re-reads them on every page load: after a
    # save, a browser refresh shows the live settings, not those at startup
    # (and pressing Save then cannot silently re-save stale values).
    def _a():
        return getattr(cfg, "assistant", None)

    def use_fb():
        return bool(getattr(_a(), "use_feedback", True))

    def style_on():
        return bool(getattr(_a(), "style_learning", True))

    def sim():
        try:
            v = float(getattr(_a(), "feedback_min_similarity", 0.75))
        except (TypeError, ValueError):
            v = 0.75
        return min(max(v, SIM_MIN), SIM_MAX)

    gr.Markdown(
        "Rate answers under the chat (**Good**, **Bad**, **Needs Correction**). With "
        "**Use my feedback in answers** on, when you ask a question similar to one you "
        "rated or corrected, Aegis shows the model your correction (or tells it which "
        "answer you marked bad) so the new answer follows it. **Style learning** adapts "
        "the reply length and tone to how you write. Everything stays on this PC.")
    use_cb = gr.Checkbox(label="Use my feedback in answers", value=use_fb)
    sim_sl = gr.Slider(SIM_MIN, SIM_MAX, value=sim, step=SIM_STEP,
                       label="How similar a question must be to use feedback",
                       info="Higher = only near-identical questions; lower = broader matches.")
    style_cb = gr.Checkbox(label="Style learning", value=style_on)
    save_btn = gr.Button("Save feedback settings", variant="primary")
    save_out = gr.Textbox(label="Settings result", interactive=False)

    gr.Markdown("**Your feedback**")
    counts_md = gr.Markdown(lambda: counts_text(store))
    table = gr.Dataframe(headers=["ID", "Question", "Correction", "Date"],
                         value=lambda: corrections_rows(store), interactive=False, wrap=True,
                         label="Saved corrections (newest first, up to 200 shown)")
    with gr.Row():
        del_id = gr.Number(label="Correction ID to delete (click a row to fill it)",
                           precision=0, value=None)
        del_btn = gr.Button("Delete correction")
        refresh_btn = gr.Button("Refresh")
    del_out = gr.Textbox(label="Delete result", interactive=False)

    gr.Markdown("**Style learning**")
    style_md = gr.Markdown(lambda: style_text(style_adapter))
    reset_btn = gr.Button("Reset style")

    gr.Markdown(FINE_TUNE_NOTE)
    export_btn = gr.Button("Export for fine-tuning")
    export_out = gr.Textbox(label="Export result", interactive=False)

    def save(use, similarity, style):
        try:
            from ..core.config import update_feedback_settings
            saved = update_feedback_settings(cfg, use_feedback=bool(use), style_learning=bool(style),
                                             min_similarity=float(similarity),
                                             style_adapter=style_adapter)
        except ValueError as e:
            return f"Not saved: {e}"
        except Exception as e:  # noqa: BLE001
            print(f"[feedback] SAVE FAILED: {type(e).__name__}: {e}")
            return f"Could not save the settings: {type(e).__name__}: {e}"
        if style_adapter is not None:
            style_adapter.enabled = bool(style)
        return (f"Saved to {saved}. Feedback in answers is {'on' if use else 'off'}; "
                f"style learning is {'on' if style else 'off'}.")

    def refresh():
        return counts_text(store), corrections_rows(store), style_text(style_adapter)

    def pick(evt: gr.SelectData, rows):
        try:
            r = evt.index[0] if isinstance(evt.index, (list, tuple)) else evt.index
            return int(rows.iloc[r, 0]) if hasattr(rows, "iloc") else int(rows[r][0])
        except Exception:  # noqa: BLE001
            return None

    def delete(entry_id):
        if store is None:
            return ("Feedback storage is not available.",) + refresh()
        if entry_id is None:
            return ("Enter or click the ID of the correction to delete.",) + refresh()
        try:
            # Only entries listed as corrections (the store's delete takes any id).
            ids = {int(e.get("id")) for e in (store.list_corrections(limit=1_000_000) or []) if e.get("id") is not None}
            ok = int(entry_id) in ids and store.delete_correction(int(entry_id))
        except Exception as e:  # noqa: BLE001
            return (f"Delete failed: {type(e).__name__}: {e}",) + refresh()
        msg = f"Deleted correction {int(entry_id)}." if ok else f"No correction with ID {int(entry_id)}."
        return (msg,) + refresh()

    def reset_style():
        if style_adapter is None:
            return "Style learning is not available."
        try:
            style_adapter.reset()
        except Exception as e:  # noqa: BLE001
            return f"Reset failed: {type(e).__name__}: {e}"
        return style_text(style_adapter) + " Style reset."

    def export():
        if store is None:
            return "Feedback storage is not available."
        try:
            path, n = store.export_training_set()
        except Exception as e:  # noqa: BLE001
            return f"Export failed: {type(e).__name__}: {e}"
        if not n:
            return "No corrections to export yet."
        return f"Exported {n} correction{'s' if n != 1 else ''} to {path}."

    save_btn.click(save, [use_cb, sim_sl, style_cb], [save_out])
    refresh_btn.click(refresh, None, [counts_md, table, style_md])
    table.select(pick, [table], [del_id])
    del_btn.click(delete, [del_id], [del_out, counts_md, table, style_md])
    reset_btn.click(reset_style, None, [style_md])
    export_btn.click(export, None, [export_out])
    return refresh
