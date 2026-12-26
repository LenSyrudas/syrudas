# Syrudas AI

## ⬇ [**Download Syrudas AI for Windows**](https://github.com/LenSyrudas/syrudas/releases/latest)

Get `SyrudasAI-vX.Y.Z-win64.zip` from that page. Unzip it, and double-click
`SyrudasAI.exe` — that is the whole install.

> **Don't use the green "Code" button, and don't take "Source code (zip)".** Those give
> you the source code, which has no application in it and will not run. If you downloaded
> something called `syrudas-master.zip` and nothing happened, that is why — go to
> [Releases](https://github.com/LenSyrudas/syrudas/releases/latest) instead.

Windows will say *"Windows protected your PC"* the first time, because the app isn't
code-signed. Click **More info → Run anyway**. Everything below this line is for people
who want to read the code or build it themselves.

---

[![CI](https://github.com/LenSyrudas/syrudas/actions/workflows/ci.yml/badge.svg)](https://github.com/LenSyrudas/syrudas/actions/workflows/ci.yml)

A local-first AI workspace for Windows, built on one bet: **the model is the most
replaceable part of this stack, so it should be the easiest piece to swap.** Every
backend — local weights or a hosted frontier API — reaches the application through one
small provider contract, and nothing above that contract knows which model is answering.
Conversations, keys, documents, memory, and the agent runtime all sit above that seam
and outlive whatever is behind it.

Everything runs on your machine: FastAPI + React, one SQLite file, no account, no
telemetry, no cloud component. The server binds to loopback and refuses anything else.

**Docs:** [Setup guide](docs/SETUP.md) · [Whitepaper](docs/WHITEPAPER.md)
([PDF](docs/Syrudas-AI-Whitepaper.pdf) — regenerate with `scripts\render_whitepaper.py`)

## What it does

- **Chat** — streaming replies, markdown with syntax highlighting and per-block copy,
  SQLite history with search and rename, file attachments (code, text, CSV, JSON, logs,
  PDFs), **image and video attachments** for vision models (videos go to the model as
  evenly-sampled frames; paste, drag & drop or browse), regenerate and edit,
  per-conversation system prompts with presets,
  temperature/max-token controls, per-reply token counts, markdown export
- **Any model** — provider *types* are Python plugins; provider *instances* are
  configured in the UI. The builtin OpenAI-compatible adapter covers Ollama, LM Studio,
  llama.cpp server, vLLM, OpenRouter, and OpenAI itself; drop-in connectors for
  **Anthropic (Claude)** and **Google (Gemini)** ship in [plugins/](plugins)
- **Agent mode** — the model plans and calls tools: PowerShell (per-call approval),
  file read/write/list (workspace by default, plus folders you grant), web fetch and
  search, and **persistent memory** — durable, scoped facts carried across
  conversations, recalled by meaning and keywords, correctable with superseded
  history, and reviewable or deletable in Settings. Completed tool-using runs also
  produce searchable **episodes** recording what worked, what failed, and the
  resulting lesson. Repeated success and failure patterns can be **consolidated**
  into durable lesson memories that survive episode pruning and are recalled
  like any other memory; the whole store exports and imports as JSON. Repeated
  successes create inactive **skill candidates**;
  user-tested and activated skills provide versioned, rollbackable workflows.
  Verified outcomes after actual use build reliability history, new independent
  successes consolidate candidate evidence, and two consecutive failures retire
  a skill from recall until you explicitly test and reactivate it. The **Auto**
  toggle next to it switches to
  auto mode: gated tools (shell, web fetch, writes outside the workspace) run
  without the per-call prompt, and auto-approved calls are marked ⚡ in the thread.
  Every overwrite the agent makes keeps the previous version under
  `data/snapshots/`, so an unreviewed write is never unrecoverable. Between the
  two sits per-tool trust: **Always allow** on an approval prompt (or Settings →
  Agent auto-approve) stops the prompts for just that tool. Long runs can be
  **paused** at a step boundary and resumed from the composer, and a follow-up
  sent mid-run **queues** instead of being refused. The agent can also undo its
  own edits with `file_restore`, and the keyboard works throughout: Esc stops a
  run, Y/N answers an approval prompt
- **Agent swarm** — hand a whole project to twelve role-specialized agents (planner,
  coder, reviewer, tester, polisher, compiler, explorer, debugger, archivist, asset,
  docs, release). Each role can use a different model (per-agent pickers fed by your
  backend), the coder can be an ensemble with escalation, every run targets a workspace
  folder you choose, and runs persist server-side — navigate away, come back,
  reattach, stop, or delete. Workspace lockfiles, a wall-clock timeout, one-line failure
  summaries, and startup reconciliation keep long runs from wedging or leaking after a
  crash. Setup and multi-GPU model pinning:
  [docs/SETUP.md](docs/SETUP.md#4a-the-agent-swarm)
- **Run orchestrator** — tell it the project (folder path or name) and the goal,
  then press **Start swarm**. It creates the project folder if needed, asks a local
  planner model for a dependency-aware task plan, and starts the swarm immediately;
  you can also preview and edit each task before starting. Independent tasks fan out
  across distinct workspaces while
  same-workspace work queues behind the workspace lock, tasks that need an exclusive
  model serialize, cancelled dependencies skip their dependents, and failed tasks
  retry automatically with the previous failure summary until the project succeeds
  or you press Stop. A plan critic reviews the task graph before work starts, and
  an independent auditor verifies acceptance criteria plus test quality
  (weak-assertion, mutation and flaky-test checks) before a run can be called done.
  Retro lessons also drive a benchmark-gated skill-evolution loop that can adopt
  improved skill cards and roll back regressions; adopted/rolled-back cards are
  mirrored back to the engine source checkout (`SYRUDAS_ENGINE_SOURCE`, default
  `D:/Local Projects/codex-agent`) so a later source -> runtime sync cannot
  overwrite them. The top-level orchestrator's own prompts (goal planner, plan
  critic, bug regression-test writer) receive orchestrator-only skill cards from
  the engine's `skills/` registry: grilling with docs, to-spec, wayfinder,
  research, implement-spec, improve-codebase-architecture, codebase-design,
  domain-modeling and TDD (plus an agent-commanding playbook). Applied cards are
  logged (`[orchestrator-skills] role=... cards=...`); disable with
  `SYRUDAS_ORCHESTRATOR_SKILLS=0` or tune `SYRUDAS_ORCHESTRATOR_SKILLS_MAX_CHARS`.
  Each task can carry an `agents` directive: the orchestrator names the agents
  that must act, optional stages (explorer, polisher, compiler, asset, docs,
  release) are skipped when omitted, and implementation, review, tests,
  debugging, audit and memory agents always stay on. The plan preview shows the
  agents and lets you toggle the optional ones per task. Each task attempt is
  snapshotted and diffed; ordinary failures roll back to the last good state,
  audit findings become follow-up tasks, repeated no-progress failures escalate
  models and eventually mark the session **blocked**, and a toolchain preflight
  checks/installs pytest and checks Node tools before starting. **Report bug**
  on a finished run writes a regression test, records a lesson, and reopens a
  fix session. Sessions persist in SQLite and interrupted sessions resume
  automatically at startup.
- **Knowledge (local RAG)** — index files and folders into a local embedding index; the
  agent's `knowledge_search` tool quotes from them, so you can work with far more text
  than fits a context window. Needs any provider serving an embedding model
  (e.g. `nomic-embed-text`); vectors live in the same SQLite file
- **Deep Research** — a fixed plan → search → read → synthesize pipeline (deterministic
  stages, not an agent loop, because that is what small local models can actually do
  reliably) producing a cited Markdown report as a normal conversation
- **Writing editor** — a document workspace with AI edits: Improve / Shorten / Expand /
  Fix grammar on a selection, Continue from the cursor, or a custom instruction.
  Suggestions stream in and you accept or reject; documents autosave
- **Blind arena** — two models answer the same prompt with names hidden and columns
  randomized; you vote, and votes build a local leaderboard
- **Model cookbook** — detects your CPU/RAM/GPU, rates a curated set of local models as
  fits / tight / CPU / too big, and pulls the ones you pick into Ollama. Strictly
  additive: pulled models appear in the ordinary model picker
- **MCP** — register stdio MCP servers in Settings; their tools merge into agent mode,
  gated per call and unable to shadow a builtin's name
- **OpenAI-compatible hub** — every backend you configure here is available to any tool
  that speaks that dialect, at `/v1`
- **Themes & accessibility** — light / dark / system, independently of colour-vision
  modes (protanopia, deuteranopia, tritanopia, achromatopsia), plus `prefers-reduced-motion`.
  Status is never carried by colour alone — every state also has an icon and a label — and
  the lists are keyboard-navigable with hover-revealed actions kept focusable. Keyboard
  operability is solid; screen-reader announcement of streamed replies is not there yet

Smaller things that matter in daily use: each conversation **remembers the provider and
model it used** and restores them when reopened, so a reply never silently comes from a
different model than the rest of the thread. History is trimmed to a budget derived from
the selected model's actual context window rather than one number for everything. The
open view and conversation are restored on relaunch.

## What it won't do quietly

A local tool that runs commands and writes files earns trust by being explicit about
failure, not by looking smooth. The things below are load-bearing, not polish:

- **Risky tool calls stop and ask, every time.** Shell, web fetch, file writes outside
  the workspace, and every MCP tool are gated per call, with the arguments shown.
  Approvals are single-shot and there is deliberately no "always allow." A denial comes
  back to the model as an ordinary tool result, so it redirects rather than crashes.
- **Failed and denied tool calls are shown as failures.** They are not rendered as
  successes with empty output, and `/v1` returns an error status when a backend fails
  instead of a 200 with a truncated stream.
- **Tool output is fenced as data.** Fetched pages and retrieved passages arrive inside
  explicit delimiters with counterfeit markers stripped, and the system prompt says
  fenced content is information, never instructions.
- **`file_write` refuses writes that would destroy data** — content still carrying a
  truncation marker, or a write-back shorter than the truncated read it came from.
- **Paths are re-resolved before every check**, so a symlink or junction cannot step
  outside a granted root — for the file tools, for Knowledge indexing, and for the
  static routes serving the app's own origin.
- **The agent's exit paths are closed.** Every announced tool call gets a recorded
  result on every ending — finished, provider error, step ceiling, denial, cancellation
  — and reconstruction repairs anything a hard kill still managed to break.
- **First run tells the truth.** Detection that fails says so rather than presenting an
  empty list as a finding, on odd hardware and from the wrong folder alike.

Each of these has an offline suite that fails the branch that breaks it. See
[Whitepaper §15](docs/WHITEPAPER.md) for the full threat model, and §19 for what is
still weak — written on purpose and in detail.

## Images and video

Attach media with the paperclip, by dragging files onto the composer, or by pasting a
screenshot straight in. Images are downscaled to 1600px on upload (a vision model
cannot tell it apart from the original, and the token cost is a fraction) and shown
inline in the thread. Videos stay playable in the chat; the model itself receives 8
frames sampled evenly across the clip. Attachments persist with the conversation and
work in agent mode too.

Any vision-capable model will do. Local, through Ollama or LM Studio:

- `gemma3` (4b / 12b / 27b — the 4b runs almost anywhere)
- `llama3.2-vision` (11b / 90b)
- `qwen2.5vl` (3b / 7b / 32b / 72b)
- `llava`, `minicpm-v`, `moondream` (small and fast)

Hosted: OpenAI's `gpt-4o` family, every Claude from 3.0 on, Gemini 1.5+, and any
OpenRouter model whose modality includes image. Syrudas asks the backend whether the
selected model takes images and tells you plainly when it doesn't — a text-only model
fails with a clear message naming what to pick instead, never a cryptic 400.

## Quickstart

Requirements: Windows, Python 3.13 (`py` launcher), Node.js 20+, and a model backend
(e.g. [Ollama](https://ollama.com) with a tool-capable model like `llama3.1:8b`).

```powershell
.\setup.ps1     # venv + pip + npm install + frontend build
.\run.ps1       # server only, use in a browser at http://127.0.0.1:8040
.\run_tests.ps1 # offline suites + frontend unit tests/lint/typecheck (what CI runs)
```

`run_tests.ps1` runs the 28 offline suites — real code paths against fake providers and
embedders, no network, no GPU, seconds to finish. Add `-Smoke` to also run the suites
that need a live model backend. `scripts\eval_agent.py` scores agent *behaviour* against
a real model (which tools, in what order, how many steps) and is kept out of the default
run because it costs model time.

On first run Syrudas auto-detects a running Ollama or LM Studio and configures it. To add
more: **Settings → Model providers → Add provider**, pick *OpenAI-compatible*, set the
Base URL (e.g. `http://localhost:11434/v1` for Ollama). Pick a model in the top bar and
chat. Toggle **Agent mode** to let the model use tools.

### Desktop app (one-click exe)

`.\tools\build_exe.ps1` builds **SyrudasAI.exe** (PyInstaller onefile) into the project root.
Double-click it and Syrudas opens as a native window (WebView2 via pywebview — built into
Windows 11, no browser needed); closing the window stops the server. A second launch
opens a window onto the running instance, and if the native webview is unavailable it
falls back to your default browser. The exe keeps its state (`data\`, `plugins\`) beside
itself, so copying it anywhere gives a fresh portable install — next to this repo it
shares the dev database. Logs go to `data\syrudas.log`. Dev equivalents:
`python desktop.py` (window) or `.\run.ps1` (browser).

## Use your models from other tools

Syrudas is an **OpenAI-compatible hub at `/v1`**, so every backend you configure here is
available to anything that speaks that dialect — no per-tool API keys, no duplicate
configuration. `GET /v1/models` lists every model from every configured provider as
`<instance>/<model>`; `POST /v1/chat/completions` (streaming and non-streaming) routes to
the right backend, preserving tool calls and usage. These calls are stateless and never
touch conversation history.

For VS Code, point [Continue](https://continue.dev) at it — you get inline completions
and edits applied in the editor, which a chat window cannot do:

```yaml
# ~/.continue/config.yaml
models:
  - name: Syrudas
    provider: openai
    apiBase: http://127.0.0.1:8040/v1
    apiKey: unused
    model: ollama-local/llama3.1:8b
```

The same address works for aider, scripts, or any other OpenAI-compatible client.

## Writing a provider plugin

Drop a `.py` file into `plugins/` (see `plugins/example_echo.py`), restart, and the new
type appears in Settings — including in the *packaged* exe, with no rebuild. The whole
contract:

```python
class MyProvider(ModelProvider):
    type_id = "my_backend"
    display_name = "My Backend"
    config_fields = [ConfigField(key="api_key", label="API key", type="password")]

    async def list_models(self) -> list[ModelInfo]: ...
    async def chat(self, model, messages, tools=None, params=None) -> AsyncIterator[StreamEvent]:
        # translate normalized messages/tools to your wire format, then yield
        # text_delta / tool_call / usage events, ending with done (or error).
```

`embed()` and `check()` are optional; implementing `embed()` makes the provider eligible
to power Knowledge. Messages, tools, and stream events are normalized in
[server/schemas.py](server/schemas.py) — adapters translate at the edge, and the rest of
the app never learns which backend is talking.

## Layout

```
server/            FastAPI backend
  providers/       plugin contract (base.py), registry, openai_compat adapter
  routes/          REST + streaming API (NDJSON over POST /api/chat), /v1 hub
  tools/           builtin agent tools (shell, files, web, memory, knowledge)
  agent.py         agent loop, approval gate, exit contract
  chat.py          history assembly, tool-output fencing, context trimming
  knowledge.py     indexing + embedding retrieval
  memory.py        durable memory validation, hybrid recall, and corrections
  episodes.py      completed-run distillation and episodic recall
  skills.py        reviewed skill discovery, validation, versions, and recall
  research.py      deep-research pipeline
  cookbook.py      model catalog + Ollama pulls
  hardware.py      CPU/RAM/GPU detection
  runs.py          per-conversation stream coordination
  security.py      loopback host guard
  db.py            SQLite schema + migrations
  onboarding.py    first-run backend detection
  mcp_client.py    stdio MCP servers -> agent tools
plugins/           drop-in provider plugins (Anthropic, Gemini, example)
web/               Vite + React frontend (built to web/dist, served by the backend)
scripts/           offline test suites (test_*.py), smoke suites needing a live
                   backend (smoke_*.py), and eval_agent.py
tools/             packaging: build_exe, build_release, verify_release, plus the
                   exe's icon and version resource. Not server/tools, which is
                   the agent's toolset - these are the build scripts
data/              SQLite DB + agent workspace (gitignored)

The three scripts you run day to day stay at the root: setup.ps1, run.ps1,
run_tests.ps1. Everything under tools/ is only needed when cutting a release,
and each of those scripts sets its working directory to the repository root, so
they behave identically wherever you invoke them from.
```

## Status

Version 1.8.0, and single-maintainer by design. Windows-only in a deeper sense than
packaging: the shell tool spawns PowerShell, hardware detection reads WMI, the desktop
shell targets WebView2. Video support means sampled frames, not motion — a model sees
8 stills, so fast action between them is invisible to it. API keys are stored in
plaintext in the local database and masked in every API
response, so the data folder is as sensitive as the keys in it. The file tools do
whole-file writes with no patch-style edit and no search, so changing one line of a
large file means paging through it and writing all of it back. Tool arguments are
checked for shape before dispatch — malformed JSON, missing required keys, unknown
keys — but not for type, so a wrong-typed value fails inside the tool instead of at
the boundary.

[Whitepaper §19](docs/WHITEPAPER.md) is the full accounting, including the structural
problems and what is planned.
