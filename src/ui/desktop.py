"""Desktop window for the Windows exe (pywebview + WebView2).

The exe is built without a console. When the Microsoft Edge WebView2 Runtime
is installed, Aegis opens in its own window; otherwise it opens exactly as it
always did, with a console window and the browser.

This module is imported by aegis_launcher.py BEFORE the rest of the app, so it
uses only the standard library at import time; pywebview is imported lazily,
and only after our own WebView2 check (pywebview would otherwise fall back to
the old Internet Explorer engine, which cannot show the app).
"""
import ctypes
import json
import os
import sys
import threading
import time
import webbrowser

LOG_NAME = os.path.join("data", "logs", "aegis.log")
LOG_ROLL_BYTES = 2 * 1024 * 1024

# True when setup_stdio() sent output to the log file because the process had
# no console and no output handles (the exe was started from Explorer).
redirected = False
log_path = ""
_mutex = None  # keeps the single-instance mutex open for the process lifetime


def _no_console() -> bool:
    if sys.platform != "win32":
        return False
    try:
        return not ctypes.windll.kernel32.GetConsoleWindow()
    except Exception:
        return False


def _set_std_handles(fd_out: int, fd_err: int) -> None:
    """Point the Win32 standard handles at our fds too, for native code."""
    try:
        import msvcrt
        k = ctypes.windll.kernel32
        k.SetStdHandle(-11, msvcrt.get_osfhandle(fd_out))  # STD_OUTPUT_HANDLE
        k.SetStdHandle(-12, msvcrt.get_osfhandle(fd_err))  # STD_ERROR_HANDLE
    except Exception:
        pass


def setup_stdio() -> None:
    """Without a console, sys.stdout/stderr are None and fds 1 and 2 are not
    open: print-free code still breaks (uvicorn calls sys.stdout.isatty(),
    tqdm writes to sys.stderr, both crash, and Gradio's server cannot start).
    Send all of it, llama.cpp's own output too, to data/logs/aegis.log instead. When a parent
    process passes its own handles (test rigs), nothing changes."""
    global redirected, log_path
    if getattr(sys, "frozen", False):
        # Paths are relative to the exe folder (main() does the same).
        os.chdir(os.path.dirname(sys.executable))
    if sys.stdout is not None and sys.stderr is not None:
        return
    path = os.path.abspath(LOG_NAME)
    try:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        if os.path.exists(path) and os.path.getsize(path) > LOG_ROLL_BYTES:
            os.replace(path, path + ".1")
        f = open(path, "a", encoding="utf-8", errors="replace", buffering=1)
    except OSError:
        f = open(os.devnull, "w", encoding="utf-8")
        path = ""
    os.dup2(f.fileno(), 1)
    os.dup2(f.fileno(), 2)
    _set_std_handles(1, 2)
    sys.stdout = sys.stderr = f
    redirected, log_path = True, path
    print(f"\n===== Aegis started {time.strftime('%Y-%m-%d %H:%M:%S')} =====")


def attach_console() -> None:
    """Fallback: open a console window, as the old console build had, and send
    output there. Only when setup_stdio() redirected to the log."""
    if not redirected:
        return
    try:
        if not ctypes.windll.kernel32.AllocConsole():
            return
        con = open("CONOUT$", "w", encoding="utf-8", errors="replace", buffering=1)
        os.dup2(con.fileno(), 1)
        os.dup2(con.fileno(), 2)
        _set_std_handles(1, 2)
        sys.stdout = sys.stderr = con
        try:
            sys.stdin = open("CONIN$", "r", encoding="utf-8")
        except OSError:
            pass
    except Exception:
        pass


def message_box(text: str, title: str = "Aegis") -> None:
    try:
        ctypes.windll.user32.MessageBoxW(None, text, title, 0x10)  # MB_ICONERROR
    except Exception:
        print(f"{title}: {text}")


def webview2_available() -> bool:
    """The same test pywebview makes (.NET Framework 4.6.2+ and a WebView2
    runtime of version 86 or later, per user or per machine), done here so a
    missing runtime falls back to the browser instead of a blank window."""
    if sys.platform != "win32":
        return False
    try:
        import platform
        import winreg
        with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE,
                            r"SOFTWARE\Microsoft\NET Framework Setup\NDP\v4\Full") as k:
            if winreg.QueryValueEx(k, "Release")[0] < 394802:
                return False
        clients = ("{F3017226-FE2A-4295-8BDF-00C3A9A7E4C5}",   # runtime
                   "{2CD8A007-E189-409D-A2C8-9AF4EF3C72AA}",   # beta
                   "{0D50BFEC-CD6A-4F9A-964C-C7416E3ACB10}",   # dev
                   "{65C35B14-6C1D-4122-AC46-7148CC9D6497}")   # canary
        for cid in clients:
            for hive in (winreg.HKEY_CURRENT_USER, winreg.HKEY_LOCAL_MACHINE):
                wow = hive == winreg.HKEY_LOCAL_MACHINE and platform.machine() != "x86"
                sub = ("SOFTWARE\\WOW6432Node\\" if wow else "SOFTWARE\\") + "Microsoft\\EdgeUpdate\\Clients\\" + cid
                try:
                    with winreg.OpenKey(hive, sub) as k:
                        pv = str(winreg.QueryValueEx(k, "pv")[0])
                except OSError:
                    continue
                try:
                    if int(pv.split(".")[0]) >= 86:
                        return True
                except ValueError:
                    pass
    except Exception:
        return False
    return False


def use_window() -> bool:
    """Open the app in its own window? Only for the exe started without a
    console (or AEGIS_WINDOW=1 from source), with WebView2 installed, and not
    when AEGIS_BROWSER=1 or AEGIS_NO_BROWSER=1 asks for today's behaviour."""
    if os.getenv("AEGIS_BROWSER", "") == "1" or os.getenv("AEGIS_NO_BROWSER", "") == "1":
        return False
    wanted = os.getenv("AEGIS_WINDOW", "") == "1" or (getattr(sys, "frozen", False) and _no_console())
    return wanted and webview2_available()


def hold_instance(port: int) -> bool:
    """False if another Aegis already serves this port (one mutex per port, so
    a second copy on its own AEGIS_GUI_PORT still starts)."""
    global _mutex
    if _mutex:   # this process already holds it (window mode fell back to the console)
        return True
    try:
        k = ctypes.WinDLL("kernel32", use_last_error=True)
        k.CreateMutexW.restype = ctypes.c_void_p
        _mutex = k.CreateMutexW(None, False, f"Local\\Aegis-GUI-{port}")
        return ctypes.get_last_error() != 183  # ERROR_ALREADY_EXISTS
    except Exception:
        return True


def startup_error_text(e: BaseException, last_line: str = "") -> str:
    """A plain sentence for the startup-failure box (the traceback goes to
    the log): a config.yaml syntax error names its line; a fatal config check
    (SystemExit) shows the last thing Aegis printed."""
    mark = getattr(e, "problem_mark", None)
    if mark is not None:   # yaml.MarkedYAMLError
        problem = getattr(e, "problem", None) or getattr(e, "context", None) or "it could not be read"
        return f"config.yaml has an error on line {mark.line + 1}: {problem}."
    if isinstance(e, SystemExit):
        return last_line or "A required setting in config.yaml is missing or wrong."
    text = (str(e).strip().splitlines() or [""])[0][:300]
    return f"{type(e).__name__}: {text}" if text else type(e).__name__


def already_running_console(port: int) -> None:
    """Console mode: a second copy on the same port says so and waits for a
    key, so its console does not just vanish."""
    print(f"Aegis is already running at http://127.0.0.1:{port}")
    print("To run a second copy, start it from its own folder with AEGIS_GUI_PORT "
          "set to another port.")
    try:
        # Only with real console input: isatty() is also True for NUL (test
        # rigs), where getwch() would wait forever and keep the port's mutex.
        import msvcrt
        from ctypes import wintypes
        mode = wintypes.DWORD()
        if sys.stdin is not None and ctypes.windll.kernel32.GetConsoleMode(
                msvcrt.get_osfhandle(sys.stdin.fileno()), ctypes.byref(mode)):
            print("Press any key to close this window.")
            msvcrt.getwch()
    except Exception:
        pass


class _LastLine:
    """Passes writes through and remembers the last line in box, for the
    splash (stdout for messages, stderr for the model download's progress)."""
    def __init__(self, inner, box):
        self.inner, self.box = inner, box

    def write(self, s):
        for line in str(s).splitlines():   # also splits progress bars' \r updates
            if line.strip():
                self.box["last"] = line.strip()
        return self.inner.write(s) if self.inner is not None else len(s)

    def __getattr__(self, name):
        return getattr(self.inner, name)


_SPLASH = """<!DOCTYPE html><html><head><meta charset="utf-8"><style>
body{margin:0;height:100vh;display:flex;flex-direction:column;align-items:center;
justify-content:center;background:#0f1117;color:#e5e7eb;font-family:'Segoe UI',sans-serif}
h1{font-weight:600;font-size:28px;margin:0 0 12px}
#s{color:#9ca3af;font-size:14px;max-width:80vw;text-align:center;min-height:1.4em}
</style></head><body><h1>Starting Aegis&hellip;</h1><div id="s">%s</div></body></html>"""


def run_window(start_server, on_close, title: str = "Aegis") -> str:
    """Show a splash window at once, start the app with start_server() (which
    returns the URL), then show the app in the window. Closing the window
    calls on_close(). Returns "closed" when the window was used, "failed"
    after a startup error (shown in a box), or "fallback" if WebView2 could
    not start (nothing was started then)."""
    import webview  # only now: our WebView2 check has passed

    webview.settings["ALLOW_DOWNLOADS"] = True
    webview.settings["OPEN_EXTERNAL_LINKS_IN_BROWSER"] = True
    state = {"fallback": False, "failed": False}
    window = webview.create_window(title, html=_SPLASH % "", width=1280, height=900,
                                   min_size=(900, 600), background_color="#0f1117")

    def _closing():
        try:
            on_close()
        except Exception as e:
            print(f"[window] shutdown error: {e}")
    window.events.closing += _closing

    def _guard(win, origin):
        """Links that would leave the app open in the default browser; turn
        the right-click menu (copy, paste) back on. CoreWebView2 must only be
        touched on the window's UI thread."""
        from System import Func, Type

        def on_nav(_sender, args):
            uri = str(args.Uri)
            if not (uri == origin or uri.startswith((origin + "/", "about:", "data:"))):
                args.Cancel = True
                webbrowser.open(uri)

        def attach():
            core = win.native.browser.webview.CoreWebView2
            core.NavigationStarting += on_nav
            core.Settings.AreDefaultContextMenusEnabled = True
        win.native.Invoke(Func[Type](attach))

    def boot(win):
        if not win.events.loaded.wait(20):   # WebView2 never came up
            state["fallback"] = True
            win.destroy()
            return
        box = {"last": ""}
        out, err = sys.stdout, sys.stderr
        sys.stdout, sys.stderr = _LastLine(out, box), _LastLine(err, box)
        stop = threading.Event()

        def status():
            shown = None
            while not stop.wait(0.5):
                if box["last"] != shown:
                    shown = box["last"]
                    try:
                        win.evaluate_js("document.getElementById('s') && (document.getElementById('s')"
                                        f".textContent = {json.dumps(shown[:160])})")
                    except Exception:
                        pass
        threading.Thread(target=status, daemon=True).start()
        try:
            url = start_server()
        except BaseException as e:  # includes SystemExit from a fatal config error
            stop.set()
            sys.stdout, sys.stderr = out, err
            import traceback
            print("[window] startup failed:")
            traceback.print_exc()
            where = f"\n\nDetails are in {log_path}" if log_path else ""
            message_box(f"Aegis could not start.\n\n{startup_error_text(e, box['last'])}{where}")
            state["failed"] = True
            win.destroy()
            return
        stop.set()
        sys.stdout, sys.stderr = out, err
        win.events.loaded.clear()
        win.load_url(url)
        win.events.loaded.wait(30)
        try:
            _guard(win, url.rstrip("/"))
        except Exception as e:
            print(f"[window] link guard not attached: {e}")

    webview.start(boot, window, storage_path=os.path.abspath(os.path.join("data", "webview2")))
    return "fallback" if state["fallback"] else "failed" if state["failed"] else "closed"


# Code that writes the user's data. exit_now() waits for a thread inside one
# of these to finish (a Save pressed just before closing), then closes every
# database, so nothing is cut off by the fast exit below.
_SAVERS = ("src/core/config.py", "src/learning/feedback_store.py", "src/learning/style_adapter.py",
           "src/memory/conversation_store.py", "src/memory/inbox.py", "src/memory/graph_crdt.py",
           "src/memory/vector_store.py", "src/secure/contacts.py", "src/internet/cache.py")


def _saving_threads():
    me, busy = threading.get_ident(), []
    for tid, frame in sys._current_frames().items():
        f = frame
        while f is not None and tid != me:
            if f.f_code.co_filename.replace("\\", "/").endswith(_SAVERS):
                busy.append(tid)
                break
            f = f.f_back
    return busy


def _settle_and_close(timeout: float = 5.0) -> int:
    """Wait (at most timeout s) for saves in progress, then close every SQLite
    connection. Every store commits each write at once, so close() only ends
    the connection and folds the WAL back into the database file; a write still
    running after the timeout is rolled back by SQLite, never half-applied."""
    import gc
    import sqlite3
    t0 = time.time()
    while _saving_threads() and time.time() - t0 < timeout:
        time.sleep(0.05)
    n = 0
    for obj in gc.get_objects():
        if type(obj) is sqlite3.Connection:  # not isinstance: that touches every object's __class__
            try:
                obj.close()
                n += 1
            except Exception:
                pass
    return n


def exit_now(code: int = 0) -> None:
    """After the window closed and the server shut down: leave even if a model
    generation is still running in a worker thread (it cannot be cancelled).
    TerminateProcess, not os._exit: a normal process exit spends about 2 s in
    the loaded DLLs' shutdown (WebView2, .NET, torch), and until the process is
    gone its single-instance mutex is held, so reopening Aegis right after
    closing it could say "already running". Before that: saves in progress
    finish, every database is closed, and the log is flushed to disk."""
    try:
        n = _settle_and_close()
        print(f"[exit] {n} database(s) closed; Aegis closed")
    except Exception as e:
        print(f"[exit] Aegis closed ({e})")
    for f in (sys.stdout, sys.stderr):
        try:
            f.flush()
            if redirected:  # the log file: make it durable too
                os.fsync(f.fileno())
        except Exception:
            pass
    if sys.platform == "win32":
        try:
            k = ctypes.windll.kernel32
            k.GetCurrentProcess.restype = ctypes.c_void_p
            k.TerminateProcess(ctypes.c_void_p(k.GetCurrentProcess()), code)
        except Exception:
            pass
    os._exit(code)
