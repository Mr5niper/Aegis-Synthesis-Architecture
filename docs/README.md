# Aegis Synthesis

<img width="250" height="250" alt="image" src="https://github.com/user-attachments/assets/777b0949-44b8-4943-bec2-f632390e57d9" />

A personal AI assistant that runs entirely on your own Windows PC. No cloud, no
account, no API keys. Your conversations and data stay on your machine.

There are two ways to use Aegis:

- **Just run the app:** download the release zip, extract it, and run the
  included `Aegis.exe`. No Python or developer tools needed. Start with
  "Running the app" below.
- **Build or run from source:** developers can build the executable or run from
  Python. See "Building from source" near the end.

## Features

- Local LLM: Llama 3.2 3B or Mistral 7B (GGUF), switchable at runtime. Only the
  model in use is held in memory.
- GPU-accelerated: the Windows build uses your GPU (AMD, NVIDIA, or Intel) when
  present and falls back to the CPU when not, with nothing extra to install.
- Private by design: conversations and data are stored locally on your PC.
- RAG knowledge base with semantic search, and a consent-based memory system
  that asks before saving facts about you.
- Web access you control from the app: off at every launch until you turn it on, then a choice of search provider (Tavily works with no key) and either all sites or a domain allow list you set. Paste a link or a site name such as `python.org` and Aegis reads that page; it never opens addresses on your own PC or local network. Answers that used the web end with a list of the pages actually read.
- Remembers long conversations: older turns are condensed into a short summary, and facts you state (names, numbers, decisions) are kept in view, with this upkeep done in the background while you are idle.
- Optional proactive suggestions, and collaboration with another person's
  Aegis: ask their assistant a question or let it look something up for you,
  end-to-end encrypted, with every session approved by its owner (both off by
  default).
- Runs as a single Windows executable, or from source on Windows, macOS, or
  Linux.

---

# Running the app

This section is for running the prebuilt `Aegis.exe`. You do not need Python or
any developer tools.

## What is in the release zip

After you extract the release zip you get a folder containing:

- `Aegis.exe` - the application (a single file).
- `config.yaml` - a settings file that must stay next to `Aegis.exe`.
- `README.md` - this guide.

Keep `Aegis.exe` and `config.yaml` together in the same folder. They are already
side by side in the extracted folder; just leave them that way.

## Requirements

- Windows 10 or 11 (64-bit).
- 16 GB of RAM recommended. Aegis keeps only the model you are using in memory
  (it loads one at a time), so 8 GB can work, though more is better for the
  large model.
- A GPU (AMD, NVIDIA, or Intel) is optional but makes replies much faster. The
  app uses it automatically when present; nothing beyond your normal graphics
  driver is needed. With no usable GPU it runs on the CPU.
- About 10 GB of free disk space. On first run the app downloads two AI models
  (about 6 GB total) plus a small text-processing model, and stores them next
  to the exe.
- An internet connection the first time you run it, to download the models.
  After that it works offline.

## Setup

1. Extract the zip. Right-click it and choose "Extract All", or use your usual
   unzip tool. Do not run `Aegis.exe` from inside the zip without extracting -
   it needs `config.yaml` next to it and room to create its folders.
2. Move the extracted folder somewhere you can write to, for example `C:\Aegis`.
   Avoid `C:\Program Files` and the Desktop; pick a normal folder.
3. That is it. There is nothing to install.

## Running it

Double-click `Aegis.exe`.

Aegis opens in its own window. A "Starting Aegis..." screen shows what it is
doing (on the first run, the model download progress), then the app appears in
the same window. To quit, close the window. Links in answers, such as the
sources, open in your normal web browser.

The window uses Microsoft Edge WebView2, which is part of Windows 10 and 11. If
it is missing, Aegis opens the way earlier versions did: a black console window
that stays open while Aegis runs (leave it open) and your web browser at
`http://127.0.0.1:7860`. If the browser does not open on its own, go to that
address yourself. To quit, close the browser tab and then the console window.

In its own window, Aegis writes what it is doing to `data\logs\aegis.log` next
to `Aegis.exe` (in the console version it shows in the console instead).

### Windows SmartScreen warning

Because this is a small independent app and is not code-signed, Windows may show
a blue "Windows protected your PC" box the first time. If you trust the source of
this download, click **More info**, then **Run anyway**. This warning is normal
for unsigned software and usually does not appear again.

## First launch: what to expect

The very first run is the slow one. In order, it will:

1. Download both AI models - the default (about 2 GB) and the larger one
   (about 4 GB), roughly 6 GB in total. This can take a while depending on your
   internet speed. The Starting Aegis screen (or the console) shows download
   progress.
2. Download a small text-processing model (a few seconds to a minute).
3. Load the models and open the app.

The models are saved into a `models` folder created next to `Aegis.exe`, so the
download only happens once. A `data` folder is also created next to the exe to
store your conversations and settings. Every later launch starts in well under a
minute (no downloads, just loading the models).

If nothing seems to happen for a while on first run, it is almost certainly the
model download in progress - the Starting Aegis screen (or the console window)
shows its progress.

## Using Aegis

- Type a message in the **Your Message** box and press Enter or click **Send**.
- The reply streams in as it is written. **Stop** cancels a reply in progress.
- **Clear** starts a new conversation. **Export** saves the conversation to a
  file.
- Rate replies with **Good**, **Bad**, or **Needs Correction** (then type the
  right answer and press Enter). When you later ask a similar question, Aegis
  shows the model your correction, tells it which answer you rated bad, or
  uses an answer you rated good as an example of the style you like. See
  "Feedback & Learning" below.

Things to try:

- "Hello"
- "What is 23 * 456?"
- "What is the latest stable version of Python?" (turn on web access, then it can search the web)
- "My favorite color is blue", then later "What is my favorite color?" (it keeps
  what you told it in mind for the rest of the conversation)

### Two models

Aegis comes with two AI models, both downloaded on first run, and you can switch
between them in the **Models** panel on the right:

- **default** (Llama 3.2 3B): faster, lighter, good for everyday use.
- **large** (Mistral 7B): more capable but heavier and slower, and uses more
  RAM.

Both models are downloaded on the first run, so switching does not download
anything. Only one model is loaded at a time: switching unloads the current one
and loads the other, which takes a few seconds. Your conversation carries over.

## Changing settings

Settings are in the app itself: the Web Access, Assistant settings, Feedback &
Learning and Contacts & Collaboration panels apply changes at once and save them to `config.yaml`
(next to the exe). Saving from a panel rewrites `config.yaml` without the
comments it came with; the settings themselves are kept. (The Web Access
on/off switch is the exception: it is never saved and is off at every start.)

**Assistant settings** has the system prompt (with **Reset to default**), the
web lookup time limit, how long fetched pages are reused, **Suggest facts about
me for the Memory Inbox**, **Use my profile**, and **Proactive suggestions**
with quiet hours and a rate limit. Press **Save assistant settings**; changes
apply from the next message.

Proactive suggestions are off by default. When on, Sentinel reads your clipboard (the first 500 characters) and the title of the active window every 3 seconds and sends them to the local model only, never to peers or the web.
Anything you copy, a password too, goes into that local prompt. Both agents use the chat model, so a chat can wait behind them, and they may load the model before you chat.

A few settings only take effect at startup (the models, where data is kept,
the embedding model, and code execution). **Advanced (restart required)** in
Assistant settings shows them; to change one, edit `config.yaml` in a text
editor like Notepad, save it, and restart `Aegis.exe`. The GUI port shown
there is set with the `AEGIS_GUI_PORT` environment variable instead (see
"Two instances on one PC" in INSTALL).

You do not need to touch this file to use Aegis; the defaults work out of the box.

## Feedback & Learning

Open **Feedback & Learning** in the sidebar to see and control what Aegis
learns from you. Everything stays on this PC.

- **Use my feedback in answers** (on by default): before each answer, Aegis
  looks for questions you rated or corrected before that are similar to the
  new one, and adds up to two corrections, one answer you rated bad (to
  avoid) and one you rated good (as a style example) to the model's
  instructions. Rating the same answer again replaces your earlier rating.
- **How similar a question must be to use feedback** (default 0.75): the
  match is between questions, not answers. At 0.75, "What's the name of our
  deployment tool?" matches "what is our deploy tool called?", but "How do I
  deploy with our tool?" does not; lower the slider (for example to 0.65) for
  broader matches.
- **Style learning** (on by default): Aegis adapts the length and tone of its
  replies to how you write. **Reset style** forgets what it learned.
- The panel shows how many good, bad and corrected answers are saved, and
  lists your corrections; click one and press **Delete correction** to remove
  it. **Refresh** updates the list after rating.
- Press **Save feedback settings** to apply the three settings at once; they
  are saved to `config.yaml`.
- **Export for fine-tuning** writes your corrections to
  `data/training/corrections_export.jsonl`. Aegis does not fine-tune models
  itself: training on this file needs a separate tool and, in practice, an
  NVIDIA GPU. You do not need it for corrections to work.

## Collaborating with another Aegis

Two people who each run Aegis can let their assistants work together: you ask
the other person's Aegis a question, and it answers with its own model and,
if its owner allows, its knowledge base or the web. This is off by default,
every session needs the other owner's approval, and the messages are
end-to-end encrypted.

**1. Turn it on.** Open **Contacts & Collaboration**; the settings are at the
top. Both assistants connect to the same relay, a small message forwarder
that passes along encrypted messages and never sees their content. One of you
hosts it:

- On the machine that hosts the relay, tick **Enable collaboration** and
  **Host the relay on this PC**. Leave **Relay address** at
  `ws://127.0.0.1:7861`; the relay listens on the port in that address. Under
  **Who can reach my relay**, choose **My network** so the other PC can
  connect (**This PC only** accepts only this machine), and allow that port
  (7861) through this machine's firewall for your local network only, never
  the internet.
- On the other machine, tick **Enable collaboration** and set **Relay
  address** to `ws://<IP of the relay machine>:7861`.

Press **Save and apply**. The change takes effect at once, without a restart,
and is saved to `config.yaml` (under `collab:`). **Collaboration status**
shows whether you are online, how many others are on the relay, and whether
your relay is running. If the relay cannot be reached, Aegis keeps working and
retries in the background. If the `AEGIS_NEXUS_URL` environment variable is
set, it replaces the relay address and the status says so.

**2. Exchange identities.** Open **Local Identity**. It shows your Peer ID,
Verify Key and Fingerprint, which stay the same every time you start Aegis.
Send your Peer ID and Verify Key to the other person, and get theirs.

**3. Add and trust the contact.** Open **Contacts & Collaboration**. Enter
their Peer ID, an Alias and their Verify Key, then press **Add/Update
Contact**. The contact is listed as *pending* with a fingerprint. Check that
fingerprint with the other person by phone or in person (it must match the
one in their Local Identity panel), then press **Trust Contact (by Peer ID)**.
Only trusted contacts can invite you or be invited. If a contact's key ever
changes, it goes back to pending.

**4. Invite.** Enter their Peer ID and a Scope JSON, then press **Invite to
Collaborate**. The scope is what their Aegis may do for you in this session;
list each item you want:

| Scope item   | What the other Aegis does for you |
|--------------|-----------------------------------|
| `ask`        | answers your questions with its own model |
| `kb_query`   | searches its knowledge base (an answer may then use it) |
| `fetch_url`  | reads a web page (an answer may then read a page you name) |
| `search_web` | searches the web (an answer may then search) |

An empty list allows nothing. `"args": {"max_k": 3}` limits how many
knowledge base passages one request returns (5 if you leave it out). A session lasts 10 minutes;
invite again for more time.

**5. Approve or decline.** The invited owner sees the request under
**Incoming collaboration requests**, with your alias, fingerprint, the
scope you asked for, when the session would end, and how long is left to
answer, and presses **Approve** or **Decline**. A request not answered within
2 minutes is declined.

**6. Ask, and read the log.** In **Ask peer**, pick the session, type a
question and press **Ask peer**. The answer appears in the **Session log**
below, along with any tool results and errors (for example "not allowed by
consent scope" or "busy, try again later"), newest first. If the relay is
down, the status line says the question was not sent.

**What a peer can and cannot get from your Aegis.** A question you are asked
is answered by your Aegis:

- only within the scope you approved: your knowledge base only with
  `kb_query`, and the web only with `fetch_url` or `search_web` and only if
  your own Web Access settings allow it. A peer can never say "yes" to your
  web consent question for you;
- without your chats, profile, writing style or saved personal facts. Peer
  questions and answers are kept in a separate file
  (`data/conversations/peer_sessions.db`) and never appear in your chat;
- within limits: questions up to 2000 characters, answers up to 4000, one
  question at a time with at most 2 waiting, so a peer cannot hold up your own
  chat for long.

Web lookups made for a peer come from your internet connection. Facts you
approve in the Memory Inbox are never sent to anyone.

## Privacy

Everything runs locally. The AI model runs on your own machine (on your GPU when
there is a usable one, otherwise on your CPU), your conversations are stored only
in the `data` folder on your PC, and nothing is sent to any company.
The only time Aegis reaches the internet on its own is:

- the one-time model download on first run, and
- web lookups, but only when web access is turned on (it is off at each start),
  and only when a question needs current information or you give it a link or
  site name. Your search words go to the search provider you picked in the Web
  Access panel (with DuckDuckGo, also to other public search engines when
  DuckDuckGo is busy), and pages are read only from the sites you allow there.
- collaboration, only when you turn it on (**Enable collaboration** in
  Contacts & Collaboration):
  Aegis then stays connected to the relay you set and exchanges encrypted
  messages with contacts you trusted, in sessions you approved. See
  "Collaborating with another Aegis".

## Troubleshooting

**Aegis closed immediately, or a box says "Aegis could not start".**
`config.yaml` is probably not next to `Aegis.exe`, or the folder is not writable.
Make sure both files are together in a normal folder (not Program Files), and try
again. The box says what went wrong (for example an error in `config.yaml` and
its line); the full details are in `data\logs\aegis.log`.

**The Aegis window stays blank.**
If WebView2 is missing, Aegis uses the console and browser instead, so a blank
window means WebView2 is installed but not working. Repair or reinstall the
Microsoft Edge WebView2 Runtime from Microsoft, or use the browser: open
PowerShell in the Aegis folder and run `$env:AEGIS_BROWSER = "1"; .\Aegis.exe`.
If the window cannot start at all, Aegis switches to the console and browser by
itself after about 20 seconds.

**Aegis says "Aegis is already running".**
Aegis is already open (look in the taskbar). Only one copy can use a port; to
run a second copy, see "Two instances on one PC" in INSTALL. In the window
version this is a box; in the console version the console shows it and waits
for a key.

**The browser did not open** (console version).
Open it yourself and go to `http://127.0.0.1:7860`. Make sure the console window
is still open.

**First run is stuck / taking forever.**
It is downloading the model. Watch the Starting Aegis screen (or the console
window) - if there is progress, let it finish. A slow connection can make the first run take several minutes.

**It says it cannot download the model.**
Check your internet connection and try again. If your network blocks the
download, you can place the model file manually: create a `models` folder next to
`Aegis.exe` and put the `.gguf` file there (the exact file name and download link
are in `config.yaml`).

**Replies are slow.**
Speed depends on your hardware. Aegis uses your GPU automatically when it can; on
a CPU-only machine the model runs on the CPU, which is slower. Use the **default**
model rather than **large**, and close other heavy programs.

**Windows blocked it (SmartScreen).**
See the SmartScreen note above - More info, then Run anyway.

---

# Building from source

For developers who want to build the executable or run from Python. Full setup,
usage, and troubleshooting are in `docs/INSTALL.md`; the short version follows.

Requirements: Python 3.13 (pinned and tested against 3.13.12), and the same disk
and RAM as above.

## Run from source

```bash
git clone https://github.com/Mr5niper/Aegis-Synthesis-Architecture/ aegis-synthesis
cd aegis-synthesis

python -m venv venv
# Windows:
venv\Scripts\activate
# macOS/Linux:
source venv/bin/activate

pip install torch --index-url https://download.pytorch.org/whl/cpu
pip install "llama-cpp-python==0.3.2" --only-binary :all: --extra-index-url https://abetlen.github.io/llama-cpp-python/whl/cpu
pip install -r requirements.txt

python -m src.main_gui
```

`torch` and `llama-cpp-python` are not listed in `requirements.txt`; they install
from their own CPU wheel indexes (see the comments in `requirements.txt`). The
first run downloads both models (about 6 GB total) into the `models` folder, then
opens your browser to `http://127.0.0.1:7860`. Run from source, Aegis always uses
the browser; set `AEGIS_WINDOW=1` to try its own window (Windows only).

## Build the Windows executable

```bat
BUILD_EXE.bat
```

This creates a clean virtual environment, installs the CPU wheels and pinned
requirements, and builds a single `Aegis.exe` into the `dist` folder with
`config.yaml` copied beside it. The models and data folders are not bundled; they
are created next to the executable on first run.

## Build on Linux or macOS

PyInstaller cannot cross-compile, so a Linux build must be made on Linux and a
macOS build on macOS. See `docs/BUILD_CROSS_PLATFORM.md` for the build script
(`build_executable.py` / `makefile`) and the per-platform notes. These paths are
provided but are not maintainer-tested.

## Documentation

- `docs/INSTALL.md` - full setup, first run, usage, and troubleshooting.
- `docs/BUILD_CROSS_PLATFORM.md` - Linux/macOS build path.
- `docs/CHANGELOG.md` - version history.
- `config.yaml` - configuration reference.

---

## A note on what this is

Aegis is an independent, locally-run assistant using small open models. It is not
as capable as large cloud AI services, and the smaller model can occasionally get
things wrong or phrase things oddly. Its strength is privacy and running entirely
on your own machine.
