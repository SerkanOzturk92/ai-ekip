# Roadmap

Goal: a local tool that brings the user's own AI subscriptions (official CLIs)
and API keys into one team, where a leader agent picks a model per task and
agents work together through a shared memo and shared skills.

Principles:
- No authentication path other than official CLIs and SDKs.
- Quota and usage data are never invented; unknown stays "unknown".
- Every step is small and verifiable; nothing unverified is called "done".

Open work is tracked in [GitHub issues](https://github.com/SerkanOzturk92/ai-team/issues).

## Phase 0: proof of concept ✅ (v0.1)

- [x] Headless `claude -p` and `agy -p`, JSON output, structured plan
- [x] Detect installed CLIs, check logins, read the real quota from `agy usage`
- [x] Leader: plan (JSON schema) → validation (cycles, missing dependencies, limits) → one fix attempt
- [x] Router: capability scores, the leader's preference, quota threshold, fallback workers, exclusion when rate limited
- [x] Scheduler: independent tasks in parallel, dependent tasks in sequence, skipping after a failed dependency
- [x] Shared memo (draft → approved), shared skills (SKILL.md), SQLite persistence, event log
- [x] Leader synthesis → `report.md`; statuses: completed / partial / failed / cancelled
- [x] Process-tree kill on timeout and Ctrl+C; raw outputs kept when synthesis fails
- [x] CLI: `doctor`, `run`, `history`, `memo`, `skills`; test suite with fake adapters

## Phase 1: hardening

- [ ] Resume an interrupted run (`ai-team resume <id>`) without re-running finished tasks (#1)
- [ ] Live stream: record agents' intermediate steps (tool calls) from `stream-json` (#2)
- [x] Local MCP server for the shared memo, so agents can read and write it while they work (#3)
- [ ] Codex adapter (once tested) and API-key adapters (Anthropic / Gemini API) (#4)
- [ ] Time and spending budget per run, from the cost the CLI reports (#5)
- [ ] Historical success rate per worker and capability in routing (#6)

## Phase 2: controlled write access

- [x] Each coding agent works in its own git worktree, never in the main working tree (#7)
- [x] File edits: the agent edits freely inside its worktree; the result is one patch per change that the
      user applies or rejects (`ai-team changes`, `/apply`)
- [x] Approval bound to the patch content (SHA-256); a changed patch is refused
- [x] Only CLIs that confine edits to the working directory can write (Claude Code today)
- [ ] Commands (builds, tests, package installs) through a per-operation approval queue
- [ ] Run the project's tests on a change before it is presented
- [ ] Commit and push on approval
- [ ] Antigravity as a writer once its edits can be confined to the workspace

## Packaging ✅ (v0.2)

- [x] Interactive mode (`ai-team` without a command) and a desktop shortcut with an icon
- [x] Windows build (PyInstaller, one-folder) with version info, per-user installer, user PATH
- [x] Tag-driven release workflow and CI tests on Windows and Linux

## Phase 3: interface

- [ ] Local web panel (daemon + WebSocket): live agent stream, model choices, approval centre, history, memo approval
- [ ] Team and worker editing screens

## Phase 4: teams and productisation

- [ ] Team templates: software, game development, video production, research
- [ ] Integration with [model-router](https://github.com/SerkanOzturk92/model-router) for content workflows
- [ ] Desktop package (Tauri) and installer
- [ ] Before productising: review each provider's terms for CLI automation

## Known limitations (v0.1)

- Agents are read-only; output is text only.
- For Antigravity, very long instructions are written to a temporary file the agent is asked to read (command-line limit). This path is unit-tested but has not been exercised in a real run yet.
- Claude Code does not report remaining quota in headless mode, so it is "unknown".
- A crashed run stays `running`; there is no automatic resume yet (Phase 1).
- In Antigravity's headless mode a denied action (for example a file write in read-only mode) ends the agent's turn without output; ai-team reports it as a failed attempt and moves on to the next worker.
- The Gemini CLI no longer works with a personal login; Gemini is used through Antigravity.
