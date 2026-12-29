# AEGIS SYNTHESIS - SETUP AND USER GUIDE

Aegis Synthesis is a sovereign, privacy-first AI assistant that runs entirely on your computer. This guide covers setup, first run, and usage.

---

## Table of Contents
1. System Requirements
2. Installation
3. Building a Standalone Executable
4. First Run
5. Using Aegis
6. Troubleshooting
7. Advanced Features

---

## 1. System Requirements

### Minimum
- OS: Windows 10/11, macOS 10.15+, or Linux. The build script and prebuilt executable target Windows.
- CPU: 4+ cores recommended.
- RAM: 8 GB minimum (16 GB recommended). Only the model in use is held in memory (one at a time), so 8 GB is workable.
- GPU: optional. The Windows build uses a GPU (AMD, NVIDIA, or Intel) automatically when present and falls back to CPU otherwise. No extra toolkit is needed beyond your normal graphics driver.
- Disk: about 15 GB free (roughly 6 GB of models plus dependencies).
- Python: 3.13. The build is pinned and tested against 3.13.12.

### Recommended
- RAM: 16 GB or more for the large model.
- A GPU for noticeably faster replies.
- SSD for faster model loading.

---

## 2. Installation

### Step 1: Install Python 3.13

This project is pinned to Python 3.13 and relies on prebuilt 3.13 (cp313) wheels. Use 3.13, not an older or newer minor version.

Windows:
1. Download Python 3.13 from python.org.
2. During installation, enable "Add Python to PATH" and the py launcher.
3. Verify in PowerShell:
   ```powershell
   py -3.13 --version
   # Should show: Python 3.13.x
   ```

macOS:
```bash
brew install python@3.13
```

Linux:
```bash
sudo apt update
sudo apt install python3.13 python3.13-venv python3.13-dev
```

### Step 2: Get the Project

Clone the repository or unpack the ZIP, then open a terminal in the project directory.

Windows PowerShell:
```powershell
cd "C:\path\to\Aegis-Synthesis-Architecture"
```

macOS/Linux:
```bash
cd ~/path/to/Aegis-Synthesis-Architecture
```

The package __init__.py files are part of the repository, so no manual file creation is required. The models and data folders are created automatically at runtime; you do not need to create them by hand.

### Step 3: Create a Virtual Environment

Windows:
```powershell
py -3.13 -m venv venv
venv\Scripts\activate
```

macOS/Linux:
```bash
python3 -m venv venv
source venv/bin/activate
```

Your prompt should now begin with (venv).

### Step 4: Install Dependencies

All dependencies are pinned to versions that publish prebuilt Python 3.13 wheels, so nothing compiles from source. Install torch and llama-cpp-python from their CPU wheel indexes first, then the pinned requirements.

All platforms:
```bash
python -m pip install --upgrade pip wheel
python -m pip install "setuptools<82"

pip install torch --index-url https://download.pytorch.org/whl/cpu
pip install "llama-cpp-python==0.3.2" --only-binary :all: --extra-index-url https://abetlen.github.io/llama-cpp-python/whl/cpu

pip install -r requirements.txt
```

Notes:
- torch and llama-cpp-python are intentionally not listed in requirements.txt. They come from the CPU wheel indexes above. See the comments in requirements.txt.
- llama-cpp-python is pinned to 0.3.2 because that is the only version with a Windows cp313 CPU wheel on the abetlen index. Newer versions crash at model load.
- On Windows, clipboard and window context use pygetwindow, which is already in requirements.txt.

Verify the install:
```bash
python -c "import torch, gradio, llama_cpp, sentence_transformers; print('dependencies OK')"
```

---

## 3. Building a Standalone Executable (Windows)

By default the Windows executable is built with GPU acceleration (Vulkan), so
one exe uses whatever GPU is present and falls back to CPU. That build compiles
llama-cpp-python from source and needs a one-time toolchain on the build
machine; the full prerequisites and steps are in `docs/BUILD_GPU_BACKENDS.md`.
A CPU-only fallback build is available with `BUILD_EXE.bat cpu` for machines
without that toolchain. To produce a standalone Aegis.exe, run the build script
from the project root:

```bat
BUILD_EXE.bat
```

What it does:
- Checks for Python 3.13.12 via the py launcher.
- Creates the venv and upgrades pip, then pins setuptools below 82.
- Installs torch and llama-cpp-python from their CPU wheel indexes.
- Installs the rest of requirements.txt with --only-binary :all: so a package with no wheel fails immediately instead of trying to compile. A scoped exception is used for pygetwindow, pyrect and proxy_tools (used by pywebview), which are pure-Python sdist-only packages.
- Builds with PyInstaller using assistant_gui.spec, without a console (`console=False`): the exe opens Aegis in its own window (pywebview with Microsoft Edge WebView2) and, when WebView2 is missing, opens a console window and the browser itself, as earlier versions did.
- Copies config.yaml next to the executable.

The build does not bundle the models or data folders. They are created next to the executable at runtime, and the default model downloads on first launch. The executable anchors all of its paths (models, data, config.yaml) to its own folder, so it works regardless of which directory you launch it from.

For a clean rebuild:
```bat
rmdir /s /q venv build dist
BUILD_EXE.bat
```

---

## 4. First Run

With the virtual environment active:

```bash
python -m src.main_gui
```

Or run the built executable from the dist folder.

What happens on first run:
1. Model download (a few minutes): both models download into the models folder - the default (Llama-3.2-3B-Instruct-Q4_K_M.gguf, about 2 GB) and the large (Mistral-7B-Instruct-v0.3-Q4_K_M.gguf, about 4 GB), roughly 6 GB total. Only the active model is loaded into memory; the other stays on disk until you switch to it.
2. Embedding model download (a minute or two): a small sentence-transformers model downloads.
3. The server starts. The executable shows the app in its own window, after a Starting Aegis screen that shows the progress; run from source (or without WebView2), your browser opens to http://127.0.0.1:7860.

If you have already placed the GGUF files in the models folder, no download happens.

### Expected console messages (safe to ignore)
When the executable runs in its own window these lines go to `data/logs/aegis.log` next to `Aegis.exe` instead (when the log passes 2 MB it is kept as `aegis.log.1` at the next start).
```
ggml_vulkan: Found 1 Vulkan devices:
[hardware] CPU threads: ... | RAM: ... | GPU: ... | llama backend: ...
[ctx] GPU sizing by VRAM: ... => n_ctx=...
[model:default] planned n_ctx=... n_gpu_layers=-1 (loads on first use)
llama_new_context_with_model: n_ctx_per_seq (4096) < n_ctx_train (131072)
```
The `ggml_vulkan`, `[hardware]`, `[ctx]`, and `[model:...]` lines report the detected hardware and how the context size was chosen; `n_gpu_layers=-1` means all layers were offloaded to the GPU (0 means CPU). The `n_ctx_per_seq` line is informational.

During chat the console also prints `[web?]` (the web decision and lookup), `[search]` (provider results; with DuckDuckGo, `backend=duckduckgo ... 0 results` followed by `backend=auto` is the normal fallback), `[ctx]` (history trimmed to fit the context window) and `[mem]` (background summary and fact updates) lines. They are diagnostic only.

---

## 5. Using Aegis

### Basic Chat
1. Type your message in the "Your Message" box.
2. Press Enter or click Send.
3. Tokens stream in as the model responds.
4. Use Stop to cancel a response.

### Available Tools

With web access on, the chat uses the web tools automatically: a message with a link or a site name (for example `python.org`) reads that page with fetch_url, and a question that needs current information is searched and the top results read with research_web. The other tools in the table are registered, but the chat does not call them on its own (it reads the knowledge base directly on turns that look something up); a collaboration session may call kb_query, fetch_url and search_web.

| Tool | What it does | Example |
|------|--------------|---------|
| research_web | Searches the web and reads the top results | "What's the weather in Tokyo?" |
| search_web | Returns a search result list | |
| fetch_url | Retrieves webpage content | "Summarize https://example.com" |
| calc | Safe math evaluation | "What's 15% of 380?" |
| kb_add | Stores a fact in the knowledge base | "Remember that my birthday is June 15" |
| kb_query | Searches stored facts | "When is my birthday?" |
| now | Current date and time | "What day is it?" |

### UI Components

Main chat area: the conversation, the message box, and the Send/Stop/Clear/Export buttons.

Right sidebar:
- Suggestions: output from the proactive agents, with a "Use Last Suggestion" button. (Proactive agents are off by default; see below.)
- Assistant settings: system prompt (Reset to default), web lookup time limit, page reuse times, Suggest facts about me for the Memory Inbox, Use my profile, Proactive suggestions with quiet hours and suggestions per minute, and a read-only Advanced (restart required) section. Press Save assistant settings; changes apply from the next message.
- Models: switch between "default" (faster) and "large" (more capable). The dropdown shows the active model.
- Web Access: turn on "Enable web access" (the master switch, off at each start) to let Aegis use the internet, then either allow all sites or edit the allowed-domains list, and pick a search provider (Tavily works with no key). Changes save automatically.
- Memory Inbox: approve facts before they are stored. Pending facts are listed when the page loads; press Refresh to see facts added since.
- Local Identity: your Peer ID, Verify Key and fingerprint, to give to a person you collaborate with.
- Contacts & Collaboration: contacts, incoming collaboration requests (Approve/Decline), invites, the Ask peer box and the session log. Used only when collaboration is turned on (see Multi-Device Collaboration below); can be ignored on a single device.
- Feedback & Learning: whether your ratings and corrections are used in answers and how similar a question must be, style learning, your saved feedback and corrections, and an export of the corrections. See Rating Responses below.

### Rating Responses
Use Good, Bad, or Needs Correction under each response. Needs Correction reveals a box where you type the corrected answer; press Enter to save it. Ratings are saved in data/conversations/feedback.db, and rating the same answer again replaces the earlier rating.

With "Use my feedback in answers" on (Feedback & Learning panel, on by default), each new question is compared with the questions you rated. For similar ones (similarity at or above the slider value, default 0.75), the model is given up to two of your corrections to follow, one answer you rated bad to avoid, and one answer you rated good as an example of the style and detail you like. This adds only a few milliseconds per message.

Corrections you saved in older versions (data/training/corrections.jsonl) are imported once on the first start; the old file is left in place.

Style learning (on by default) adapts the reply length and tone to how you write, after 5 messages, from your last 200; it is stored in data/user_data/style_patterns.json. Turn it off or press Reset style in the same panel.

### Memory System
Aegis uses consent-based memory. During chat it may distill facts about you (only when "Suggest facts about me for the Memory Inbox" is on in Assistant settings, distill_facts in config.yaml, and only on turns that looked something up). Those appear in the Memory Inbox as pending (press Refresh in the inbox to see new ones). You must approve them before they are stored and used in future conversations.

Separately, within a conversation Aegis keeps track of what was said. As many recent turns as fit the model's context are sent with each message. Older turns are condensed into a short summary, and facts you stated (names, numbers, dates, decisions, preferences) are pinned, up to 15 per conversation, with a newer value replacing an older one. This upkeep runs in the background only after 3 seconds of quiet and stops as soon as you send a message, so replies never wait for it.

### Proactive Agents
Two background agents exist: Sentinel (clipboard and active-window suggestions) and Curator (suggestions from your saved facts). They are disabled by default because they run the model in the background alongside the chat and add latency. They use whichever model is currently active.

When on, Sentinel reads your clipboard (the first 500 characters) and the title of the active window every 3 seconds and sends them to the local model only, never to peers or the web; anything you copy, a password too, goes into that local prompt. Both agents use the chat model, so a chat can wait behind them, and they may load the model before you chat.

To enable them, tick Proactive suggestions in Assistant settings and press Save assistant settings. They start at once (no restart); reload the page to see the Proactive Feed, which shows the last 15 suggestions, updated every 2 seconds. Unticking stops them at once. Quiet hours (start and end, 0-23; equal values mean none) and Suggestions per minute are in the same panel.

To keep them off you do not need to do anything. To force them off even if turned on in the panel:
```bash
# Windows
$env:AEGIS_PROACTIVE = "0"
python -m src.main_gui

# macOS/Linux
AEGIS_PROACTIVE=0 python -m src.main_gui
```

### Model Switching
- default (Llama-3.2-3B): faster, lower RAM, good for most tasks.
- large (Mistral-7B): more capable, higher RAM, better for complex tasks.

Open the Models accordion and pick from the dropdown. The dropdown shows the active model. Only one model is resident at a time, so switching unloads the current model and loads the chosen one, which takes a few seconds on the first message after the switch. Your conversation carries over.

---

## 6. Troubleshooting

### "ModuleNotFoundError: No module named 'src.core'"
Activate the virtual environment first:
```bash
# Windows
venv\Scripts\activate
# macOS/Linux
source venv/bin/activate
```

### A dependency tries to compile from source / "stdalign.h" error
This happens when a package is installed without a matching prebuilt wheel. Make sure you are on Python 3.13, and install using the pinned requirements.txt (and the torch / llama-cpp-python wheel index commands above) rather than installing packages unpinned. The build script enforces this automatically with --only-binary :all:.

### "argument of type 'bool' is not iterable" on a chat request
This was a Gradio 4 / pydantic incompatibility. The project is on Gradio 5, which fixes it. If you see it, your environment still has an old Gradio; reinstall from the pinned requirements.txt in a clean venv.

### "No module named 'audioop'"
Python 3.13 removed the audioop standard-library module. It is supplied by audioop-lts, which Gradio pulls in. Install from the pinned requirements.txt in a clean venv.

### The Aegis window is blank, or "Aegis could not start"
When WebView2 is missing, Aegis uses the console and browser instead, so a blank window means WebView2 is installed but broken: repair or reinstall the Microsoft Edge WebView2 Runtime, or start with `AEGIS_BROWSER=1` to use the browser (`$env:AEGIS_BROWSER = "1"; .\Aegis.exe` in PowerShell). "Aegis could not start" says what went wrong (a `config.yaml` error names its line); the full output, traceback included, is in `data/logs/aegis.log`.

### "Aegis is already running"
Another copy already uses that port (in the window version a box says so; in the console version the console says so and waits for a key). Use the open copy, or start a second copy from its own folder with another `AEGIS_GUI_PORT` (see "Two instances on one PC").

### "Database is locked"
Close all Aegis windows and remove the SQLite side files, then restart:
```bash
# Windows
del data\**\*.db-wal
del data\**\*.db-shm
# macOS/Linux
rm data/**/*.db-wal data/**/*.db-shm
```

### Slow responses
- Switch to the default model.
- Lower ctx_size for a model in config.yaml (for example 2048). Note the app auto-sizes context to your hardware; ctx_size acts as a floor.
- The GPU build offloads to the GPU automatically when one is present. On a CPU-only machine, fewer threads are the main lever; there is no GPU to enable.

### Model did not download
Models auto-download on first run. To place one manually, check the filename and URL in config.yaml, create the models folder if needed, and download into it:

Windows (PowerShell):
```powershell
Invoke-WebRequest -Uri "https://huggingface.co/bartowski/Llama-3.2-3B-Instruct-GGUF/resolve/main/Llama-3.2-3B-Instruct-Q4_K_M.gguf?download=true" -OutFile "models\Llama-3.2-3B-Instruct-Q4_K_M.gguf"
```

macOS/Linux:
```bash
curl -L -o models/Llama-3.2-3B-Instruct-Q4_K_M.gguf "https://huggingface.co/bartowski/Llama-3.2-3B-Instruct-GGUF/resolve/main/Llama-3.2-3B-Instruct-Q4_K_M.gguf?download=true"
```

For the large model, use the Mistral-7B-Instruct-v0.3-Q4_K_M.gguf URL from config.yaml the same way.

### "[mesh] relay ... not reachable" in the console
Collaboration is on but the relay at the relay address is not running or not reachable. Aegis keeps working and retries in the background. In Contacts & Collaboration, check **Collaboration status**, the **Relay address**, and that one machine has **Host the relay on this PC** ticked (or runs the relay on its own as shown under Multi-Device Collaboration); also check the firewall on the relay machine. If you do not use collaboration, untick **Enable collaboration** and press **Save and apply**.

### "[mesh] relay refused peer id ..."
The relay already has a different key recorded for your Peer ID (it remembers which key first used each ID). This happens if your keys in `data/keys` were replaced while the relay kept the old record. On the relay machine, stop the relay and remove your ID's line from `relay_owners.json` (in `data`, or the `--state` file), then start it again.

---

## 7. Advanced Features

### Multi-Device Collaboration
Two Aegis instances can collaborate through a relay. It is off by default. Turn it on in the GUI: the settings are at the top of **Contacts & Collaboration**.
1. On the machine that will run the relay, tick **Enable collaboration** and **Host the relay on this PC**, and leave **Relay address** at `ws://127.0.0.1:7861` (the relay listens on the port in that address). To accept the other machine, set **Who can reach my relay** to **My network** and allow TCP port 7861 in that machine's firewall for the local network only. Do not expose the relay to the internet.
2. On the other machine, tick **Enable collaboration** and set **Relay address** to `ws://<relay machine IP>:7861`.
3. Press **Save and apply** on each. Changes take effect at once (no restart); **Collaboration status** shows the connection, the number of peers and whether your relay is running. Then follow "Collaborating with another Aegis" in the README: exchange Peer ID and Verify Key from Local Identity, confirm fingerprints, add and trust each other in Contacts & Collaboration, invite with a scope, approve, and use Ask peer.

The panel saves these settings to `config.yaml`, rewriting the file without its comments:
```yaml
collab:
  collab_enabled: false     # Enable collaboration
  nexus_url: "ws://127.0.0.1:7861"   # Relay address (ws:// or wss://, host and port, no path)
  host_relay: false         # Host the relay on this PC (only while collaboration is on)
  relay_host: "127.0.0.1"   # Who can reach my relay: 127.0.0.1 = This PC only, 0.0.0.0 = My network,
                            #   or one IPv4 address of this PC (set here; the panel then offers it)
```
The `AEGIS_NEXUS_URL` environment variable, if set, replaces the relay address (the status line says so), including the port a hosted relay listens on.

The relay can also run on its own (from source):
```bash
python -m src.nexus_server --host 127.0.0.1 --port 7861 --state data/relay_owners.json
```
Use `--host 0.0.0.0` (with the firewall rule above) to serve other machines. The relay makes each client prove with its key that it owns its Peer ID, remembers which key owns each ID in the `--state` file (default `data/relay_owners.json`; when started with the uvicorn CLI, `AEGIS_RELAY_STATE` or that default, and add `--ws-max-size 262144`; the relay hosted by Aegis keeps it in `data/relay_owners.json`), forwards only collaboration messages up to 256 KiB, and rate-limits each connection. It only forwards encrypted messages, but it sees which Peer IDs are connected and when they talk, so run it on a network you trust.

#### Two instances on one PC
To try collaboration on one computer, run two copies of Aegis, each from its own folder (its own `config.yaml`, `data` and identity keys; for `Aegis.exe`, copy the whole folder). Both use port 7860 by default, so start the second one on another port. Two environment variables control this:
- `AEGIS_GUI_PORT`: the port the app listens on (default `7860`). The app is then at `http://127.0.0.1:<port>`.
- `AEGIS_NO_BROWSER=1`: do not open the browser at startup (and, for the exe, no window); open the address yourself.

```bash
# Windows (PowerShell), in the second copy's folder
$env:AEGIS_GUI_PORT = "7870"
.\Aegis.exe            # or: python -m src.main_gui

# macOS/Linux
AEGIS_GUI_PORT=7870 python -m src.main_gui
```
Let only one copy host the relay; the other keeps **Relay address** at `ws://127.0.0.1:7861`. Assistant settings > Advanced (restart required) shows the port each copy is using. Each copy opens its own window. Starting a copy on a port another copy already uses shows "Aegis is already running" and exits (in a box in the window version; in the console version the console shows it and waits for a key).

### Window or browser
On Windows the executable opens Aegis in its own window (Microsoft Edge WebView2, part of Windows 10 and 11) and falls back to a console window plus the browser when WebView2 is missing or cannot start (after about 20 seconds). Links that leave the app open in the default browser. Closing the window shuts Aegis down cleanly. Environment variables:
- `AEGIS_BROWSER=1`: use the console and the browser, as earlier versions did.
- `AEGIS_NO_BROWSER=1`: no window and no browser (open the address yourself).
- `AEGIS_WINDOW=1`: use the window when running from source (`python -m src.main_gui`), which otherwise uses the browser.

### Headless Mode
Run without a GUI:
```bash
python -m src.main_headless
```
Headless mode always connects to the relay (it ignores `collab_enabled`; `nexus_url` and `host_relay` still apply). With no one to approve them, it declines every incoming collaboration invite, and it does not answer peer questions.

### Code Execution (experimental)
Assistant settings > Advanced (restart required) shows whether it is on. It cannot be turned on from the app.
Aegis can run Python in a sandbox. This is experimental and not fully secure; only enable on trusted systems.
1. In config.yaml set:
   ```yaml
   assistant:
     allow_code_exec: true
   ```
2. Restart Aegis.

### Exporting corrections for fine-tuning
Aegis does not fine-tune models. If you want to train a model on your corrections with a separate tool, press Export for fine-tuning in Feedback & Learning: it writes data/training/corrections_export.jsonl, one {"instruction", "output"} pair per line, oldest first. Fine-tuning in practice needs an NVIDIA GPU, and the result must be converted to GGUF to use it in Aegis. Corrections already improve answers without this, through "Use my feedback in answers".

### Configuration Reference (config.yaml)

Models (per entry):
```yaml
models:
  - name: "default"
    path: "models/Llama-3.2-3B-Instruct-Q4_K_M.gguf"
    url: "https://huggingface.co/.../Llama-3.2-3B-Instruct-Q4_K_M.gguf?download=true"
    ctx_size: 4096       # floor; the app auto-sizes up to the hardware and model max
    n_gpu_layers: 0      # 0 = auto (offload all layers when a usable GPU is present)
```

Assistant:
```yaml
assistant:
  max_reasoning_steps: 5     # still accepted, no longer used
  tool_timeout_sec: 20       # a web search returns what it has read just before this
  allow_web_search: true     # ignored at startup: web access always starts OFF
  proactive_enabled: false   # background agents off by default
  distill_facts: false       # default off; the fast path never distills regardless
  quiet_hours: [23, 7]       # list: [start_hour, end_hour]
  suggestions_per_min: 5
  allow_domains:
    - "wikipedia.org"
    - "pypi.org"
  allow_code_exec: false
  use_feedback: true           # Use my feedback in answers (Feedback & Learning)
  feedback_min_similarity: 0.75  # How similar a question must be (0.5-0.95)
  style_learning: true         # Style learning
  # Optional, not in the shipped config.yaml (defaults shown):
  web_cache_ttl_min: 720       # minutes a page read by fetch_url is reused
  research_cache_ttl_min: 60   # minutes a page read by a web search is reused
```

Thread count is chosen automatically from your CPU; it is not a per-model config key. Context size and GPU offload are also chosen automatically from your hardware at startup (ctx_size is a floor; n_gpu_layers: 0 means auto). The startup console prints `[hardware]` and `[ctx]` lines showing what was detected and chosen.

---

## Additional Resources
- README.md: overview and quick start.
- CHANGELOG.md: version history.
- config.yaml: full configuration.
- src/: source code.
