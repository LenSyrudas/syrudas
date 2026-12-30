# Syrudas AI — Setup Guide

This guide covers everything from "I just want to use it" to "I want to hack
on it and build my own releases."

- [1. Quick start (portable app)](#1-quick-start-portable-app)
- [2. Setting up a model backend](#2-setting-up-a-model-backend)
- [3. Configuring providers](#3-configuring-providers)
- [4. Using agent mode](#4-using-agent-mode)
- [4A. The agent swarm](#4a-the-agent-swarm)
- [4B. Multi-GPU setups with LM Studio](#4b-multi-gpu-setups-with-lm-studio)
- [5. MCP servers](#5-mcp-servers)
- [6. File attachments](#6-file-attachments)
- [7. Knowledge (local RAG)](#7-knowledge-local-rag)
- [8. Deep research](#8-deep-research)
- [9. Writing editor](#9-writing-editor)
- [10. Blind arena](#10-blind-arena)
- [11. Model cookbook](#11-model-cookbook)
- [12. Appearance & accessibility](#12-appearance--accessibility)
- [13. Using your models from other tools (VS Code etc.)](#13-using-your-models-from-other-tools)
- [14. Running from source (developers)](#14-running-from-source-developers)
- [15. Building the exe and releases](#15-building-the-exe-and-releases)
- [16. Privacy & security](#16-privacy--security)
- [17. Troubleshooting](#17-troubleshooting)

---

## 1. Quick start (portable app)

**Requirements:** Windows 10/11. Windows 11 already includes the WebView2
runtime the app window uses.

**Get it from
[Releases](https://github.com/LenSyrudas/syrudas/releases/latest)** — the file named
`SyrudasAI-vX.Y.Z-win64.zip`. Not the green *Code* button and not *Source code (zip)*:
those are the source, they contain no application, and they will not run.

1. Unzip `SyrudasAI-vX.Y.Z-win64.zip`. It contains a single **`SyrudasAI`**
   folder — move that folder wherever you want to keep it (e.g.
   `C:\SyrudasAI`), not your Downloads folder. The app stores everything
   (`data\`, `plugins\`) inside that folder, so keep it together. There's
   nothing to rename.
2. Double-click **SyrudasAI.exe**.
   - If Windows shows *"Windows protected your PC"*, that is SmartScreen
     being cautious about unsigned apps: click **More info → Run anyway**.
3. A Syrudas window opens. If a local model server (Ollama or LM Studio) is
   already running, Syrudas detects it on first launch and configures it
   automatically — pick a model in the top bar and chat.
4. Closing the window stops the app. Launching the exe again while it's
   already running just opens a new window onto the same instance.

Your data never leaves the folder: conversations and settings are in
`data\syrudas.db`, logs in `data\syrudas.log`.

## 2. Setting up a model backend

Syrudas talks to model servers; it doesn't bundle one. The easiest path:

### Ollama (recommended)

1. Install from <https://ollama.com> and let it run in the background.
2. Pull a model. For agent mode you want one that supports **tool calling**:

   ```powershell
   ollama pull llama3.1:8b
   ```

   (`gemma3` and most embedding models do *not* support tools — fine for
   plain chat, not for agent mode.)

### LM Studio

Start LM Studio's local server (default `http://localhost:1234`). Syrudas
auto-detects it on first run just like Ollama.

### Hosted APIs (OpenRouter, OpenAI, any OpenAI-compatible service)

No install needed — just an API key. See the next section.

## 3. Configuring providers

**Settings → Model providers → Add provider.**

A *provider* is one configured connection. The builtin type is
**OpenAI-compatible**, which covers:

| Backend | Base URL | API key |
|---------|----------|---------|
| Ollama | `http://localhost:11434/v1` | — |
| LM Studio | `http://localhost:1234/v1` | — |
| OpenRouter | `https://openrouter.ai/api/v1` | your key |
| OpenAI | `https://api.openai.com/v1` | your key |
| vLLM / llama.cpp server | wherever you run it | usually — |

Two more provider types ship as optional connectors (in the `plugins\` folder):

- **Anthropic (Claude)** — pick the *Anthropic (Claude)* type and paste an API key from
  <https://platform.claude.com/>. Models (Claude Opus, Sonnet, Haiku…) are listed live.
- **Google (Gemini)** — pick the *Google (Gemini)* type and paste an API key from
  <https://aistudio.google.com/>. Only chat-capable Gemini models are listed.

Both support streaming and agent-mode tool calling.

Use **Test** on any provider card to verify the connection. Models from all
providers appear in the model picker in the top bar. Keys are stored locally
and shown masked afterwards.

Want a backend that doesn't speak the OpenAI dialect? Drop a provider plugin
(a single Python file subclassing `ModelProvider`) into the `plugins\`
folder next to the exe and restart — see `plugins/example_echo.py` in the
source tree for the template.

## 4. Using agent mode

Toggle **Agent mode** in the top bar (pick a tool-capable model first).
The model can then:

- run PowerShell commands — **every command pauses for your Approve/Deny**,
- read, list, and write files (writing *outside* the workspace also asks first),
- search the web, and **fetch** web pages (fetches ask first, and private/LAN
  addresses are always refused),
- remember durable facts across conversations and search them,
- search your indexed documents (see [Knowledge](#7-knowledge-local-rag)),
- use any tools from connected MCP servers — **these ask first too**, because a
  server can expose anything and Syrudas can't tell what from its tool list.

**File access:** by default the file tools only see the agent workspace
(`data\workspace`). To let the agent work on real folders, go to
**Settings → Agent file access** and grant paths (e.g. `D:\projects\myapp`).
The agent can then use absolute paths inside granted folders; everything
else is refused. Remove a grant any time.

**Agent memory:** when you share something worth keeping (a preference, a
project detail, a decision), the agent can save it, and it's shown to the
agent at the start of future agent-mode conversations. Review, add, and
delete memories under **Settings → Agent memory**. Plain chat never sees
them, and nothing is saved silently — each save shows up as a tool card.

## 4A. The agent swarm

**Swarm** in the sidebar hands a whole task to a small team of agents instead
of a single chat model: a **planner** breaks the task into steps, a **coder**
implements each step as real files on disk, a **reviewer** critiques the code,
and a **tester** actually runs it — then the loop fixes what failed, up to a
few iterations. It's built for "build me a small game / tool / script" sized
jobs, and everything it writes lands in a folder you choose.

### Setup

1. **The swarm engine** is a small Python project (stdlib-only). Syrudas
   looks for it at `D:\Local Projects\codex-agent` by default; point
   elsewhere with the `SYRUDAS_SWARM_PATH` environment variable (a folder
   containing `main.py` and `config.json`). If the Swarm view says
   *"Swarm unavailable — check SYRUDAS_SWARM_PATH"*, that's what it's telling
   you.
2. **A Python 3.x interpreter.** The packaged exe can't run the swarm itself,
   so it looks for a real Python (`py` launcher, then `python`). If your
   default Python is experimental or broken, set `SYRUDAS_SWARM_PYTHON` to a
   good one, e.g. `C:\Users\<you>\AppData\Local\Programs\Python\Python313\python.exe`.
   Note: apps already running keep the environment they started with —
   relaunch Syrudas after changing either variable.
3. **A model backend the swarm can reach.** Its `config.json` points at an
   OpenAI-compatible endpoint — for LM Studio that's
   `http://localhost:1234/v1`. Start LM Studio's server (Developer tab →
   Start Server, or `lms server start`) and load the models you want to use
   (or let them load on demand).

### Using it

- **Tell the orchestrator the project and goal, then press Start swarm.** The
  **Project** field takes either a folder path (`D:\projects\cube-game`) or a bare
  name (`cube-game`, created under the app's `data\projects\` folder). Enter the
  goal in the box at the bottom and press **Enter** (Shift+Enter for a newline).
  Be concrete: "a browser game where a cube collects coins, arrow keys to move"
  works far better than "make a game". The orchestrator creates the project folder
  if needed, asks the local planner to split the goal into a task graph, and starts
  the agent swarm in that folder.
- **Preview plan** asks the planner for the task graph first and lets you edit each
  task's workspace and text before starting. **Direct run** sends one task straight
  to the swarm without the orchestrator.
- **Runs until done**: the orchestrator retries failed tasks automatically and
  keeps going until the project succeeds, becomes **blocked** after repeated
  no-progress escalations, or you press **Stop**. Each attempt is snapshotted
  under `data\workspace_snapshots` with a diff in `data\workspace_diffs`;
  ordinary failures roll back to the last good state. Preflight checks/installs
  pytest and checks Node/npm before starting.
- **Report bug**: on a finished project, describe a bug you found. The
  orchestrator adds it to `PROJECT.md`, writes a regression test when the model
  can, records a lesson, and reopens a fix session automatically.
- **Orchestrator playbook skills**: the top-level orchestrator's planner, plan
  critic and bug regression-test writer get orchestrator-only skill cards from
  the engine's `skills/` dir (grilling with docs, to-spec, wayfinder, research,
  implement-spec, improve-codebase-architecture, codebase-design,
  domain-modeling, TDD). Task briefs name the swarm agents that must act and the
  plan carries an `agents` directive: optional stages (explorer, polisher,
  compiler, asset, docs, release) are skipped when omitted, while planner,
  coder, reviewer, tester, debugger, archivist and auditor always stay on. The
  plan preview shows agent chips and lets you toggle the optional agents per
  task. Applied cards are logged as `[orchestrator-skills] role=... cards=...`.
  Disable with `SYRUDAS_ORCHESTRATOR_SKILLS=0`; tune the budget with
  `SYRUDAS_ORCHESTRATOR_SKILLS_MAX_CHARS` (default 9000).
- **Retention**: old terminal sessions/runs and workspace snapshots/diffs are
  pruned after 30 days (override with `SYRUDAS_HISTORY_RETENTION_DAYS`). Skill
  evolution is throttled to every 5 sessions or a 2-failure streak
  (`SYRUDAS_SKILL_EVOLUTION_EVERY`; disable with `SYRUDAS_SKILL_EVOLUTION=0`).
  The runtime engine is the evolving copy; adopted/rolled-back cards are
  mirrored back to the engine source checkout (`SYRUDAS_ENGINE_SOURCE`, default
  `D:/Local Projects/codex-agent`) so a later source -> runtime sync cannot
  overwrite them.
- **Model settings & workspace override** (collapsed under Advanced): choose a
  model profile, override individual role models, pick the **Orchestrator planner**
  (splits your goal into tasks before the swarm starts) or the **Swarm planner**
  (the PlannerAgent inside each run), or point a run at a different workspace
  folder. When no orchestrator planner is picked (and
  `SYRUDAS_ORCHESTRATOR_MODEL` is unset), planning uses the selected profile's
  planner model (Forge -> Codestral, Everyday -> Qwen 3.8, Heavy ->
  Qwen3-Coder-Next, Reasoning -> GPT-OSS 20B) so it does not cold-start a
  different model on the same GPU as the run's agents. Your picks are remembered
  in the browser.
- **Runs survive navigation.** Starting a task creates an entry in the
  sidebar's **Swarm runs** list — you can switch to another view or close the
  tab and the run keeps going; click the entry to reattach and watch it
  stream. **Stop** cancels a live run; the trash icon deletes a finished one.
  Closing the whole app window stops the Syrudas server itself, which ends
  any run in progress.
- When it finishes you get a report: what was planned, which files were
  written (shown as chips), and whether the tests passed. Full events and the
  report are on disk under the swarm's `runs\` folder.

### Model suggestions

Bigger models plan and code noticeably better; small ones are fine for
reviewing and testing. A proven split on a dual-GPU machine:

| Agent | Suggested model | Why |
|---|---|---|
| planner | 7–9B instruct (e.g. Qwen3.5-9B) | short structured output, speed matters |
| coder | your strongest code model that fits (Qwen3.8-27B, Codestral 22B) | this stage makes or breaks the run |
| reviewer | 7–9B | checklist-style judgement |
| tester | 7–9B | mostly runs commands and reads output |

Whatever you pick, make sure its **context length** in LM Studio is at least
16k for the small agents and 32k for the coder — the coder's prompts run
8–10k tokens before it writes a line (see the next section).

## 4B. Multi-GPU setups with LM Studio

If you have more than one GPU, you can pin each model to a specific card —
e.g. a big coding model on a 24 GB card while the swarm's small agents live
on the second card.

**Check the card order first.** In LM Studio press **Ctrl+Shift+H** (Settings →
Hardware). The GPUs panel lists each card with its CUDA `deviceId` — **the
order is assigned by the driver, not by you, and it can change when your
hardware changes.** Swapping or adding a card can renumber the remaining ones,
which silently moves every pin you had. After any hardware change, open this
panel first and re-learn which number is which card.

**Pin a model:** the pin lives in the model's *default load config* — My
Models → the model's ⚙ (*Edit model default config*). These defaults apply to
every load of that model, including API loads from Syrudas and the swarm. On
disk they are one JSON per model under
`C:\Users\<you>\.lmstudio\.internal\user-concrete-model-default-config\`, with
a `gpuSplitConfig` like `{"disabledGpus": [1], "priority": [0]}` (block card 1,
prefer card 0). Editing the JSON directly works too — LM Studio picks it up
on the next load.

Three gotchas:

- **Pins apply to newly loaded models only.** After changing one, unload and
  reload the model (`lms unload <model>` / `lms load <model>`, or the
  Developer tab) for it to take effect.
- **The Hardware panel and the "GPU Settings" pop-out are the *global*
  default**, not a per-model editor. Toggling a card off there disables it
  for *every* model that doesn't have its own pin.
- **Context length defaults to 8192** for models that have never been
  configured. Several agent prompts (especially the swarm coder's) are larger
  than that, and the failure looks like
  `HTTP 400 ... n_keep: 8710 >= n_ctx: 8192`. Set the model's context length
  in its default config (16k for small agents, 32k for coders) and reload.

Useful CLI (`C:\Users\<you>\.lmstudio\bin\lms.exe`): `lms ps` shows loaded
models *with their live context size* — the fastest way to verify a pin and
context actually took; `lms load` / `lms unload` manage instances;
`lms server start` brings up the API on port 1234.

## 5. MCP servers

**Settings → MCP servers → Add server.** Give it a name and the full command
line of a stdio MCP server. Example — filesystem access via the reference
server (requires Node.js):

```
npx -y @modelcontextprotocol/server-filesystem D:\some\folder
```

Enabled servers connect when an agent run starts; their tools appear to the
model namespaced by server name (e.g. `filesystem_list_directory`). The
first `npx` run downloads the package, so the first agent start after adding
one can take a minute.

**Every MCP tool call asks for your approval**, the same as a shell command. A
server runs with your privileges and can expose anything — a file write, a shell
wrapper, an API client — and nothing in the tool list tells Syrudas which, so
registering a server adds capability without quietly widening what the model may
do unattended. A server tool whose name collides with a builtin is skipped rather
than allowed to replace it; rename the server if you need it.

## 5½. Chat features worth knowing

- **🎭 System prompt / persona** (topbar): sets the assistant's role for the
  current conversation; save frequently-used ones as presets. New chats start
  with whatever the panel holds.
- **🎛 Tuning** (topbar): temperature and max-tokens for your requests; leave
  untouched for backend defaults.
- **↻ Regenerate** (under the last reply) and the **✎ pencil** on your last
  message (hover): retry a weak answer, or pull your message back into the
  composer to fix and resend. If the backend fails mid-regenerate, the old
  reply is restored.
- **⤓ Export** (topbar): download the conversation as Markdown.
- Long conversations are automatically trimmed to fit the model: the system
  prompt and newest messages always survive; the oldest turns fall off first.

## 6. File attachments

In any chat, click **📎** or drag files onto the message box. Supported:
code, text, markdown, CSV, JSON, logs, and **PDFs** (text is extracted).
Binary files are rejected. Very large files are truncated (the chip says
so). Attached files render as collapsible chips in your message — click to
see exactly what the model received.

Note: small local models have small context windows; a large attachment can
exceed what the model can actually ingest. For big documents prefer a
long-context model.

## 7. Knowledge (local RAG)

**Settings → Knowledge.** Index your own files and folders so the agent can
quote from documents far larger than the context window — everything stays on
your machine.

1. **Pick an embedding model.** Choose a provider and an embedding model
   (e.g. Ollama/LM Studio serving `nomic-embed-text`), then **Save & test**.
   Switching the embedding model later clears the index, because vectors from
   different models aren't comparable.
2. **Index a file or folder.** Enter a path (must be the workspace or a
   granted folder — see [Agent file access](#4-using-agent-mode)). Text, code,
   and PDFs are chunked and embedded. Reindex or Remove sources any time; the
   built-in search box lets you sanity-check what will be retrieved.

In agent mode the model uses the read-only `knowledge_search` tool to pull
the most relevant passages before answering. Deep Research (below) searches
the index too.

## 8. Deep research

Type a question and click **🔎 Research** in the composer (new chat only).
Syrudas plans a few web searches, reads the top sources (and your Knowledge
index), and writes a cited Markdown report with a Sources list — streamed
live, and saved as a normal conversation you can export. Fetching happens
without a per-source approval prompt (that's the point of an autonomous
research run), but the same private-address protection applies.

## 9. Writing editor

**✍ Editor** in the sidebar opens a document workspace. Documents autosave
locally. Select text and use **Improve / Shorten / Expand / Fix grammar**,
**Continue** from the cursor, or **✏ Custom** for your own instruction; the
AI suggestion streams into a panel and you **Accept** or **Reject** it. The
editor is locked while a suggestion is pending so an accepted edit always
lands where you selected.

## 10. Blind arena

**⚔ Arena** in the sidebar pits two models against the same prompt with their
names hidden (the columns are randomised). Both answers stream side by side;
you vote for the better one — A, B, tie, or both bad — and the names are then
revealed. Votes build a local win/loss leaderboard so you can find the best
model for your prompts over time.

## 11. Model cookbook

**📖 Cookbook** in the sidebar detects your CPU, RAM, and GPU and rates a
curated list of local models as *fits your GPU / tight / CPU / too big* for
your machine. If **Ollama** is running, click **Download** to pull a model
straight in (with progress); it then appears in the normal model picker.
Filter by capability (chat, tools, code, vision, embedding, reasoning).
Downloading requires Ollama specifically; the recommendations show regardless.

## 12. Appearance & accessibility

**Settings → Appearance** (or the ☀/🌙 toggle in the sidebar):

- **Theme:** System, Light, or Dark. System follows your OS.
- **Colour vision:** Default, Protanopia, Deuteranopia, Tritanopia, or
  Achromatopsia — each remaps status colours to a palette that stays legible
  and distinguishable for that type. Status is never colour-only: every state
  also has an icon and label.

Preferences are saved on this device. The app also respects your OS
*reduced motion* setting.

**Screen reader & keyboard:** every button has an accessible name (icon-only
ones included), and the conversation and document lists are keyboard-focusable
— so the workspace is usable without a mouse or with a screen reader.

**Picks up where you left off:** the view you were in and the conversation you
had open are remembered, so relaunching Syrudas returns you to the same place.

## 13. Using your models from other tools

Syrudas exposes an OpenAI-compatible API at `http://127.0.0.1:8040/v1`, so any
tool that speaks that dialect can use every backend you have configured here —
one place to manage keys and endpoints, rather than one per tool. Syrudas must
be running.

Every model from every provider you configured is available as
`<provider>/<model>` (see `GET /v1/models`). For the Continue extension in
VS Code, add to `~/.continue/config.yaml`:

```yaml
models:
  - name: Syrudas Autodetect
    provider: openai
    model: AUTODETECT
    apiBase: http://127.0.0.1:8040/v1/
    apiKey: syrudas   # any value; Syrudas doesn't check it
```

Any other OpenAI-compatible tool works the same way — point it at the base
URL and go.

## 14. Running from source (developers)

**Prerequisites:** Windows, Python 3.13 (`py` launcher), Node.js 20+.

```powershell
git clone <repo> syrudas
cd syrudas
.\setup.ps1     # venv + pip install + npm install + frontend build
.\run.ps1       # server only -> use in a browser at http://127.0.0.1:8040
```

Alternatives:

```powershell
.venv\Scripts\python.exe desktop.py                 # native desktop window
.venv\Scripts\python.exe -m uvicorn server.main:app --port 8040 --reload  # API dev
cd web; npm run dev                                 # frontend HMR (proxies /api to :8040)
```

Run everything with one command — the offline Python suites plus the frontend
unit tests, lint and typecheck. This is exactly what CI runs on every push and
pull request (see [.github/workflows/ci.yml](../.github/workflows/ci.yml)); it
exits non-zero if anything fails:

```powershell
.\run_tests.ps1              # offline suites + frontend unit/lint/build
.\run_tests.ps1 -SkipWeb     # Python only (no Node needed)
.\run_tests.ps1 -Smoke       # also run the live smoke tests (needs a model)
```

Frontend unit tests (Vitest + Testing Library, jsdom — no browser needed) cover
the thread reducer, the saved-conversation rebuild, the clipboard helper and the
sidebar's search/rename behaviour:

```powershell
cd web
npm test          # once
npm run test:watch  # re-run on change
```

The offline suites need no network, no model and no GPU — they drive the real
code against fakes. `run_tests.ps1` discovers them by globbing `scripts\test_*.py`,
so a list here would only rot; to see what exists, ask the directory:

```powershell
Get-ChildItem scripts\test_*.py | Select-Object Name
```

Any one of them runs on its own, and each prints what it covers as it goes:

```powershell
.venv\Scripts\python.exe scripts\test_agent_safety.py
```

The live smoke tests are discovered the same way (`scripts\smoke_*.py`) and are
skipped unless you pass `-Smoke`, because they need a model backend running.
They talk to a live Ollama and expect a tool-capable model to be installed.

Layout reference is in [README.md](../README.md); design rationale in
[WHITEPAPER.md](WHITEPAPER.md).

## 15. Building the exe and releases

```powershell
.\tools\build_exe.ps1       # -> SyrudasAI.exe in the project root
.\tools\build_release.ps1   # -> release\SyrudasAI-vX.Y.Z-win64.zip (exe + README + license)
```

To cut a new version: bump `APP_VERSION` in `server\config.py` **and** the
matching numbers in `tools\version_info.txt`, then run `tools\build_release.ps1`.

Notes:
- The exe is unsigned; recipients will click through SmartScreen once.
- The build fails with *Access is denied* if a built exe is currently
  running (Windows locks running executables) — close Syrudas first.

## 16. Privacy & security

Syrudas is local-first and single-user by design:

- **No telemetry, no account, no cloud.** Outbound connections go only to the
  model backends you configure and to URLs you (or an agent, under the rules
  above) request.
- **Local only.** The server binds to `127.0.0.1` and rejects requests with a
  non-loopback `Host` header, so a web page you're visiting can't quietly
  drive it. Web fetches (agent and research) refuse private/LAN/loopback
  addresses, on every redirect.
- **Consent-gated actions.** Shell commands, web fetches, and file writes
  outside the workspace each require a per-call Approve/Deny. There's no
  "always allow."
- **Keys at rest.** Provider API keys live in `data\syrudas.db` in
  **plaintext** (masked only when sent back to the UI). Anyone with read
  access to your `data\` folder can read them — keep that folder as private as
  the keys themselves. OS-keychain storage is future work.
- **What's in `data\`:** conversations, settings, memories, indexed-document
  text and embeddings, editor documents, and arena results — all local. Delete
  the folder to reset everything.

## 17. Troubleshooting

| Symptom | Cause / fix |
|---|---|
| Window doesn't open, browser tab opens instead | WebView2 runtime missing (rare off Windows 11) — install "WebView2 Runtime" from Microsoft, or just use the browser fallback. |
| "Windows protected your PC" | SmartScreen on an unsigned exe: **More info → Run anyway**. |
| Model picker says "no models" | Backend not running or wrong Base URL — use **Test** on the provider card. For Ollama confirm `ollama list` works. |
| Agent replies with the tool call as text instead of using it | The model doesn't support tool calling (e.g. `gemma3`) — switch to `llama3.1:8b` or similar. Low temperature helps small models call tools reliably. |
| Port 8040 already in use | Another Syrudas instance is running (check the tray/taskbar), or another app owns the port. A second launch of the exe intentionally opens a window onto the existing instance. |
| Attachment rejected as binary | Only text-based formats and PDFs are supported. Scanned-image PDFs with no text layer are rejected too. |
| `file_read` says "Path not in an allowed folder" | Grant the folder under **Settings → Agent file access**, or use a path inside `data\workspace`. |
| Where are the logs? | `data\syrudas.log` next to the exe (desktop app); the console when running `run.ps1`. |
| First agent run after adding an MCP server is slow | `npx` downloads the server package on first use. |
| Swarm view says "Swarm unavailable" | The engine folder wasn't found — set `SYRUDAS_SWARM_PATH` to the folder containing the swarm's `main.py`, then relaunch Syrudas. |
| Swarm fails with `HTTP 400 ... n_keep ... >= n_ctx: 8192` | The model loaded with LM Studio's factory 8k context. Raise its context length (My Models → ⚙ → context; 16k+ for small agents, 32k for coders), reload the model, re-run. |
| Swarm fails instantly with a Python error | The packaged exe needs a real Python for the engine. Set `SYRUDAS_SWARM_PYTHON` to a working 3.x interpreter and relaunch. |
| Models landed on the wrong GPU after a hardware change | CUDA device IDs get renumbered when cards are added/swapped — all pins shift with them. Check Ctrl+Shift+H in LM Studio and update each model's pin (see [Multi-GPU](#4b-multi-gpu-setups-with-lm-studio)). |
| LM Studio shows fewer GPUs than Windows | Fully quit LM Studio (tray included) and relaunch it; it enumerates GPUs at startup. |
| `nvidia-smi` fails with "Failed to initialize NVML" | Driver-stack mismatch (often after a driver update or GPU swap without a clean reinstall). LM Studio doesn't use NVML so models still work; a clean NVIDIA driver reinstall fixes monitoring. |
| A swarm run wrote files somewhere unexpected | No project was set, so a direct run used your home folder - or a too-broad one. Always give each run its own project folder. |
