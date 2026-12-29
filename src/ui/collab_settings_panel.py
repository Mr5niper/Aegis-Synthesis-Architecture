# src/ui/collab_settings_panel.py
"""Collaboration settings, shown at the top of the Contacts & Collaboration
panel: turn collaboration on/off, host the relay, the relay address and who
can reach a hosted relay. Save and apply takes effect at once (no restart) and
is written to config.yaml by mesh.update_collab_settings."""
from urllib.parse import urlparse

import gradio as gr

REACH_LOCAL = "This PC only"
REACH_NETWORK = "My network"
_REACH_HOST = {REACH_LOCAL: "127.0.0.1", REACH_NETWORK: "0.0.0.0"}
NETWORK_WARNING = ("**Warning:** other computers on your network can connect to the relay. "
                   "Use this only on a network you trust, and allow the relay port through "
                   "Windows Firewall only for private networks.")


def reach_label(relay_host: str) -> str:
    h = (relay_host or "").strip()
    if h == "0.0.0.0":
        return REACH_NETWORK
    if h in ("", "127.0.0.1", "localhost"):
        return REACH_LOCAL
    return f"Only this address: {h}"  # a specific address of this PC set in config.yaml


def reach_choices(relay_host: str) -> list:
    extra = reach_label(relay_host)
    return [REACH_LOCAL, REACH_NETWORK] + ([extra] if extra not in (REACH_LOCAL, REACH_NETWORK) else [])


def reach_host(label: str) -> str:
    if label in _REACH_HOST:
        return _REACH_HOST[label]
    prefix = "Only this address: "
    return label[len(prefix):] if (label or "").startswith(prefix) else ""


def check_relay_url(url: str) -> str:
    """"" when url is a usable relay address (ws:// or wss://, host, port),
    else a message saying what is wrong."""
    url = (url or "").strip()
    if not url:
        return "Enter a relay address, for example ws://127.0.0.1:7861."
    try:
        u = urlparse(url)
        port = u.port
    except ValueError:
        return f"Relay address '{url}' has an invalid port (use 1-65535)."
    if u.scheme not in ("ws", "wss"):
        return f"Relay address must start with ws:// or wss:// (got '{url}')."
    if not u.hostname:
        return f"Relay address '{url}' has no host."
    if port is None:
        return f"Relay address '{url}' needs a port, for example ws://{u.hostname}:7861."
    if u.path not in ("", "/") or u.query or u.fragment:
        return f"Relay address '{url}' must be just ws://host:port (no path)."
    return ""


def status_text(mesh) -> str:
    """One line for the status box, from mesh.status()."""
    if mesh is None:
        return "Collaboration is not available in this build."
    try:
        s = mesh.status() or {}
    except Exception as e:  # noqa: BLE001
        return f"Status unavailable ({type(e).__name__}: {e})"
    if s.get("text"):  # the runtime's own summary (connection, peers, relay, overrides)
        return str(s["text"]).strip()
    if not s.get("enabled"):
        line = "Offline - collaboration is off."
    elif s.get("online"):
        n = int(s.get("peers") or 0)
        line = (f"Online - connected to {s.get('nexus_url', '')}; "
                f"{n} other peer{'s' if n != 1 else ''} on the relay.")
    else:
        line = f"Offline - cannot reach {s.get('nexus_url', '')} (retrying)."
    if s.get("enabled") and s.get("host_relay"):
        where = "this PC only" if reach_label(s.get("relay_host", "")) == REACH_LOCAL else "your network"
        line += (" Relay on this PC: running, reachable from " + where + "."
                 if s.get("relay_running") else " Relay on this PC: NOT running.")
    if s.get("error"):
        line += f" Last error: {s['error']}"
    return line


def _current(mesh):
    """(enabled, host_relay, nexus_url, relay_host) as the app has them now."""
    c = getattr(getattr(mesh, "cfg", None), "collab", None)
    return (bool(getattr(c, "collab_enabled", False)), bool(getattr(c, "host_relay", False)),
            getattr(c, "nexus_url", "") or "ws://127.0.0.1:7861", getattr(c, "relay_host", "127.0.0.1"))


def load_updates(mesh):
    """Control updates for a page (re)load: the current settings, not the ones
    the page was built with, so Save after a browser refresh cannot revert them."""
    enabled, host, url, relay_host = _current(mesh)
    reach = reach_label(relay_host)
    return (gr.update(value=enabled), gr.update(value=host), gr.update(value=url),
            gr.update(choices=reach_choices(relay_host), value=reach,
                      interactive=host and mesh is not None),
            gr.update(visible=reach == REACH_NETWORK))


def mount_collab_settings(mesh, root_blocks=None):
    """Build the controls inside the current Blocks context. Returns
    (status_box, refresh_fn) so the caller can refresh the status on its timer.
    With root_blocks, every page load refreshes the controls from the live cfg."""
    c = getattr(getattr(mesh, "cfg", None), "collab", None)
    start_enabled = bool(getattr(c, "collab_enabled", False))
    start_host = bool(getattr(c, "host_relay", False))
    start_url = getattr(c, "nexus_url", "") or "ws://127.0.0.1:7861"
    start_relay_host = getattr(c, "relay_host", "127.0.0.1")
    start_reach = reach_label(start_relay_host)

    gr.Markdown("**Collaboration settings**  \n"
                "Turn collaboration on to connect to a relay and work with your trusted "
                "contacts. One person hosts the relay; the others enter its address "
                "(`ws://host:port`). If you host it, the relay listens on that port and "
                "others use `ws://<this PC's address>:<port>`. Press **Save and apply**: "
                "changes take effect at once and are saved to config.yaml (saving "
                "rewrites the file without its comments).")
    enable_cb = gr.Checkbox(label="Enable collaboration", value=start_enabled,
                            interactive=mesh is not None)
    host_cb = gr.Checkbox(label="Host the relay on this PC", value=start_host,
                          interactive=mesh is not None)
    url_tb = gr.Textbox(label="Relay address", value=start_url, placeholder="ws://127.0.0.1:7861",
                        interactive=mesh is not None)
    reach_radio = gr.Radio(label="Who can reach my relay", choices=reach_choices(start_relay_host),
                           value=start_reach, interactive=mesh is not None and start_host)
    warn_md = gr.Markdown(NETWORK_WARNING, visible=start_reach == REACH_NETWORK)
    apply_btn = gr.Button("Save and apply", variant="primary", interactive=mesh is not None)
    result_tb = gr.Textbox(label="Settings result", interactive=False, elem_id="collab-settings-result")
    status_tb = gr.Textbox(label="Collaboration status", value=status_text(mesh), lines=3,
                           interactive=False, elem_id="collab-status")

    def refresh():
        return status_text(mesh)

    # The reach choice only matters for a relay this PC hosts.
    host_cb.change(lambda h: gr.update(interactive=bool(h) and mesh is not None),
                   [host_cb], [reach_radio], queue=False)
    reach_radio.change(lambda r: gr.update(visible=r == REACH_NETWORK),
                       [reach_radio], [warn_md], queue=False)

    async def apply(enabled, host, url, reach):
        if mesh is None:
            return "Collaboration is not available in this build.", status_text(mesh)
        url = (url or "").strip()
        problem = check_relay_url(url)
        if problem:
            return f"Not saved: {problem}", status_text(mesh)
        relay_host = reach_host(reach)
        if not relay_host:
            return "Not saved: choose who can reach your relay.", status_text(mesh)
        try:
            saved_to = await mesh.update_collab_settings(
                enabled=bool(enabled), host_relay=bool(host), nexus_url=url,
                relay_host=relay_host)
        except ValueError as e:
            return f"Not saved: {e}", status_text(mesh)
        except Exception as e:  # noqa: BLE001
            print(f"[collab] SAVE FAILED: {type(e).__name__}: {e}")
            return f"Could not apply the settings: {type(e).__name__}: {e}", status_text(mesh)
        state = "on" if enabled else "off"
        return (f"Saved to {saved_to}. Collaboration is {state}"
                + (", hosting the relay." if enabled and host else ".")), status_text(mesh)

    # Check the address as soon as the user leaves the box (saving re-checks it).
    url_tb.blur(lambda u: (f"Relay address: {check_relay_url(u)}" if check_relay_url(u) else ""),
                [url_tb], [result_tb], queue=False)
    apply_btn.click(apply, [enable_cb, host_cb, url_tb, reach_radio], [result_tb, status_tb])
    if root_blocks is not None:
        root_blocks.load(lambda: load_updates(mesh), None, [enable_cb, host_cb, url_tb, reach_radio, warn_md])
    return status_tb, refresh
