# ai-team

A local orchestrator that turns the AI subscriptions you already have into one
multi-model agent team.

You give it a job. A **leader agent** splits the job into subtasks and picks the
best model for each one: say, Gemini does the analysis while Claude Opus writes
the code. ai-team then starts the official CLI of the chosen subscription in the
background. Independent tasks run in parallel, agents share a common memo and
common skills, and the leader merges everything into a single report.

```
You: "Review this project, find the problems, give me a prioritised list"
  │
  ▼
Leader (Claude Opus) → plan + model choice per task → you approve
  │
  ├─ analysis  → Gemini 4 (Antigravity)   ┐ parallel
  ├─ bugs      → Claude Opus (Claude Code) ┘
  └─ priority  → Claude Sonnet  (waits for both)
  │
  ▼
Leader synthesises → report.md
```

## How subscriptions are connected: official CLIs only

| Subscription | CLI | Status |
|---|---|---|
| Claude Pro/Max | `claude` (Claude Code) | ✅ works |
| Google AI / Antigravity | `agy` (Antigravity CLI): Gemini 4 plus the Claude models on the Antigravity quota | ✅ works, remaining quota is read |
| ChatGPT | `codex` | ⏳ adapter stub, not tested yet |
| Gemini CLI (`gemini`) | — | ❌ personal Google login is no longer supported; Gemini is used through Antigravity |

ai-team never touches session data (cookies, tokens). You log in to each CLI
**once** yourself; ai-team only starts the CLI as a subprocess. Check each
provider's terms before automating its CLI.

## Install

### Windows app (no Python needed)

1. Download `ai-team-<version>-windows-x64.zip` from
   [Releases](https://github.com/SerkanOzturk92/ai-team/releases) and unzip it.
2. Run `powershell -ExecutionPolicy Bypass -File install.ps1` in that folder.

This installs (or updates) ai-team in `%LOCALAPPDATA%\Programs\ai-team`, puts an
**AI Team** shortcut with its icon on the desktop, adds the folder to your user
PATH and registers the shared-memo server in Antigravity. Double-click the
shortcut to start the interactive mode. `ai-team --version` shows the installed
version.

### From source

```bash
git clone https://github.com/SerkanOzturk92/ai-team
cd ai-team
pip install -e ".[dev]"
ai-team doctor --check     # which subscriptions are connected, logins, quotas
```

Python 3.11+. No runtime dependencies.

## Usage

### Interactive mode

Run `ai-team` without a command. It shows which subscriptions are ready and how
much quota is left, then asks for a job, shows the plan for your approval, runs
it and offers to open the report. Commands inside: `/memo`, `/approve 3 4`
(or `/approve all`), `/reject`, `/history`, `/project PATH`, `/help`, `/quit`.
While agents work, a status line appears every 20 seconds and each note an
agent writes to the shared memo is shown as it arrives. `Ctrl+C` stops all running agents and returns to the prompt.

### Commands

```bash
ai-team run "Review this project and write an improvement report" --project ./my-project
ai-team run "..." --plan-only    # only show the plan and the model choices
ai-team run "..." --yes          # start without asking for plan approval
ai-team history                  # past runs
ai-team status                   # live status of the latest run (from another terminal)
ai-team history <id> --events    # which task ran on which model, why, how long
ai-team memo list                # draft notes written by agents
ai-team memo approve 3 4         # promote notes to the permanent shared memory
ai-team memo add "The project uses Godot 4.7"
ai-team skills                   # shared skills
ai-team mcp install              # once: let Antigravity agents use the shared-memo tools
```

A run's outputs and report are stored under `~/.ai-team/runs/<id>/`. The
database is `~/.ai-team/team.db` (SQLite, WAL). Set `AI_TEAM_HOME` to use
another folder. Agents answer in the language of your request.

## Configuring the team

Copy `ai_team/default_team.toml` to `./team.local.toml` or
`~/.ai-team/team.toml` and edit it:

- **Worker** = subscription (adapter) + model + strengths (`code`,
  `architecture`, `analysis`, `research`, `writing`, `review`, `long_context`;
  weights between 0 and 1).
- **Leader** and its fallbacks: used for planning and synthesis.
- **Limits**: maximum tasks, parallel agents, timeout, minimum remaining quota,
  attempts per task.

## How the model is chosen

1. For each task the leader proposes a capability and a worker, with a
   rationale.
2. The router checks the proposal: is the CLI installed, is the adapter
   supported, is there enough quota? If not, the worker with the highest score
   for that capability is used instead.
3. When an agent fails, the task moves to the next worker. A rate-limited
   worker is excluded for the rest of the run.
4. Every choice and its reason is recorded (`ai-team history <id> --events`).

Quota is only used when a CLI actually reports it (currently `agy usage`).
Unknown quota stays "unknown"; it is never estimated.

## Shared memo and skills

Agents share a memo **while they work** through a small local MCP server
(`ai_team/mcp_server.py`, stdlib only) with four tools:

| Tool | What it does |
|---|---|
| `memo_read(query?, limit?)` | approved facts plus this run's draft notes |
| `memo_write(content)` | add one finding as a draft, visible to parallel agents at once |
| `skill_list()` / `skill_get(name)` | the shared skills |

- **Claude Code** gets the server per run (`--mcp-config`, `--strict-mcp-config`)
  and only these tools are allowed besides `Read`, `Glob` and `Grep`.
- **Antigravity** only supports a global MCP configuration, so the server is
  registered once with `ai-team mcp install` (undo: `ai-team mcp uninstall`).
  The run context (run, task, worker) reaches it through environment
  variables, and each run allows the memo tools with session-only rules
  (`--settings`); your own agy settings are not changed.
- Agents without the tools (for example before `ai-team mcp install`) fall back
  to a `## MEMO` section at the end of their output; notes already written
  through the tools are not duplicated.
- Every note is a **draft** tied to its run, task and worker, and is marked
  unverified for other agents. It joins the permanent shared memory only after
  you approve it (`memo approve`).
- Skills are folders with an Agent Skills `SKILL.md`. By default
  `~/.claude/skills` and `~/.ai-team/skills` are read. The leader picks the
  relevant skills per task and their content is added to that agent's
  instructions, so a skill works the same on every model.

## Safety (current version)

- Agents run **read-only**. Claude gets only the `Read`, `Glob` and `Grep`
  tools (plus the memo tools), and Antigravity runs in `plan` mode. They cannot
  change files or run commands; their only write is a draft memo note.
- The plan is shown to you and needs your approval before anything runs.
- `Ctrl+C` kills every agent process and the run is recorded as `cancelled`.

Write access (with git worktree isolation and per-operation approval) is on the
roadmap; see [ROADMAP.md](ROADMAP.md).

## Tests

```bash
pytest
```

The tests use fake adapters; they never call a real CLI. CI runs them on
Windows and Linux with Python 3.11 and 3.12.

## Building and releasing

```powershell
pip install pyinstaller
powershell -ExecutionPolicy Bypass -File scripts\build.ps1     # dist\ai-team\ + dist\ai-team-<version>-windows-x64.zip
powershell -ExecutionPolicy Bypass -File scripts\install.ps1   # install the fresh build locally
```

The version lives in one place, `ai_team/__init__.py`. To release, bump it,
merge to `main` and push a matching tag (`git tag v0.2.0 && git push --tags`).
The `release` workflow then tests, builds the zip and publishes a GitHub
Release.

## Licence

MIT
